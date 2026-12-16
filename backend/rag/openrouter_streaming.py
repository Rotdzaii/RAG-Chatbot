"""Cancellable OpenRouter transport for a live question stream."""
import asyncio
import json
import logging
from contextlib import suppress
from time import monotonic

import httpx
from langchain_core.messages import convert_to_messages, convert_to_openai_messages
from langchain_core.runnables import RunnableLambda
from langchain_openai import ChatOpenAI
from openai import pydantic_function_tool
from pydantic_core import from_json

from rag.openrouter_models import OPENROUTER_API_BASE
from rag.progress import check_connected
from rag.question_drafts import live_draft


def cancellable(operation):
    """Cancel the HTTP task even while waiting for headers or the next byte."""
    draft = live_draft()

    async def run():
        check_connected()
        draft.ensure_active()
        task = asyncio.create_task(operation())
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=0.25)
                check_connected()
                if done:
                    return task.result()
                await asyncio.to_thread(draft.ensure_active)
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    return asyncio.run(run())


async def provider_events(endpoint, payload):
    from config import settings

    headers = {"Authorization": f"Bearer {settings.openrouter_api_key.get_secret_value()}"}
    async with httpx.AsyncClient(timeout=settings.openrouter_timeout_seconds) as client:
        async with client.stream("POST", f"{OPENROUTER_API_BASE}/{endpoint}", headers=headers,
                                 json={**payload, "stream": True}) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    if data:
                        event = json.loads(data)
                        if event.get("error") or event.get("type") in {"error", "response.failed"}:
                            failure = event.get("error") or (event.get("response") or {}).get("error")
                            code = failure.get("code") if isinstance(failure, dict) else None
                            if isinstance(code, int) and 400 <= code <= 599:
                                raise httpx.HTTPStatusError(
                                    "OpenRouter stream failed", request=response.request,
                                    response=httpx.Response(code, request=response.request),
                                )
                            raise httpx.RemoteProtocolError("OpenRouter stream failed")
                        yield event


def _answer_fragment(raw):
    try:
        obj = from_json(raw, allow_partial="trailing-strings")
    except ValueError:
        return ""
    if not isinstance(obj, dict):
        return ""
    if obj.get("outcome") in ("insufficient_evidence", "unavailable"):
        return ""
    if isinstance(obj.get("answer"), str):
        return obj["answer"]
    return "\n\n".join(cell["answer"] for cell in obj.get("cells", [])
                       if isinstance(cell, dict) and isinstance(cell.get("answer"), str))


def structured_output(model, schema, *, public=False, answer_filter=None):
    if not (live_draft() and isinstance(model, ChatOpenAI) and
            str(model.openai_api_base).rstrip("/") == OPENROUTER_API_BASE):
        return model.with_structured_output(schema, method="json_schema")

    def public_answer(raw):
        fragment = _answer_fragment(raw)
        return answer_filter(fragment) if answer_filter is not None else fragment

    async def generate(prompt):
        messages = prompt.to_messages() if hasattr(prompt, "to_messages") else convert_to_messages(prompt)
        function = pydantic_function_tool(schema)["function"]
        payload = {
            "model": model.model_name, "messages": convert_to_openai_messages(messages),
            "temperature": model.temperature, **(model.extra_body or {}),
            "response_format": {"type": "json_schema", "json_schema": {
                "name": function["name"], "strict": True, "schema": function["parameters"],
            }},
        }
        raw = ""
        finished = False
        last_update = 0.0
        provider = None
        async for event in provider_events("chat/completions", payload):
            if event.get("provider") and provider is None:
                provider = event["provider"]
                logging.getLogger("uvicorn.error").info("OpenRouter routed stream to %s", provider)
            for choice in event.get("choices", []):
                delta = choice.get("delta", {}).get("content") or ""
                raw += delta
                finished |= choice.get("finish_reason") == "stop"
                if public and delta and monotonic() - last_update >= 0.08:
                    fragment = public_answer(raw)
                    if fragment or last_update:
                        live_draft().answer(fragment)
                        last_update = monotonic()
        if not finished:
            raise ValueError("Incomplete OpenRouter answer")
        result = schema.model_validate_json(raw)
        if public:
            live_draft().answer(public_answer(raw))
        return result

    return RunnableLambda(lambda prompt: cancellable(lambda: generate(prompt)), name="openrouter_structured_stream")
