import asyncio

import pytest

import research
from runtime import Runtime, plan_tasks
from workflow import run


@pytest.mark.parametrize("rows", [
    [{"id":"A", "query":"a","deps":["X"]}],
    [{"id":"A", "query":"a","deps":["B"]},{"id":"B","query":"b","deps":["A"]}],
    [{"id":"A", "query":"a"},{"id":"A", "query":"b"}],
])
def test_reject_invalid_dag(rows):
    with pytest.raises(ValueError):
        plan_tasks(rows)


async def ignore(*args):
    pass


def test_concurrent_dependencies_and_retry(monkeypatch):
    active = set()
    calls = []
    tasks = [{"id":"a","query":"first"}, {"id":"b","query":"second"},
             {"id":"c","query":"last","deps":["a","b"]}]

    async def generate(client, prompt, data, search, usage):
        await usage(dict(input_tokens=10, output_tokens=2))
        if search:
            q = data["query"]
            calls.append(q)
            active.add(q)
            if q == "first":
                await asyncio.sleep(.01)
                assert "second" in calls
            if q == "last":
                assert active == {"last"}
                assert len(data["context"]) == 2
            active.remove(q)
            if q == "second":
                return []
            return [{"url":"https://example.org/"+q}]
        if "action" in prompt:
            if not data["observations"]:
                return {"action":"search","query":"retry"}
            return {"action":"finish"}
        if "supported" in prompt:
            return {"supported":[1]}
        if "tasks" in prompt:
            return {"tasks":tasks}
        if "gaps" in prompt:
            return {"gaps":"","query":""}
        return {"sections":[{"title":"结论","body":"正文","refs":[1]}]}

    async def read(*args):
        return args[-1]

    monkeypatch.setattr(research, "generate", generate)
    monkeypatch.setattr(research, "read_page", read)
    monkeypatch.setenv("DI_INPUT_PER_M","1")
    monkeypatch.setenv("DI_OUTPUT_PER_M","5")
    monkeypatch.setenv("DI_SEARCH_PRICE","0.01")
    result = asyncio.run(run("研究", ignore))
    assert calls == ["first","second","retry","last"]
    assert all(t.status == "pending" for t in plan_tasks(tasks))
    assert [t["status"] for t in result["tasks"]] == ["done"]*3
    stats = result["usage"]
    assert stats["tokens"] == stats["calls"]*12
    assert stats["yuan"] == pytest.approx(.04+stats["calls"]*.00002)


def test_budget_partial(monkeypatch):
    monkeypatch.setenv("DI_TOKEN_LIMIT","20")
    async def generate(client, prompt, data, search, usage):
        await usage(dict(input_tokens=8,output_tokens=2))
        if search:
            return [{"url":"https://example.org"}]
        return {"tasks":[{"id":"a","query":"one"},{"id":"b","query":"two","deps":["a"]}]}

    async def read(*args):
        return "原文"
    monkeypatch.setattr(research, "generate", generate)
    monkeypatch.setattr(research, "read_page", read)
    result = asyncio.run(run("研究",ignore))
    assert result["usage"]["calls"] == 2
    assert result["report"]["partial"]
    assert result["tasks"][1]["status"] == "failed"


def test_replan_cap_and_skipped_dependency(monkeypatch):
    async def generate(client, prompt, data, search, usage):
        if search:
            return [] if data["query"] == "one" else [{"url":"https://example.org/"+data["query"]}]
        if "supported" in prompt:
            return {"supported":[1]}
        if "tasks" in prompt:
            return {"tasks":[{"id":"a","query":"one"},{"id":"b","query":"two","deps":["a"]}]}
        if "action" in prompt:
            return {"action":"finish"}
        if "gaps" in prompt:
            return {"query":"extra"+str(len(data["tasks"])), "gaps":"未覆盖"}
        return {"sections":[{"title":"结论","body":"正文","refs":[1]}]}

    async def read(*args):
        return "原文"
    monkeypatch.setattr(research, "generate", generate)
    monkeypatch.setattr(research, "read_page", read)
    result = asyncio.run(run("研究",ignore))
    assert result["rounds"] == 2
    assert result["tasks"][1]["status"] == "blocked"
    assert len(result["tasks"]) == 4



@pytest.mark.parametrize("search,cap", [(True,6),(False,17)])
def test_call_reservations(monkeypatch, search, cap):
    async def generate(*args):
        await asyncio.sleep(0)
        return "ok"

    async def flood():
        rt = Runtime(None, ignore)
        results = await asyncio.gather(*(rt.ask("",{},search=search) for _ in range(25)),
                                       return_exceptions=True)
        assert results.count("ok") == cap
        assert rt.calls == cap
        if not search:
            assert await rt.ask("",{},final=True) == "ok"
            with pytest.raises(research.ResearchError):
                await rt.ask("",{},final=True)

    monkeypatch.setattr(research,"generate",generate)
    asyncio.run(flood())

