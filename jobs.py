"""Persistent jobs, transactional event log and leased Celery executions."""
import asyncio
import logging
import os
from pathlib import Path
from uuid import uuid4

import httpx
import knowledge
from observability import trace_id
import psycopg
from celery import Celery
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from research import ResearchError
from workflow import run


def password():
    path = Path(__file__).with_name(".env")
    return os.getenv("DI_LOCAL_PASSWORD") or next((v.split("=",1)[1] for v in
        (path.read_text().splitlines() if path.exists() else []) if v.startswith("DI_LOCAL_PASSWORD=")), "")


queue = Celery("deepinsight", broker=f"redis://:{password()}@127.0.0.1:56379/1")
queue.conf.update(task_ignore_result=True, worker_prefetch_multiplier=1,
                  broker_transport_options={"max_retries":1,"socket_connect_timeout":2})


def db():
    return psycopg.connect(host="127.0.0.1", port=55433, user="postgres", password=password(),
                           dbname="deepinsight", connect_timeout=3, row_factory=dict_row)


def init():
    with db() as c:
        knowledge.init(c)
        c.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id text PRIMARY KEY, question text NOT NULL, approval boolean NOT NULL,
            status text NOT NULL, checkpoint jsonb, result jsonb, owner text,
            retries int DEFAULT 0, created timestamptz DEFAULT now(), due timestamptz DEFAULT now())""")
        c.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS scope text NOT NULL DEFAULT 'web'")
        c.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS memory_enabled boolean NOT NULL DEFAULT false")
        c.execute("""CREATE TABLE IF NOT EXISTS events (
            seq bigserial PRIMARY KEY, job text REFERENCES jobs(id) ON DELETE CASCADE,
            kind text, data jsonb, ts timestamptz DEFAULT clock_timestamp())""")
        c.execute("CREATE INDEX IF NOT EXISTS job_events ON events(job,seq)")


def log(c, key, kind, data):
    c.execute("INSERT INTO events(job,kind,data) VALUES(%s,%s,%s)",(key,kind,Jsonb(data)))


def create(key, question, approval, scope="web", memory_enabled=False):
    with db() as c:
        added = c.execute("""INSERT INTO jobs(id,question,approval,status,scope,memory_enabled)
            VALUES(%s,%s,%s,'queued',%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
            (key,question,approval,scope,memory_enabled)).fetchone()
        if added:
            log(c,key,"state","queued")
        else:
            old = c.execute("SELECT question,approval,scope,memory_enabled FROM jobs WHERE id=%s",(key,)).fetchone()
            if old != dict(question=question,approval=approval,scope=scope,memory_enabled=memory_enabled):
                raise ValueError("请求编号已用于其他任务")
    return key


def transition(c,key,status,delay=0):
    c.execute("""UPDATE jobs SET status=%s,owner=NULL,due=now()+%s*interval '1 second'
                 WHERE id=%s""",(status,delay,key))
    log(c,key,"state",status)


def control(key, action):
    targets = {"pause": {"queued":"paused","running":"pausing"},
               "resume":{"paused":"queued"}, "approve":{"approval":"queued"},
               "cancel":{k:"cancelled" for k in ("queued","running","pausing","paused","approval")}}
    with db() as c:
        row = c.execute("SELECT status FROM jobs WHERE id=%s FOR UPDATE",(key,)).fetchone()
        if not row:
            raise KeyError
        status = targets.get(action,{}).get(row["status"])
        if not status:
            raise ValueError("当前任务状态不允许此操作")
        if status == "pausing":
            c.execute("UPDATE jobs SET status='pausing' WHERE id=%s",(key,))
            log(c,key,"state",status)
        else:
            if action == "approve":
                log(c,key,"progress","已确认研究计划")
            transition(c,key,status)
        return status


def retry(c,key,row):
    if row["status"]=="pausing":
        transition(c,key,"paused")
    elif row["retries"] < 2:
        c.execute("UPDATE jobs SET retries=retries+1 WHERE id=%s",(key,))
        log(c,key,"progress","执行中断，将从最近检查点重试")
        transition(c,key,"queued",2**(row["retries"]+1))
    else:
        log(c,key,"error","执行中断，已达到重试上限")
        transition(c,key,"failed")


def dispatch():
    # Postgres outbox survives a Redis outage or a crash between commit and publish.
    with db() as c:
        rows = c.execute("""SELECT id,status,retries FROM jobs WHERE due<=now()
            AND status IN ('queued','running','pausing') ORDER BY due LIMIT 10
            FOR UPDATE SKIP LOCKED""").fetchall()
        pending = []
        for row in rows:
            key = row["id"]
            if row["status"]!="queued":
                retry(c,key,row)
            else:
                c.execute("UPDATE jobs SET due=now()+interval '30 seconds' WHERE id=%s",(key,))
                pending.append(key)
    for key in pending:
        execute.delay(key)


def claim(key, owner):
    with db() as c:
        row = c.execute("""UPDATE jobs SET status='running',owner=%s,due=now()+interval '45 seconds'
            WHERE id=%s AND status='queued' RETURNING *""",(owner,key)).fetchone()
        if row:
            log(c,key,"state","running")
        return row


class Interrupted(Exception):
    pass


def locked(c,key,owner):
    row = c.execute("SELECT status,retries FROM jobs WHERE id=%s AND owner=%s FOR UPDATE",
                    (key,owner)).fetchone()
    if not row:
        raise Interrupted
    return row


async def perform(key,owner,job):
    trace_id.set(key)
    async def emit(kind,data):
        with db() as c:
            locked(c,key,owner)
            log(c,key,kind,data)

    async def save(snapshot):
        with db() as c:
            row = locked(c,key,owner)
            c.execute("UPDATE jobs SET checkpoint=%s WHERE id=%s",(Jsonb(snapshot),key))
            log(c,key,"checkpoint",snapshot["entry"])
            if job["approval"] and not job["checkpoint"]:
                transition(c,key,"approval")
            elif row["status"]=="pausing":
                transition(c,key,"paused")
            else:
                return
        raise Interrupted

    memory = []
    if job["memory_enabled"]:
        with db() as c:
            memory = knowledge.recall(c,job["question"])
    work = asyncio.create_task(run(job["question"],emit,job["checkpoint"],save,job["scope"],memory,db))
    try:
        async with asyncio.timeout(300):
            while not work.done():
                await asyncio.wait([work],timeout=3)
                if not work.done():
                    with db() as c:
                        locked(c,key,owner)
                        c.execute("UPDATE jobs SET due=now()+interval '45 seconds' WHERE id=%s",(key,))
            result = work.result()
            if result["report"].get("sections"):
                await emit("progress","数据分析 · 汇总引用来源并生成图表")
                try:
                    from analyst import analyze
                    result["report"]["analysis"] = await analyze(result)
                except Exception:
                    logging.exception("Analysis unavailable")
                    await emit("progress","统计工具暂不可用，已保留正文，可稍后重新生成图表。")
            return result
    finally:
        work.cancel()
        await asyncio.gather(work,return_exceptions=True)


@queue.task
def execute(key):
    owner = uuid4().hex
    job = claim(key,owner)
    if not job:
        return
    try:
        result = asyncio.run(perform(key,owner,job))
    except Interrupted:
        return
    except Exception as exc:
        with db() as c:
            row = locked(c,key,owner)
            if isinstance(exc,(TimeoutError,httpx.TransportError)):
                retry(c,key,row)
            else:
                if not isinstance(exc,ResearchError):
                    logging.exception("Job failed %s",key)
                log(c,key,"error",str(exc) if isinstance(exc,ResearchError) else "研究失败，请检查 Worker 日志")
                transition(c,key,"failed")
        return
    with db() as c:
        locked(c,key,owner)
        c.execute("UPDATE jobs SET result=%s WHERE id=%s",(Jsonb(result),key))
        log(c,key,"done",result["report"])
        transition(c,key,"completed")


