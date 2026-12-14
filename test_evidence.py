import pytest

import research
from evidence import attach, claims, excerpts, passages, retrieve


def test_recall_late_evidence_and_offsets():
    source = dict(id=9, text="🌿背景。" * 900 + "混合检索提高召回率。")
    chunks = list(passages(source))
    assert "".join(p["text"] for p in chunks) == source["text"]
    selected = retrieve([source], "混合检索 召回率", 440)
    assert sum(len(p["text"]) for p in selected) <= 440
    best = selected[0]
    assert "召回率" in best["text"]
    assert source["text"][best["start"]:best["end"]] == best["text"]


def test_retrieval_changes_with_question():
    sources = [dict(id=1,text="锂电池的续航"), dict(id=2,text="大模型推理成本")]
    assert retrieve(sources,"续航")[0]["source"] == 1
    assert retrieve(sources,"推理")[0]["source"] == 2


def test_duplicate_content_and_conflicting_numbers():
    a = "基准测试中的实验条件设置固定批次和评测集，报告显示准确率为 80%"
    sources = [dict(id=i,text=t) for i,t in enumerate([a,a,a.replace("80","90")],1)]
    assert len(retrieve(sources,"实验")) == 2


def test_claim_maps_to_original_source_and_rejection():
    selected = retrieve([dict(id=5,text="技术"), dict(id=6,text="研究")],"研究")
    rows = [dict(title="结论",body="正文",refs=[n]) for n in [1,2]]
    report = research.build_report("题目",dict(sections=rows),selected,"")
    items = claims(report,selected)
    final = attach(report,items,dict(supported=[1,"2",False,60]))
    assert len(final["sections"]) == 1
    row = final["sections"][0]
    assert row["refs"] == [6]
    assert row["evidence"] == [dict(source=6,start=0,end=2)]
    assert "省略" in final["gaps"]


def test_mixed_bad_id_drops_whole_claim():
    with pytest.raises(research.ResearchError):
        research.build_report("问题",dict(sections=[dict(title="标题",body="内容",refs=[1,3])]),
                              [dict(text="内容")],"")


def test_excerpt_is_not_a_verified_conclusion():
    selected = retrieve([dict(id=5,text="原文")],"问题")
    report = excerpts("问题",selected,"核验失败")
    assert report["partial"] and "checked" not in report
    assert report["sections"][0]["body"] == "原文"

