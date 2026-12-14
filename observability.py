"""Explicit metadata only. No prompts, source text, reports or user inputs."""
import logging
import os
from contextvars import ContextVar
from functools import lru_cache
from time import perf_counter

trace_id=ContextVar("trace_id",default=None)


@lru_cache(maxsize=1)
def client():
    if not all(os.getenv("LANGFUSE_"+k) for k in ("PUBLIC_KEY","SECRET_KEY","BASE_URL")):
        return None
    from langfuse import Langfuse
    return Langfuse(base_url=os.environ["LANGFUSE_BASE_URL"],timeout=2)


class Attempt:
    def __init__(self, route, model, fallback):
        self.info=dict(route=route,model=model,fallback=fallback)
        self.start=perf_counter()
        self.span=None
        try:
            key=trace_id.get()
            if key and client():
                self.span=client().start_observation(name=route,as_type="generation",model=model,
                    trace_context={"trace_id":key},metadata={"fallback":fallback})
        except Exception:
            logging.warning("Tracing unavailable")

    def finish(self, ok):
        self.info.update(ok=ok,ms=round(1000*(perf_counter()-self.start)))
        if self.span:
            try:
                self.span.update(level="DEFAULT" if ok else "ERROR",
                    usage_details={k:self.info[k] for k in ("input","output") if k in self.info})
                self.span.end()
            except Exception:
                logging.warning("Trace delivery unavailable")
        return self.info

