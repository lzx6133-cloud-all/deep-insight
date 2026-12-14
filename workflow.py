import asyncio
from functools import lru_cache
from dataclasses import asdict
from typing import TypedDict

import httpx
from langgraph.graph import END, START, StateGraph

import research
import knowledge
from evidence import Context, VERIFY, attach, claims, excerpts, verification_payload
from runtime import Exhausted, Runtime, Task, plan_tasks


class State(TypedDict, total=False):
    tasks: list[Task]
    ready: list[Task]
    rounds: int
    gaps: str
    next_node: str
    report: dict


@lru_cache(maxsize=1)
def tls_context():
    return httpx.create_ssl_context()


async def run(question, emit, resume=None, save=None, scope="web", memory=None, db=None,
              *, concurrency=2, allow_replan=True, compact=True, transport=None):
    async with httpx.AsyncClient(verify=tls_context() if transport is None else True,
                                 transport=transport) as client:
        rt = Runtime(client, emit)
        context = Context(rt, question)
        initial = {"rounds": 0}
        entry = "planner"
        memory = memory or []
        if memory:
            await emit("progress","记忆召回 · "+"、".join(m["label"] for m in memory))
        if resume:
            rt.sources = resume["sources"]
            rt.seen = set(resume["seen"])
            context.history = resume["history"]
            rt.__dict__.update({k: resume["meter"][k] for k in
                                ("calls","searches","tokens_in","tokens_out","metered","limit")})
            initial = dict(tasks=[Task(**t) for t in resume["tasks"]],
                           rounds=resume["rounds"], gaps=resume["gaps"])
            entry = resume["entry"]
            await emit("restore", dict(tasks=resume["tasks"], sources=rt.sources, usage=rt.stats()))

        async def checkpoint(state, target):
            if save:
                await save(dict(entry=target, tasks=[asdict(t) for t in state["tasks"]],
                                rounds=state["rounds"], gaps=state["gaps"], sources=rt.sources,
                                seen=list(rt.seen), history=context.history,
                                meter={k:getattr(rt,k) for k in
                                       ("calls","searches","tokens_in","tokens_out","metered","limit")}))

        async def planner(state):
            await emit("progress", "规划员 · 拆解研究方向和前置依赖")
            if scope!='library':
                try:
                    plan = await rt.ask(
                        '生成2至3个互补检索任务，尽量并行，仅确实需要前置结果才填写依赖。'
                        '输出 JSON {"tasks":[{"id":"T1","query":"关键词组合","deps":[]},{"id":"T2","query":"关键词组合","deps":[]}]}',
                        dict(question=question, planning_hints=memory) if memory else question)
                    tasks = plan_tasks(plan["tasks"])
                except (ValueError, KeyError, TypeError, AttributeError):
                    await emit("progress", "计划结构异常，改用原问题检索")
                    tasks = [Task("T1", question, [])]
            if scope=="library":
                tasks = [Task("KB",question,[])]
            elif scope=="hybrid":
                key = next(k for k in ("KB","KB1","KB2","KB3") if all(t.id!=k for t in tasks))
                tasks.insert(0, Task(key,question,[]))
            await emit("plan", [t.query for t in tasks])
            for task in tasks:
                await rt.update(task, "pending")
            result = {"tasks": tasks, "rounds": 0, "gaps": ""}
            await checkpoint(result, "supervisor")
            return result

        async def supervisor(state):
            tasks = state["tasks"]
            failed = {t.id for t in tasks if t.status in ("empty", "failed", "blocked")}
            completed = {t.id for t in tasks if t.status == "done"}
            for _ in tasks:
                for t in tasks:
                    if t.status == "pending" and failed.intersection(t.deps):
                        await rt.update(t, "blocked")
                        failed.add(t.id)
            ready = [t for t in tasks if t.status == "pending" and set(t.deps) <= completed][:concurrency]
            if ready:
                await emit("progress", "调度员 · 执行 " + "、".join(t.id for t in ready))
            return dict(ready=ready, next_node="researchers" if ready else "reviewer")

        async def documents(task):
            await rt.update(task,"running")
            await emit("progress","知识库 · 检索相关文档片段")
            try:
                hits, method = await asyncio.to_thread(knowledge.search,db,task.query)
            except (research.ResearchError,httpx.HTTPError,ValueError,KeyError):
                await rt.update(task,"failed")
                await emit("progress","知识库检索失败，请检查向量接口")
                return
            await emit("progress",f"{method} · {len(hits)} 个片段")
            for hit in hits:
                source = dict(id=len(rt.sources)+1,task=task.id,kind="document",doc=hit["doc"],
                              chunk=hit["id"],title=hit["name"]+" · "+hit["location"],
                              text=hit["text"],rrf=hit["rrf"],score=hit.get("score"))
                rt.sources.append(source)
                task.count += 1
                await emit("source",source)
            await rt.update(task,"done" if hits else "empty")

        async def researchers(state):
            async with asyncio.TaskGroup() as group:
                for task in state["ready"]:
                    local = scope=="library" or (scope=="hybrid" and task.id == state["tasks"][0].id)
                    group.create_task(documents(task) if local else rt.researcher(task))
            await checkpoint(state, "supervisor")
            return {"tasks": state["tasks"]}

        async def reviewer(state):
            await emit("progress", "审核员 · 检查证据覆盖和冲突")
            tasks = state["tasks"]
            focus = state["gaps"] + " " + " ".join(t.query for t in tasks)
            selected = await context.select("审核", focus, 4000)
            try:
                review = await rt.ask(
                    '核查证据是否覆盖原问题。输出 JSON {"gaps":"缺失或矛盾，充分则留空","query":"仅需补查时给出一个不同于已有任务的新检索词，否则留空"}',
                    dict(question=question, tasks=[asdict(t) for t in tasks], sources=selected))
                gaps = str(review.get("gaps") or "")
                query = str(review.get("query") or "").strip()[:150]
            except (Exhausted, ValueError, KeyError, AttributeError, httpx.HTTPError) as exc:
                gaps, query = (str(exc) if isinstance(exc, Exhausted) else "自动审核未完成"), ""
            # Leave room for one search, a new review, drafting and verification.
            room = rt.limit - rt.tokens_in - rt.tokens_out
            if (allow_replan and scope!="library" and query and room >= 22000 and state["rounds"] < 2 and rt.searches < 6 and rt.calls < 14
                    and query.casefold() not in {t.query.casefold() for t in tasks}):
                key = next(f"R{i}" for i in range(1, 8) if f"R{i}" not in {t.id for t in tasks})
                extra = Task(key, query, [])
                await emit("progress", "补充研究 · " + (gaps or query))
                await rt.update(extra, "pending")
                result = dict(tasks=tasks+[extra], rounds=state["rounds"]+1, gaps=gaps, next_node="supervisor")
                await checkpoint(result, "supervisor")
                return result
            if query and not gaps:
                gaps = "尚需核查：" + query
            missing = [t.query for t in tasks if t.status != "done"]
            if missing:
                gaps += " 未取得独立资料的任务：" + "、".join(missing)
            await checkpoint(dict(state, gaps=gaps), "writer")
            return dict(gaps=gaps, next_node="writer")

        async def writer(state):
            if not rt.sources:
                raise research.ResearchError("没有匹配的可引用资料，未生成报告。请检查研究过程或调整问题。")
            await emit("progress", "撰写员 · 整理报告并校验引用")
            focus = state["gaps"] + " " + " ".join(t.query for t in state["tasks"] if t.status == "done")
            selected = await context.select("撰写", focus, 5600)
            try:
                # Keep offsets and original source IDs local: the writer needs one ID namespace.
                payload = dict(question=question, evidence=[
                    {k:p[k] for k in ("id","origin","text")} for p in selected], gaps=state["gaps"])
                if memory:
                    payload["style_preferences"] = [m for m in memory if m["kind"]=="preference"]
                hint = " 可参考 style_preferences 的格式偏好，不能将记忆当作事实证据。"
                if scope=="hybrid":
                    hint += " 文档与网页都有相关证据时，分别说明本地材料和公开资料的结论与差异，各自引用。"
                for attempt in range(2):
                    try:
                        result = await rt.ask(research.WRITER+hint,payload,final=True)
                        draft = research.build_report(question, result, selected, state["gaps"])
                        break
                    except Exhausted:
                        raise
                    except (research.InvalidDraft, ValueError, KeyError, TypeError, AttributeError):
                        if attempt or rt.calls>16 or rt.limit-rt.tokens_in-rt.tokens_out<8000:
                            raise
                        await emit("progress","撰写员 · 引用格式未通过，重新生成一次")
                        hint += (f" 上次格式有误。refs 仅填 1 至 {len(selected)} 的整数数组，"
                                 "正文不写方括号或来源编号，不写缺乏直接证据的数字。")
                await emit("progress", "核验员 · 逐条对照引用原文")
                items = claims(draft, selected)
                verdict = await rt.ask(VERIFY, verification_payload(items) if compact else dict(claims=items), final=True)
                report = attach(draft, items, verdict)
                if not report["sections"]:
                    report = excerpts(question, selected, report["gaps"])
            except (research.ResearchError, ValueError, KeyError, AttributeError, TypeError, httpx.HTTPError) as exc:
                reason = str(exc) if isinstance(exc, research.ResearchError) else "生成或核验未完成。"
                report = excerpts(question, selected, reason + " " + state["gaps"])
            report["context"] = context.history
            await emit("usage", rt.stats())
            return {"report": report}

        graph = StateGraph(State)
        for node in (planner, supervisor, researchers, reviewer, writer):
            graph.add_node(node.__name__, node)
        graph.add_edge(START, entry)
        graph.add_edge("planner", "supervisor")
        graph.add_conditional_edges("supervisor", lambda s: s["next_node"], ["researchers", "reviewer"])
        graph.add_edge("researchers", "supervisor")
        graph.add_conditional_edges("reviewer", lambda s: s["next_node"], ["supervisor", "writer"])
        graph.add_edge("writer", END)
        state = await graph.compile().ainvoke(initial, {"recursion_limit": 32})
        return dict(report=state["report"], sources=rt.sources, tasks=[asdict(t) for t in state["tasks"]],
                    rounds=state["rounds"], usage=rt.stats())



