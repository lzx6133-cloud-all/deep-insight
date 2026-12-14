"""Offline workflow regression and opt-in paired verification with public synthetic inputs."""
import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from unittest.mock import patch

import httpx

import research
from evidence import VERIFY, verification_payload
from workflow import run

OUT = Path(__file__).parent / "evaluations"
MODES = {"full":{}, "serial":{"concurrency":1}, "no_replan":{"allow_replan":False},
         "repeated_evidence":{"compact":False}}


def fixtures():
    for i in range(100):
        category = ("direct","duplicate","missing","dependent","insufficient")[i%5]
        topic = ("展馆","园区","车站","图书馆","剧院","展厅","教室","实验室","场馆","中心")[i//10]
        key = f"{topic}X{i:03}"
        a,b = f"{100+i}个座位",f"{31+i}盏灯"
        facts = [a] if category=="insufficient" else [a,b]
        yield dict(id=i,category=category,question=f"模拟{key}有多少座位和灯？",expected=facts,
                   corpus={"A":f"{key}共有{a}。","B":f"{key}共有{b}。"},key=key)


async def trial(case, options):
    kind = case["category"]
    emitted=[]
    sizes=[]
    async def emit(event, data):
        emitted.append(event)

    async def generate(client,prompt,data,search,usage):
        sizes.append(len(json.dumps(data,ensure_ascii=False)))
        if search:
            await asyncio.sleep(.015)
            q=data["query"]
            if q=="B" and kind in ("missing","insufficient"):
                return []
            if q=="B" and kind=="dependent" and not data["context"]:
                return []
            url="https://fixture.invalid/"+("B" if q=="C" else q)
            return [{"url":url},{"url":url+"#dup"}] if kind=="duplicate" else [{"url":url}]
        if "tasks" in prompt:
            return dict(tasks=[dict(id="a",query="A"),dict(id="b",query="B",
                             deps=["a"] if kind=="dependent" else [])])
        if "action" in prompt:
            return dict(action="finish")
        if "gaps" in prompt:
            missing=not any("盏灯" in p["text"] for p in data["sources"])
            return dict(gaps="灯数未知" if missing else "",query="C" if missing else "")
        if "supported" in prompt:
            def supported(row):
                docs = [data["evidence"][k] for k in row["refs"]] if "refs" in row else [
                    p["text"] for p in row["evidence"]]
                return any(row["body"] in text for text in docs)
            return dict(supported=[r["claim"] for r in data["claims"] if supported(r)])
        return dict(sections=[dict(title="记录",body=p["text"],refs=[p["id"]]) for p in data["evidence"]]
                    +[dict(title="无依据",body="所有座位均已售罄",refs=[1])])

    async def read(client,url):
        if kind=="insufficient" and url.endswith("B"):
            return ""
        return case["corpus"][url[-1]]

    start=time.perf_counter()
    with patch.object(research,"generate",generate),patch.object(research,"read_page",read):
        result=await run(case["question"],emit,transport=httpx.MockTransport(lambda request: httpx.Response(500)),**options)
    report=result["report"]
    bodies="".join(s["body"] for s in report["sections"])
    refs_ok=all(any(row["body"] in result["sources"][p["source"]-1]["text"][p["start"]:p["end"]]
                    for p in row.get("evidence",[])) for row in report["sections"])
    ok=(all(f in bodies for f in case["expected"]) and "售罄" not in bodies and refs_ok
        and not report.get("partial") and (kind!="insufficient" or "灯数未知" in report["gaps"])
        and len({s["url"] for s in result["sources"]})==len(result["sources"]))
    return dict(case=case["id"],ok=bool(ok),citations=refs_ok,ms=round((time.perf_counter()-start)*1000,2),
                calls=result["usage"]["calls"],chars=sum(sizes),rounds=result["rounds"])


def save(name,data):
    OUT.mkdir(exist_ok=True)
    (OUT/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")


async def offline():
    cases=list(fixtures())
    save("cases.json",cases)
    rows=[]
    for case in cases:
        for mode,options in MODES.items():
            rows.append(dict(mode=mode,**await trial(case,options)))
    summary={}
    for mode in MODES:
        group=[r for r in rows if r["mode"]==mode]
        summary[mode]=dict(total=len(group),passed=sum(r["ok"] for r in group),
            citations=sum(r["citations"] for r in group),median_ms=round(statistics.median(r["ms"] for r in group),2),
            calls=sum(r["calls"] for r in group),chars=sum(r["chars"] for r in group))
    save("offline.json",dict(summary=summary,rows=rows))
    print(summary)
    if summary["full"]["passed"]!=len(cases):
        raise SystemExit(1)


def verification_case(i):
    name=["青松","白杨","蔚蓝","星云"][i]
    facts=[f"{name}有{81+i}个座位。",f"{name}有{24+i}盏灯。",f"{name}周一闭馆。"]
    text="".join(facts)+"本材料是模拟场馆设施清单。登记时间为四月，核查内容为设施数量和开放时间，不涉及票价、客流量或预订情况。"
    evidence=[dict(id=1,source=1,start=0,end=len(text),text=text,origin="document")]
    return [dict(claim=n,title="场馆信息",body=body,evidence=evidence)
            for n,body in enumerate(facts+[f"{name}有999个座位。"],1)]


async def live():
    records=[]
    async with httpx.AsyncClient() as client:
        for i in range(4):
            items=verification_case(i)
            for mode in (["compact","repeated"] if i%2 else ["repeated","compact"]):
                usage={}
                async def record(stats):
                    usage.update(stats)
                payload=verification_payload(items) if mode=="compact" else dict(claims=items)
                start=time.perf_counter()
                response=await research.generate(client,VERIFY,payload,False,record)
                records.append(dict(case=i,mode=mode,model=research.model_name.get(),
                                input=usage["input_tokens"],output=usage["output_tokens"],
                                seconds=round(time.perf_counter()-start,2),verdict=response["supported"],
                                ok=sorted(response["supported"])==[1,2,3]))
                save("live.json",records)
                print(records[-1],flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true",help="8 paid model calls on synthetic claims")
    asyncio.run(live() if parser.parse_args().live else offline())

