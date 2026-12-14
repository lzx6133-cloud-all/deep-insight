import asyncio
import csv
import io
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from jsonschema import validate
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class ToolRegistry:
    def __init__(self):
        self.tools = {}

    def register(self, name, schema, handler):
        if name in self.tools:
            raise ValueError("重复工具名")
        self.tools[name] = (schema, handler)

    async def discover(self, session):
        cursor = None
        while True:
            page = await session.list_tools(cursor=cursor)
            for tool in page.tools:
                async def invoke(payload, name=tool.name):
                    result = await session.call_tool(name,payload)
                    if result.isError:
                        raise RuntimeError("分析工具执行失败")
                    return result.structuredContent or json.loads(result.content[0].text)
                self.register("analytics."+tool.name,tool.inputSchema,invoke)
            cursor = page.nextCursor
            if not cursor:
                break

    async def call(self,name,**args):
        schema, handler = self.tools[name]
        validate(args,schema)
        return await handler(args)


def parse_csv(raw):
    if not raw or len(raw)>512*1024:
        raise ValueError("CSV 不能为空或超过 512 KB。")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")),strict=True)
        headers = next(reader)
        if len(headers)!=2 or any(not h.strip() or len(h)>40 for h in headers):
            raise ValueError("需要两列表头，第一列为分组，第二列为数值。")
        rows = []
        for row in reader:
            if not row:
                continue
            if len(row)!=2 or not 1<=len(row[0].strip())<=40 or not re.fullmatch(
                    r"[+-]?\d{1,15}(?:\.\d{1,6})?",row[1].strip()):
                raise ValueError(f"第 {reader.line_num} 行需要分组和普通十进制数值（最多六位小数）。")
            rows.append([row[0].strip(),row[1].strip()])
        if not 1<=len(rows)<=2000 or len({r[0] for r in rows})>20:
            raise ValueError("需要 1 至 2000 行数据，最多 20 个分组。")
        if any(not text.isprintable() for text in headers+[row[0] for row in rows]):
            raise ValueError("表头和分组不能包含控制字符。")
        return headers,rows
    except (StopIteration,UnicodeError,csv.Error) as exc:
        raise ValueError("请使用 UTF-8 编码、逗号分隔的 CSV。") from exc


def source_rows(result):
    cited = {n for section in result["report"]["sections"] for n in section["refs"]}
    rows = []
    for source in result["sources"]:
        if source["id"] in cited:
            label = "知识库片段" if source.get("kind")=="document" else urlsplit(source["url"]).hostname
            rows.append([label or "其他网页","1"])
    return rows


async def analyze(result=None, raw=None, operation="sum"):
    if raw is None:
        rows = source_rows(result)
        title, note = "引用来源分布", "按来源编号去重，网页按域名归组，知识库按片段计数。"
    else:
        headers,rows = parse_csv(raw)
        title = headers[1]+" · "+("分组均值" if operation=="mean" else "分组合计")
        note = f"用户附加 CSV，共 {len(rows)} 行，按「{headers[0]}」分组。未参与正文核验。"
    registry = ToolRegistry()
    async def summarize(payload):
        stats = await registry.call("analytics.aggregate", **payload)
        return dict(title=title,note=note,**stats)
    registry.register("report.summarize",{"type":"object","required":["rows","operation"]},summarize)
    server = StdioServerParameters(command=sys.executable,args=[str(Path(__file__).with_name("analysis_server.py"))])
    async with asyncio.timeout(30):
        # Celery wraps sys.stderr in a logger without a Windows file handle.
        async with stdio_client(server,errlog=sys.__stderr__) as (read,write):
            async with ClientSession(read,write) as session:
                await session.initialize()
                await registry.discover(session)
                return await registry.call("report.summarize",rows=rows,operation=operation)

