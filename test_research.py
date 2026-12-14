import asyncio
import json

import pytest
from fastapi.testclient import TestClient

import app
import research

client = TestClient(app.app)


def test_question_validation():
    for question in ("", "  ", "a"*501):
        assert client.post("/research", json={"question": question}).status_code == 422


def test_url_policy():
    for url in ("file:///tmp/test", "https://127.0.0.1", "https://[::1]", "https://example.org:8000"):
        assert not asyncio.run(research.public_url(url))


def test_invalid_refs():
    with pytest.raises(research.ResearchError):
        research.build_report("问题", {"sections":[{"body":"断言","refs":[True,0,2]}]}, [{}], "")


def test_unverified_percentage():
    result = {"sections":[
        {"title":"例一", "body":"提升5%", "refs":[1]},
        {"title":"例二", "body":"提升15%", "refs":[1]},
    ]}
    report = research.build_report("测试", result, [{"text":"某实验提升15%"}], "")
    assert [row["title"] for row in report["sections"]] == ["例二"]
    assert "省略" in report["gaps"]


@pytest.mark.parametrize("readable", [True, False])
def test_workflow(monkeypatch, tmp_path, readable):
    monkeypatch.setattr(app, "ROOT", tmp_path)
    results = iter([
        {"tasks":[{"id":"A","query":"A"},{"id":"B","query":"B"}]},
        [{"url":"https://example.org/#one","title":"A"}],
        [{"url":"https://example.org/#two","title":"B"}],
        {"gaps":"缺少资料","query":"C"},
        [{"url":"https://example.net/","title":"C"}],
        {"gaps":"样本有限"},
        {"sections":[{"title":"结论","body":"示例","refs":[1,1,2]}]},
        {"supported":[1]},
    ])

    async def fake_generate(client, prompt, data, search, usage):
        await usage({"input_tokens":10,"output_tokens":5})
        if "action" in prompt:
            return {"action":"finish"}
        return next(results)

    async def fake_read(client, url):
        return url if readable else ""

    monkeypatch.setattr(research, "generate", fake_generate)
    monkeypatch.setattr(research, "read_page", fake_read)
    res = client.post("/research", json={"question":"研究示例"})
    assert "text/event-stream" in res.headers["content-type"]
    events = [json.loads(s[6:]) for s in res.text.splitlines() if s.startswith("data: ")]
    assert any("补充研究" in str(e) for e in events)
    last = events[-1]
    if readable:
        assert last["kind"] == "done"
        assert last["data"]["sections"][0]["refs"] == [1,2]
        assert last["data"]["checked"] == 1
        assert len(last["data"]["sections"][0]["evidence"]) == 2
        saved = next((tmp_path / "runs").glob("*.json"))
        assert len(json.loads(saved.read_text(encoding="utf-8"))["sources"]) == 2
    else:
        assert last["kind"] == "error"
        assert not (tmp_path / "runs").exists()


