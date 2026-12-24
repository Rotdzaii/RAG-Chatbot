"""Bounded, content-free timings and decision codes for a single request."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter
import json
import logging

from rag.progress import current

_active = ContextVar("qa_audit", default=None)
_log = logging.getLogger("uvicorn.error")


@contextmanager
def audit_request():
    request = current.get()
    audit = {"request_id": str(request.request_id) if request else None, "steps": []}
    start = perf_counter()
    token = _active.set((start, audit))
    try:
        yield
    finally:
        _active.reset(token)
        audit["total_ms"] = round((perf_counter() - start) * 1000)
        _log.info("rag_turn %s", json.dumps(audit, separators=(",", ":")))


def record(step: str, **metrics):
    """Call only with constant codes, counts, timings or passage positions."""
    state = _active.get()
    if state is None:
        return
    start, audit = state
    if len(audit["steps"]) < 48:
        audit["steps"].append({"step": step, "at_ms": round((perf_counter() - start) * 1000), **metrics})
