"""Run with DI_TEST_POSTGRES=1. Session-local tables shadow all application tables."""
import os
from contextlib import contextmanager

import httpx
import pytest

import jobs
import research

pytestmark = pytest.mark.skipif(os.getenv("DI_TEST_POSTGRES") != "1", reason="requires local PostgreSQL")


@pytest.fixture(autouse=True)
def tables(monkeypatch):
    with jobs.db() as c:
        c.execute("CREATE TEMP TABLE jobs (LIKE public.jobs INCLUDING ALL)")
        c.execute("""CREATE TEMP TABLE events(seq bigserial, job text, kind text, data jsonb,
                   ts timestamptz DEFAULT now())""")

        @contextmanager
        def connection():
            with c.transaction():
                yield c
        monkeypatch.setattr(jobs,"db",connection)
        monkeypatch.setattr(jobs.execute,"delay",lambda key: None)
        yield c


def status(c):
    return c.execute("SELECT * FROM jobs WHERE id='case'").fetchone()


def test_idempotent_and_cancel(tables):
    for _ in range(2):
        jobs.create("case","问题",False)
    with pytest.raises(ValueError):
        jobs.create("case","其他问题",False)
    assert tables.execute("SELECT count(*) n FROM jobs").fetchone()["n"] == 1
    assert jobs.claim("case","a")
    assert not jobs.claim("case","b")
    jobs.control("case","cancel")
    with pytest.raises(jobs.Interrupted):
        jobs.locked(tables,"case","a")
    with pytest.raises(ValueError):
        jobs.control("case","resume")
    assert not jobs.claim("case","c")


def test_expired_lease_and_retries(tables):
    jobs.create("case","问题",False)
    for i in range(3):
        jobs.claim("case",str(i))
        tables.execute("UPDATE jobs SET due=now()-interval '1 second'")
        jobs.dispatch()
        with pytest.raises(jobs.Interrupted):
            jobs.locked(tables,"case",str(i))
    assert status(tables)["status"] == "failed"
    assert status(tables)["retries"] == 2


def test_retry_on_transport_failure(tables,monkeypatch):
    async def broken(*args):
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(jobs,"run",broken)
    jobs.create("case","问题",False)
    jobs.execute.run("case")
    assert status(tables)["retries"] == 1
    assert status(tables)["status"] == "queued"


def test_approval_pause_resume_replay(tables,monkeypatch):
    queries = []
    async def fake(client,prompt,data,search,usage):
        await usage(dict(input_tokens=1,output_tokens=1))
        if search:
            queries.append(data["query"])
            if len(queries)==1:
                jobs.control("case","pause")
            return [{"url":"https://example.org/"+queries[-1]}]
        if "tasks" in prompt:
            return {"tasks":[dict(id="a",query="one"),dict(id="b",query="two",deps=["a"])]}
        if "action" in prompt:
            return {"action":"finish"}
        if "gaps" in prompt:
            return {"gaps":"","query":""}
        if "supported" in prompt:
            return {"supported":[1]}
        return {"sections":[dict(title="结论",body="内容",refs=[1])]}

    async def read(client,url):
        return url
    monkeypatch.setattr(research,"generate",fake)
    monkeypatch.setattr(research,"read_page",read)
    jobs.create("case","问题",True)
    jobs.execute.run("case")
    assert not queries and status(tables)["status"]=="approval"
    with pytest.raises(ValueError):
        jobs.control("case","resume")
    jobs.control("case","approve")
    jobs.execute.run("case")
    assert status(tables)["status"]=="paused"
    assert queries == ["one"]
    jobs.control("case","resume")
    jobs.execute.run("case")
    assert queries == ["one","two"]
    row = status(tables)
    assert row["status"]=="completed"
    assert row["result"]["usage"]["calls"] == 8
    events = tables.execute("SELECT kind FROM events ORDER BY seq").fetchall()
    assert [e["kind"] for e in events].count("restore")==2
    assert [e["kind"] for e in events][-2:]==["done","state"]

