import asyncio
import gzip
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from benchmark import fixtures, trial, verification_case
from evidence import verification_payload


def test_compact_verification():
    items=verification_case(0)
    result=verification_payload(items)
    assert len(result["evidence"])==1
    assert [row["refs"] for row in result["claims"]]==[["E1"]]*4


def test_gap_ablation():
    case=list(fixtures())[2]
    assert asyncio.run(trial(case,{}))["ok"]
    assert not asyncio.run(trial(case,{"allow_replan":False}))["ok"]


def test_local_trace_receiver():
    received=[]
    class Capture(BaseHTTPRequestHandler):
        def do_POST(self):
            data=self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Content-Encoding")=="gzip":
                data=gzip.decompress(data)
            received.append((self.path,data))
            self.send_response(200)
            self.send_header("Content-Type","application/x-protobuf")
            self.end_headers()

    with HTTPServer(("127.0.0.1",0),Capture) as server:
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            env=dict(os.environ,LANGFUSE_PUBLIC_KEY="pk-lf-local-test",LANGFUSE_SECRET_KEY="sk-lf-local-test",
                     LANGFUSE_BASE_URL=f"http://127.0.0.1:{server.server_port}")
            subprocess.run([sys.executable,"-c",
                "from observability import *;trace_id.set('1'*32);"
                "a=Attempt('GENERAL','local-mock',False);a.info.update(input=5,output=2);"
                "a.finish(True);client().flush()"],env=env,check=True,timeout=30)
            assert any("traces" in path and b"local-mock" in data for path,data in received)
        finally:
            server.shutdown()
            thread.join()



def test_writer_retries_invalid_refs(monkeypatch):
    import knowledge
    import research
    import workflow
    drafts = []
    async def generate(client,prompt,data,search,usage):
        if "supported" in prompt:
            return {"supported":[1]}
        if "gaps" in prompt:
            return {"gaps":"","query":""}
        drafts.append(data)
        assert set(data["evidence"][0])=={"id","origin","text"}
        return {"sections":[dict(title="测试",body="正文",refs=[999 if len(drafts)==1 else 1])]}
    async def emit(*args):
        pass
    monkeypatch.setattr(research,"generate",generate)
    monkeypatch.setattr(knowledge,"search",lambda *a:([dict(id=1,doc="d",name="样本",location="1",
                                                         text="正文",rrf=.1)],"测试"))
    result=asyncio.run(workflow.run("问题",emit,scope="library"))
    assert len(drafts)==2 and result["report"]["checked"]==1
