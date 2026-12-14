import asyncio
import io
import os
from contextlib import contextmanager

import pytest
from docx import Document

import jobs
import knowledge
import research
from workflow import run


def sample():
    doc=Document()
    doc.add_paragraph("火星任务")
    doc.add_table(rows=1,cols=1).cell(0,0).text="试验时间"
    buf=io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_parse():
    assert knowledge.parse("demo.docx",sample()) == [("段落 1","火星任务"),("表 1 行 1","试验时间")]
    for name in ("bad.pdf","bad.docx","bad.doc"):
        with pytest.raises(ValueError):
            knowledge.parse(name,b"invalid")


def test_fusion():
    assert knowledge.fuse([1,2,3],[3,2,4])[0][0] == 3


def test_library_workflow(monkeypatch):
    async def generate(client,prompt,data,search,usage):
        assert not search
        if "gaps" in prompt:
            return {"gaps":"缺少对照","query":"补查"}
        if "supported" in prompt:
            return {"supported":[1]}
        assert data["style_preferences"][0]["body"]=="简短"
        return {"sections":[dict(title="结论",body="说明",refs=[1])]}

    async def emit(*args):
        pass

    monkeypatch.setattr(knowledge,"search",lambda *a:([dict(id=1,doc="abc",name="样本",text="说明",
                                                             location="第 1 页",rrf=0.1)],"测试"))
    monkeypatch.setattr(research,"generate",generate)
    result=asyncio.run(run("题目",emit,scope="library",memory=[dict(kind="preference",label="格式",body="简短")]))
    assert result["report"]["checked"]==1
    assert result["sources"][0]["kind"]=="document"
    assert result["usage"]["searches"]==0


@pytest.mark.skipif(os.getenv("DI_TEST_POSTGRES")!="1", reason="requires pgvector")
def test_pgvector_and_memory(monkeypatch):
    with jobs.db() as c:
        for table in ("documents","chunks","memories"):
            c.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")

        @contextmanager
        def db():
            yield c

        monkeypatch.setattr(knowledge,"embed",lambda texts:[[1.0]+[0.0]*1023 for _ in texts])
        monkeypatch.setattr(knowledge,"request",lambda *args:{"output":{"results":[{"index":0,"relevance_score":.85}]}})
        raw=sample()
        assert knowledge.ingest(db,"test.docx",raw)["chunks"]==2
        assert knowledge.ingest(db,"copy.docx",raw)["duplicate"]
        results,_=knowledge.search(db,"火星")
        assert results[0]["text"]=="火星任务"
        knowledge.remember(c,"preference","格式","短",7)
        assert knowledge.remember(c,"preference","格式","长",7)["revision"]==2
        knowledge.remember(c,"experience","火星","试验",7)
        assert len(knowledge.recall(c,"火星"))==2
        assert knowledge.recall(c,"金融")[0]["body"]=="长"
        c.execute("UPDATE memories SET expires=now()-interval '1 day'")
        assert knowledge.recall(c,"火星")==[]

