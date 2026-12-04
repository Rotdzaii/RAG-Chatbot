"""Read-only account directory backed by Supabase Auth Admin."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel

from auth import require_admin


router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
AccountStatus = Literal["active", "unconfirmed", "banned", "deleted"]


class ProviderUser(BaseModel):
    id: UUID
    email: str | None = None
    email_confirmed_at: AwareDatetime | None = None
    phone_confirmed_at: AwareDatetime | None = None
    banned_until: AwareDatetime | None = None
    deleted_at: AwareDatetime | None = None

    def status(self, now: datetime) -> AccountStatus:
        if self.deleted_at:
            return "deleted"
        if self.banned_until and self.banned_until > now:
            return "banned"
        if self.email_confirmed_at or self.phone_confirmed_at:
            return "active"
        return "unconfirmed"


class ProviderPage(BaseModel):
    users: list[ProviderUser]


class Account(BaseModel):
    id: UUID
    email: str | None
    status: AccountStatus


class AccountPage(BaseModel):
    items: list[Account]
    has_next: bool


def _admin_client() -> httpx.Client:
    from config import settings

    key = settings.supabase_storage_secret_key
    secret = key.get_secret_value().strip() if key else ""
    url = httpx.URL((settings.supabase_url or "").strip())
    local = url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}
    if (
        not secret.startswith("sb_secret_")
        or not url.host or url.userinfo or url.query or url.fragment
        or (url.scheme != "https" and not local)
    ):
        raise HTTPException(503, "Account directory is unavailable")
    return httpx.Client(
        base_url=url.copy_with(path=f"{url.path.rstrip('/')}/auth/v1/"),
        headers={"apikey": secret}, timeout=10, trust_env=False,
    )


def _read_page(client: httpx.Client, page: int, size: int, email: str) -> tuple[list[ProviderUser], int]:
    params = {"page": str(page), "per_page": str(size)}
    if email:
        # GoTrue uses a LIKE pattern for its email/full_name filter.
        params["filter"] = email.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    result = client.get("admin/users", params=params)
    result.raise_for_status()
    return ProviderPage.model_validate_json(result.content).users, int(result.headers["X-Total-Count"])


def _list_users(client: httpx.Client, page: int, size: int, email: str) -> tuple[list[ProviderUser], bool]:
    if not email:
        users, count = _read_page(client, page, size, "")
        return users, page * size < count

    # Supabase also matches full names. Page over candidates so a name-only
    # match cannot occupy a slot in the email results or hide the next page.
    skip = (page - 1) * size
    selected: list[ProviderUser] = []
    upstream_page = 1
    batch_size = 100
    while True:
        users, count = _read_page(client, upstream_page, batch_size, email)
        for user in users:
            if email in (user.email or "").casefold():
                if skip:
                    skip -= 1
                elif len(selected) == size:
                    return selected, True
                else:
                    selected.append(user)
        if not users or upstream_page * batch_size >= count:
            return selected, False
        upstream_page += 1


@router.get("/accounts")
def list_accounts(
    response: Response,
    page: Annotated[int, Query(ge=1, le=2**31 - 1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
    email: Annotated[str, Query(max_length=254)] = "",
) -> AccountPage:
    response.headers["Cache-Control"] = "no-store"
    try:
        with _admin_client() as client:
            users, has_next = _list_users(client, page, per_page, email.strip().casefold())
    except (httpx.HTTPError, httpx.InvalidURL, KeyError, ValueError):
        raise HTTPException(503, "Account directory is unavailable") from None
    now = datetime.now(UTC)
    return AccountPage(
        items=[Account(id=user.id, email=user.email, status=user.status(now)) for user in users],
        has_next=has_next,
    )
