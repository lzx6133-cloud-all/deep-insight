import asyncio
import io
import os

import httpx
import pytest
from docx import Document
from pypdf import PdfReader

import analyst
import exports
import research
from runtime import Runtime
from sandbox_stats import calculate


def test_csv():
    headers,rows=analyst.parse_csv("区域,金额\n华北,12.4\n华北,0.6\n华南,-7".encode())
    assert headers==["区域","金额"]
    assert calculate(rows,"mean")["values"]==[["华北",6.5],["华南",-7]]
    assert calculate(rows,"sum")["values"][0][1]==13


@pytest.mark.parametrize("raw",[b"", b"a,b\nx,nan", b"a,b\nx,1e40", b"a,b,c\nx,2,3",b"a,b\n"])
def test_bad_csv(raw):
    with pytest.raises(ValueError):
        analyst.parse_csv(raw)


def test_fallback(monkeypatch):
    models=[]
    events=[]
    async def emit(kind,data):
        events.append(kind)
    def respond(req):
        import json
        models.append(json.loads(req.content)["model"])
        if len(models)==1:
            return httpx.Response(503)
        return httpx.Response(200,json=dict(output=dict(choices=[dict(message=dict(content='{"ok":true}'))])))
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            rt=Runtime(client,emit)
            assert await rt.ask("a",{},final=True)=={"ok":True}
            assert rt.calls==2
    monkeypatch.setenv("DASHSCOPE_API_KEY","stub")
    monkeypatch.setenv("DI_MODEL_WRITER","primary")
    monkeypatch.setenv("DI_MODEL_FALLBACK","secondary")
    asyncio.run(check())
    assert models==["primary","secondary"]
    assert "progress" in events


def test_exports():
    item=dict(title="测试图表",values=[["甲",5],["乙",-10]],note="测试注释")
    result=dict(report=dict(question="数据分析测试",sections=[
        dict(title="标题",body="正文",refs=[1,1])],analysis=item),
        sources=[dict(id=1,title="来源",url="https://example.org/")])
    assert analyst.source_rows(result)==[["example.org","1"]]
    doc=Document(io.BytesIO(exports.word(result)))
    assert len(doc.inline_shapes)==1
    assert any("测试图表" in p.text for p in doc.paragraphs)
    pdf=PdfReader(io.BytesIO(exports.pdf(result)))
    assert "数据分析测试" in "".join(page.extract_text() for page in pdf.pages)


@pytest.mark.skipif(os.getenv("DI_TEST_DOCKER")!="1",reason="requires Docker and Python image")
def test_mcp_container():
    item=asyncio.run(analyst.analyze(raw=b"group,value\na,10\na,4\nb,-3",operation="mean"))
    assert item["values"]==[["a",7],["b",-3]]

