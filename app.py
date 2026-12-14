import asyncio
import json
import logging
import uuid
from pathlib import Path

import httpx
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Header, UploadFile
from typing import Literal
import knowledge
import jobs
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field

from research import ResearchError
from workflow import run

ROOT = Path(__file__).resolve().parent
@asynccontextmanager
async def lifespan(app):
    await asyncio.to_thread(jobs.init)
    async def pump():
        while True:
            try:
                await asyncio.to_thread(jobs.dispatch)
            except Exception:
                logging.exception("Dispatch failed")
            await asyncio.sleep(2)
    task = asyncio.create_task(pump())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


app = FastAPI(title="DeepInsight", version="1.0", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])


class Request(BaseModel):
    question: str = Field(min_length=2, max_length=500, pattern=r"\S")


class JobRequest(Request):
    approval: bool = False
    scope: Literal["web","library","hybrid"] = "web"
    memory_enabled: bool = False
    request_id: uuid.UUID = Field(default_factory=uuid.uuid4)


@app.post("/jobs", status_code=202)
def submit(req: JobRequest):
    try:
        return {"id": jobs.create(req.request_id.hex,req.question.strip(),req.approval,req.scope,req.memory_enabled)}
    except ValueError as exc:
        raise HTTPException(409,str(exc))


@app.get("/jobs")
def history():
    with jobs.db() as c:
        return c.execute("SELECT id,question,created,status FROM jobs ORDER BY created DESC LIMIT 100").fetchall()


@app.get("/jobs/{key}")
def detail(key: str):
    with jobs.db() as c:
        row = c.execute("SELECT id,question,status,result,scope,memory_enabled FROM jobs WHERE id=%s",(key,)).fetchone()
        if not row:
            raise HTTPException(404)
        return row


@app.post("/jobs/{key}/{action}")
def change(key: str,action: str):
    try:
        return {"status":jobs.control(key,action)}
    except KeyError:
        raise HTTPException(404)
    except ValueError as exc:
        raise HTTPException(409,str(exc))


@app.get("/jobs/{key}/events")
def events(key: str, last_event_id: int = Header(0)):
    with jobs.db() as c:
        if not c.execute("SELECT 1 FROM jobs WHERE id=%s",(key,)).fetchone():
            raise HTTPException(404)

    def read(cursor):
        with jobs.db() as c:
            return c.execute("""SELECT seq,kind,data,ts FROM events WHERE job=%s AND seq>%s
                                ORDER BY seq LIMIT 100""",(key,cursor)).fetchall()

    async def replay():
        cursor = last_event_id
        while True:
            rows = await asyncio.to_thread(read,cursor)
            for row in rows:
                cursor = row["seq"]
                yield f"id: {cursor}\ndata: {json.dumps(row,default=str,ensure_ascii=False)}\n\n"
                if row["kind"]=="state" and row["data"] in ("completed","cancelled","failed"):
                    return
            if not rows:
                yield ": ping\n\n"
                await asyncio.sleep(1)
    return StreamingResponse(replay(),media_type="text/event-stream",headers={"Cache-Control":"no-cache"})


@app.get("/")
def index():
    return FileResponse(ROOT / "index.html")


def event(kind, data):
    return "data: " + json.dumps(dict(kind=kind, data=data), ensure_ascii=False) + "\n\n"


@app.post("/research")
async def research(req: Request):
    queue = asyncio.Queue()

    async def emit(kind, data):
        await queue.put(event(kind, data))

    async def worker():
        try:
            async with asyncio.timeout(300):
                result = await run(req.question.strip(), emit)
            folder = ROOT / "runs"
            folder.mkdir(exist_ok=True)
            (folder / f"{uuid.uuid4().hex}.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            await emit("done", result["report"])
        except ResearchError as exc:
            await emit("error", str(exc))
        except (httpx.HTTPError, TimeoutError):
            await emit("error", "研究超时或网络异常，请稍后重试。")
        except Exception:
            logging.exception("Research failed")
            await emit("error", "研究失败，请检查服务日志后重试。")
        finally:
            await queue.put(None)

    async def stream():
        task = asyncio.create_task(worker())
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), 10)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                if msg is None:
                    break
                yield msg
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})




@app.post("/documents")
def upload(file: UploadFile):
    try:
        return knowledge.ingest(jobs.db,(file.filename or "")[:240],file.file.read(10*1024*1024+1))
    except ValueError as exc:
        raise HTTPException(422,str(exc))
    except (httpx.HTTPError,ResearchError,KeyError):
        raise HTTPException(502,"向量化失败，未保存该文件。请检查百炼接口和配额。")


@app.get("/documents")
def documents():
    with jobs.db() as c:
        return c.execute("""SELECT d.id,d.name,count(*) chunks FROM documents d
            JOIN chunks ch ON d.id=ch.doc GROUP BY d.id ORDER BY d.created DESC""").fetchall()


@app.delete("/documents/{key}")
def remove_document(key: str):
    with jobs.db() as c:
        return {"deleted":c.execute("DELETE FROM documents WHERE id=%s",(key,)).rowcount}


class Memory(BaseModel):
    kind: Literal["preference","experience"]
    label: str = Field(min_length=1,max_length=120,pattern=r"\S")
    body: str = Field(min_length=1,max_length=600,pattern=r"\S")
    days: int | None = Field(default=None,ge=1,le=3650)


@app.get("/memories")
def memories():
    with jobs.db() as c:
        c.execute("DELETE FROM memories WHERE expires<=now()")
        return c.execute("SELECT * FROM memories ORDER BY updated DESC").fetchall()


@app.post("/memories")
def save_memory(item: Memory):
    with jobs.db() as c:
        return knowledge.remember(c,item.kind,item.label.strip(),item.body.strip(),item.days)


@app.delete("/memories/{key}")
def forget(key: int):
    with jobs.db() as c:
        return {"deleted":c.execute("DELETE FROM memories WHERE id=%s",(key,)).rowcount}


@app.post("/experience/{key}")
def save_experience(key: str):
    with jobs.db() as c:
        row = c.execute("SELECT question,result FROM jobs WHERE id=%s AND status='completed'",(key,)).fetchone()
        if not row:
            raise HTTPException(404)
        queries = [t["query"] for t in row["result"].get("tasks",[]) if t["status"]=="done"]
        if not queries:
            raise HTTPException(422,"该任务没有可复用的检索词")
        return knowledge.remember(c,"experience",row["question"][:120],"；".join(queries)[:600],90)


from fastapi.responses import Response
import exports
import analyst


def completed(key):
    row = detail(key)
    if row["status"]!="completed" or not row["result"]:
        raise HTTPException(409,"请等待研究完成。")
    return row["result"]


@app.get("/exports/{key}/{kind}")
def export(key: str,kind: Literal["docx","pdf","analysis","csv"]):
    result=completed(key)
    if kind in ("analysis","csv"):
        item=result["report"].get(kind)
        if not item:
            raise HTTPException(404,"图表尚未生成。")
        return Response(exports.chart(item),media_type="image/png",headers={"Cache-Control":"no-store"})
    contents=exports.pdf(result) if kind=="pdf" else exports.word(result)
    mime="application/pdf" if kind=="pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return Response(contents,media_type=mime,headers={"Content-Disposition":f'attachment; filename="DeepInsight-{key[:8]}.{kind}"'})


@app.post("/analysis/{key}/{mode}")
def analysis(key: str,mode: Literal["sources","sum","mean"],file: UploadFile | None=None):
    result=completed(key)
    if mode!="sources" and not file:
        raise HTTPException(422,"请先选择 CSV 文件。")
    raw=file.file.read(512*1024+1) if mode!="sources" else None
    try:
        item=asyncio.run(analyst.analyze(result,raw,"mean" if mode=="mean" else "sum"))
    except ValueError as exc:
        raise HTTPException(422,str(exc))
    except Exception:
        logging.exception("Sandbox failed")
        raise HTTPException(503,"计算失败，请检查 Docker 和 python:3.13-alpine 镜像。")
    slot="analysis" if mode=="sources" else "csv"
    from psycopg.types.json import Jsonb
    with jobs.db() as c:
        c.execute("UPDATE jobs SET result=jsonb_set(result,%s::text[],%s) WHERE id=%s",
                  (["report",slot],Jsonb(item),key))
    return item


@app.get("/metrics")
def metrics():
    import os
    import redis
    with jobs.db() as c:
        counts=c.execute("""SELECT count(*) total,
          count(*) FILTER (WHERE status='completed') completed,
          count(*) FILTER (WHERE status='failed') failed,
          count(*) FILTER (WHERE status IN ('running','queued','pausing')) active,
          count(*) FILTER (WHERE result->'report'->>'partial'='true') partial,
          coalesce(sum((result->'usage'->>'tokens')::bigint),0) tokens FROM jobs""").fetchone()
        routes=c.execute("""SELECT data->>'route' route, count(*) calls,
          count(*) FILTER (WHERE data->>'fallback'='true') fallbacks,
          count(*) FILTER (WHERE data->>'ok'='false') errors,
          percentile_disc(0.5) WITHIN GROUP (ORDER BY (data->>'ms')::int) median
          FROM events WHERE kind='timing' GROUP BY 1 ORDER BY 1""").fetchall()
    try:
        with redis.Redis(host="127.0.0.1",port=56379,password=jobs.password(),db=1,
                         socket_connect_timeout=1,socket_timeout=1) as broker:
            online=broker.ping()
    except redis.RedisError:
        online=False
    result={}
    for name in ("offline","live"):
        path=ROOT/"evaluations"/(name+".json")
        if path.exists():
            data=json.loads(path.read_text(encoding="utf8"))
            result[name]=data["summary"] if name=="offline" else data
    return dict(counts=counts,routes=routes,redis=online,benchmark=result,
                langfuse_configured=all(os.getenv("LANGFUSE_"+k) for k in ("PUBLIC_KEY","SECRET_KEY","BASE_URL")))
