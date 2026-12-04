"""POST SSE with public draft snapshots and one committed terminal result."""
import asyncio
import json
import logging
from threading import Event
from time import perf_counter
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from auth import AuthenticatedUser, get_authenticated_user
from config import settings
from rag.progress import ProgressContext, QuestionCancelled, current
from rag.router import QuestionRequest, answer_question_request, question_fingerprint

router = APIRouter()
LOGGER = logging.getLogger("uvicorn.error")


class ProgressQuestionRequest(QuestionRequest):
    request_id: UUID


@router.post("/questions/stream")
async def stream_question(request: ProgressQuestionRequest,
    user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
) -> StreamingResponse:
    payload = QuestionRequest.model_validate(request.model_dump(exclude={"request_id"}))
    fingerprint = question_fingerprint(payload)
    started = perf_counter()

    async def events():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        cancelled = Event()

        def put(event: str, **data):
            if not cancelled.is_set() and not loop.is_closed():
                loop.call_soon_threadsafe(queue.put_nowait, (event, {"request_id": str(request.request_id), **data}))

        def worker():
            previous = None

            def stage(value):
                nonlocal previous
                if value != previous:
                    put("progress", stage=value)
                    previous = value

            token = current.set(ProgressContext(request.request_id, fingerprint, cancelled, stage,
                                                partial=lambda snapshot: put("partial", **snapshot)))
            try:
                response = answer_question_request(payload, user)
                put("result", response=response.model_dump(mode="json"))
            except QuestionCancelled:
                # A disconnected browser cannot receive events. A connected
                # client still needs a terminal event if its draft disappeared.
                put("error", status=409, detail="Question is no longer running")
            except HTTPException as error:
                put("error", status=error.status_code, detail=error.detail)
            except Exception:
                put("error", status=503, detail="Question answering is unavailable")
            finally:
                current.reset(token)

        task = asyncio.create_task(asyncio.to_thread(worker))
        try:
            while True:
                try:
                    event, data = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if event in {"result", "error"} and getattr(settings, "rag_trace_enabled", False):
                    LOGGER.info("[RAG] sse request_id=%s terminal=%s elapsed_ms=%.2f",
                                request.request_id, event, (perf_counter() - started) * 1000)
                yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                if event in {"result", "error"}:
                    break
        finally:
            cancelled.set()
            task.cancel()

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store, no-cache, no-transform", "X-Accel-Buffering": "no",
    })
