"""Read-only admin diagnostics. Never return provider payloads or source excerpts."""
from collections import Counter, defaultdict
import math

import httpx
from sqlalchemy.orm import Session

from rag.index_provenance import BASELINE_EMBEDDING_PROFILE, current_embedding_profile
from rag.major_catalog import major_key
from rag.openrouter_models import OPENROUTER_API_BASE
from rag.program_evidence import read_program_records
from rag.provider_errors import provider_failure


def index_health(session: Session) -> dict:
    records = read_program_records(session, audit_index=True)
    profile = current_embedding_profile()
    hashes = Counter(r.digest for r in records if r.digest)
    codes = defaultdict(set)
    for record in records:
        if record.name:
            for scope in (*record.cohorts, *record.intakes):
                codes[major_key(record.name), scope].update(record.codes)
    warnings = []
    compatible = 0
    for record in records:
        issues = []
        if not record.chunks:
            issues.append("empty")
        elif not record.cover or record.gaps:
            issues.append("missing_chunks")
        if record.vectors < record.chunks:
            issues.append("missing_vectors")
        if record.profile == profile or (record.profile is None and profile == BASELINE_EMBEDDING_PROFILE):
            compatible += record.vectors
        else:
            issues.append("profile")
        if record.digest and hashes[record.digest] > 1:
            issues.append("duplicate")
        if record.mixed_versions:
            issues.append("versions")
        if record.curriculum:
            if not record.name:
                issues.append("major")
            if not record.codes:
                issues.append("code")
            if not record.cohorts and not record.intakes:
                issues.append("cohort")
            if (record.ambiguous or len(record.codes) > 1 or len(record.cohorts) > 1 or len(record.intakes) > 1
                    or (record.name and any(len(codes[major_key(record.name), scope]) > 1
                                            for scope in (*record.cohorts, *record.intakes)))):
                issues.append("conflict")
        if issues:
            warnings.append({"id": str(record.id), "filename": record.filename, "issues": issues})
    return {"profile": profile, "active": len(records), "chunks": sum(r.chunks for r in records),
            "compatible_vectors": compatible, "warnings": warnings}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def key_budget(data: dict) -> dict:
    # An uncapped key says nothing about the account's prepaid balance.
    effective = data.get("effective_budget")
    budgets = [(data.get("limit_remaining"), data.get("limit"))]
    if isinstance(effective, dict):
        budgets.append((effective.get("remaining_usd"), effective.get("limit_usd")))
    valid = [(left, limit) for left, limit in budgets if _number(left)]
    if not valid:
        if data.get("limit", False) is None and data.get("limit_remaining", False) is None:
            return {"status": "uncapped"}
        return {"status": "unavailable"}
    remaining = min(left for left, _ in valid)
    low = any(_number(limit) and limit > 0 and left <= limit * 0.1 for left, limit in valid)
    return {"status": "exhausted" if remaining <= 0 else "low" if low else "available",
            "remaining_usd": max(remaining, 0)}


def openrouter_budget() -> dict:
    from config import settings

    if "openrouter" not in (settings.rag_chat_provider, settings.rag_embedding_provider):
        return {"status": "disabled"}
    if not settings.openrouter_api_key:
        return {"status": "credentials"}
    try:
        response = httpx.get(f"{OPENROUTER_API_BASE}/key", timeout=4,
                             headers={"Authorization": f"Bearer {settings.openrouter_api_key.get_secret_value()}"})
        response.raise_for_status()
        return key_budget(response.json()["data"])
    except httpx.HTTPError as error:
        return {"status": provider_failure(error) or "unavailable"}
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return {"status": "unavailable"}
