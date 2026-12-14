"""One budget and tool loop per research run. No shared process-level state."""
import asyncio
import os
from dataclasses import asdict, dataclass
from urllib.parse import urldefrag

import httpx

import research
from observability import Attempt
from evidence import retrieve


class Exhausted(research.ResearchError):
    pass


@dataclass
class Task:
    id: str
    query: str
    deps: list[str]
    status: str = "pending"
    count: int = 0


def plan_tasks(rows):
    tasks = []
    for row in rows[:3]:
        key = row["id"]
        query = row["query"].strip()[:150]
        deps = row.get("deps", [])
        if (not isinstance(key, str) or not key or not query or not isinstance(deps, list)
                or not all(isinstance(dep, str) for dep in deps)
                or any(t.id == key or t.query == query for t in tasks)):
            raise ValueError("invalid task")
        tasks.append(Task(key, query, deps))
    if not tasks:
        raise ValueError("empty plan")
    done = set()
    for _ in tasks:
        done.update(t.id for t in tasks if set(t.deps) <= done)
    if len(done) != len(tasks):
        raise ValueError("cycle or unknown dependency")
    return tasks


class Runtime:
    def __init__(self, client, emit):
        self.client, self.emit = client, emit
        self.sources, self.seen = [], set()
        self.limit = max(1, int(os.getenv("DI_TOKEN_LIMIT", "50000")))
        self.calls = self.searches = self.tokens_in = self.tokens_out = self.metered = 0
        self.prices = [os.getenv("DI_" + key) for key in ("INPUT_PER_M", "OUTPUT_PER_M", "SEARCH_PRICE")]

    def stats(self):
        cost = None
        if all(self.prices) and self.calls == self.metered:
            a, b, c = map(float, self.prices)
            cost = round((self.tokens_in*a + self.tokens_out*b)/1e6 + self.searches*c, 6)
        return dict(calls=self.calls, searches=self.searches, input=self.tokens_in, output=self.tokens_out,
                    tokens=self.tokens_in+self.tokens_out, limit=self.limit, metered=self.metered, yuan=cost)

    async def record(self, usage):
        if "input_tokens" in usage and "output_tokens" in usage:
            self.tokens_in += usage["input_tokens"]
            self.tokens_out += usage["output_tokens"]
            self.metered += 1
        await self.emit("usage", self.stats())

    async def ask(self, prompt, data, search=False, final=False):
        route = "SEARCH" if search else "WRITER" if final else "GENERAL"
        primary = os.getenv("DI_MODEL_"+route,"qwen-plus")
        fallback = os.getenv("DI_MODEL_FALLBACK","qwen-turbo")
        for model in dict.fromkeys([primary, fallback]):
            token = research.model_name.set(model)
            attempt = Attempt(route,model,model!=primary)
            ok = False
            try:
                await self.emit("model",dict(route=route,model=model,fallback=model!=primary))
                answer = await self._attempt(prompt,data,search,final,attempt)
                ok = True
                return answer
            except (research.TemporaryFailure,httpx.TransportError):
                if model==fallback or not fallback:
                    raise
                await self.emit("progress",f"{model} 暂不可用，切换至 {fallback}")
            finally:
                research.model_name.reset(token)
                await self.emit("timing",attempt.finish(ok))

    async def _attempt(self, prompt, data, search, final,attempt):
        # No await between checking and reserving a call on the shared event loop.
        if self.calls >= (18 if final else 17) or self.tokens_in + self.tokens_out >= self.limit:
            raise Exhausted("已达到调用或 Token 预算")
        if search and self.searches >= 6:
            raise Exhausted("已达到检索次数上限")
        self.calls += 1
        self.searches += int(search)
        async def meter(usage):
            if "input_tokens" in usage and "output_tokens" in usage:
                attempt.info.update(input=usage["input_tokens"],output=usage["output_tokens"])
            await self.record(usage)
        return await research.generate(self.client, prompt, data, search, meter)

    async def update(self, task, status):
        task.status = status
        await self.emit("task", asdict(task))

    async def read(self, task, hits):
        batch = []
        for hit in hits:
            url = urldefrag(hit.get("url") or "")[0]
            if url.startswith("https://") and url not in self.seen:
                self.seen.add(url)
                batch.append((url, str(hit.get("title") or url)))
            if len(batch) == 5:
                break
        pages = await asyncio.gather(*(research.read_page(self.client, url) for url, _ in batch))
        for (url, title), text in zip(batch, pages):
            if text:
                src = dict(id=len(self.sources)+1, title=" ".join(title.split())[:140],
                           url=url, text=text, task=task.id)
                self.sources.append(src)
                task.count += 1
                await self.emit("source", src)
                if task.count >= 2:
                    break

    async def researcher(self, task):
        await self.update(task, "running")
        upstream = [s for s in self.sources if s["task"] in task.deps]
        context = [p["text"] for p in retrieve(upstream, task.query, 1000)]
        query = task.query
        try:
            for step in range(2):
                await self.emit("progress", f"研究员 {task.id} · {query}")
                hits = await self.ask("联网搜索当前问题，结合前置资料消歧，优先官方原文。",
                                      dict(query=query, context=context), search=True)
                await self.read(task, hits)
                if step or task.count >= 2 or self.searches >= 6 or self.limit-self.tokens_in-self.tokens_out < 22000:
                    break
                own = [s for s in self.sources if s["task"] == task.id]
                observations = [p["text"] for p in retrieve(own, task.query, 900)]
                action = await self.ask(
                    '根据已读原文判断是否需要换词搜索。输出 JSON {"action":"search或finish","query":"新搜索词"}',
                    dict(goal=task.query, observations=observations, previous=query))
                new_query = str(action.get("query") or "").strip()[:150]
                if action.get("action") != "search" or not new_query or new_query == query:
                    break
                query = new_query
        except (research.ResearchError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            await self.emit("progress", f"研究员 {task.id} · {exc if isinstance(exc,research.ResearchError) else '请求或解析失败'}")
            if not task.count:
                return await self.update(task, "failed")
        await self.update(task, "done" if task.count else "empty")

