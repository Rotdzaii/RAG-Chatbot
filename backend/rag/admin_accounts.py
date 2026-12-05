"""RAG VLU account administration backed by live Supabase Auth records."""

from contextlib import contextmanager
from datetime import UTC, datetime
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, StrictBool, field_validator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from auth import (
    ACCOUNT_ROLE_KEY, AccountRole, AuthenticatedUser, ProviderUser, get_account_role,
    require_admin, require_system_admin,
)
router = APIRouter(prefix="/admin/accounts", dependencies=[Depends(require_admin)])
AccessStatus = Literal["active", "banned", "deleted"]
ACCESS_ORDER: dict[AccessStatus, int] = {"active": 0, "banned": 1, "deleted": 2}
ROLE_ORDER: dict[AccountRole, int] = {"system_admin": 0, "admin": 1, "user": 2}
# GoTrue requires a finite duration. Use 100 years for an administrative lock.
ADMIN_BAN_DURATION = "876000h"
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class ProviderPage(BaseModel):
    users: list[ProviderUser]


class Account(BaseModel):
    id: UUID
    email: str | None
    role: AccountRole
    email_verified: bool
    status: AccessStatus


class AccountPage(BaseModel):
    items: list[Account]
    has_next: bool
    viewer_role: AccountRole


class AccountAccess(BaseModel):
    banned: StrictBool


class AccountRoleChange(BaseModel):
    role: Literal["user", "admin"]


class AccountEmail(BaseModel):
    email: str = Field(max_length=254)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        email = value.strip().casefold()
        if not re.fullmatch(r"[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+\.[^@\s\x00-\x1f\x7f]+", email):
            raise ValueError("Enter a valid email address")
        return email


def _admin_client() -> httpx.Client:
    from config import settings

    key = getattr(settings, "supabase_auth_admin_secret_key", None) or settings.supabase_storage_secret_key
    secret = key.get_secret_value().strip() if key else ""
    url = httpx.URL((settings.supabase_url or "").strip())
    local = url.scheme == "http" and url.host in LOOPBACK
    if not url.host or url.userinfo or url.query or url.fragment or (url.scheme != "https" and not local):
        raise HTTPException(503, "Account directory is unavailable")
    if secret.startswith("sb_secret_"):
        headers = {"apikey": secret}
    elif local and secret.count(".") == 2:
        # A standalone Auth server has no hosted gateway to translate secret keys.
        headers = {"apikey": secret, "Authorization": f"Bearer {secret}"}
    else:
        raise HTTPException(503, "Account directory is unavailable")
    return httpx.Client(
        base_url=url.copy_with(path=f"{url.path.rstrip('/')}/auth/v1/"),
        headers=headers, timeout=10, trust_env=False,
    )


def _account(user: ProviderUser, now: datetime) -> Account:
    status: AccessStatus = "active"
    if user.deleted_at:
        status = "deleted"
    elif user.is_banned(now):
        status = "banned"
    return Account(id=user.id, email=user.email, role=get_account_role(user.identity()),
                   email_verified=user.email_confirmed_at is not None, status=status)


def _read_page(client: httpx.Client, page: int, size: int, email: str) -> tuple[list[ProviderUser], int]:
    params = {"page": str(page), "per_page": str(size)}
    if email:
        # GoTrue applies LIKE to email and full name. Match literal email substrings below.
        params["filter"] = email.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    result = client.get("admin/users", params=params)
    result.raise_for_status()
    return ProviderPage.model_validate_json(result.content).users, int(result.headers["X-Total-Count"])


def _email_candidates(client: httpx.Client, email: str):
    page, size = 1, 100
    while True:
        users, count = _read_page(client, page, size, email)
        yield from (user for user in users if email in (user.email or "").casefold())
        if not users or page * size >= count:
            return
        page += 1


@router.get("")
def list_accounts(
    response: Response,
    actor: Annotated[AuthenticatedUser, Depends(require_admin)],
    page: Annotated[int, Query(ge=1, le=2**31 - 1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
    email: Annotated[str, Query(max_length=254)] = "",
    role: AccountRole | None = None,
    email_verified: bool | None = None,
    access: AccessStatus | None = None,
) -> AccountPage:
    response.headers["Cache-Control"] = "no-store"
    email = email.strip().casefold()
    now = datetime.now(UTC)
    try:
        with _admin_client() as client:
            matches = []
            for user in _email_candidates(client, email):
                item = _account(user, now)
                if ((role is None or item.role == role)
                    and (email_verified is None or item.email_verified == email_verified)
                    and (access is None or item.status == access)):
                    matches.append(item)
    except (httpx.HTTPError, httpx.InvalidURL, KeyError, ValueError):
        raise HTTPException(503, "Account directory is unavailable") from None
    matches.sort(key=lambda item: (ACCESS_ORDER[item.status], ROLE_ORDER[item.role]))
    start = (page - 1) * per_page
    end = start + per_page
    return AccountPage(items=matches[start:end], has_next=end < len(matches), viewer_role=get_account_role(actor))


def _invite_redirect() -> str:
    from config import settings

    value = (getattr(settings, "supabase_auth_invite_redirect_url", None) or "").strip()
    try:
        url = urlsplit(value)
        scheme_ok = (url.hostname in LOOPBACK and url.scheme in {"http", "https"}
                     if settings.rag_runtime == "local" else url.hostname not in LOOPBACK and url.scheme == "https")
        if (scheme_ok and url.hostname and url.port != 0 and url.path == "/accept-invite"
            and not url.username and url.password is None and not url.query and not url.fragment
            and not any(char.isspace() or char == "\\" for char in value)):
            return value
    except ValueError:
        pass
    raise HTTPException(503, "Chưa cấu hình liên kết mời cho môi trường này.")


@contextmanager
def _account_lock(key: str):
    from database import SessionLocal

    with SessionLocal.begin() as session:
        session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})
        yield


@router.post("/invitations", status_code=201)
def invite_account(request: AccountEmail):
    redirect = _invite_redirect()
    try:
        with _account_lock(f"rag_vlu_invite:{request.email}"), _admin_client() as client:
            if any(user.email.casefold() == request.email for user in _email_candidates(client, request.email) if user.email):
                raise HTTPException(409, "Email này đã có tài khoản.")
            result = client.post("invite", params={"redirect_to": redirect}, json={"email": request.email})
            if result.is_error:
                try:
                    code = result.json().get("error_code")
                except (ValueError, AttributeError):
                    code = None
                if result.status_code == 409 or code in {"email_exists", "user_already_exists"}:
                    raise HTTPException(409, "Email này đã có tài khoản.")
                result.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL, KeyError, ValueError, SQLAlchemyError):
        raise HTTPException(503, "Không gửi được lời mời. Hãy kiểm tra cấu hình Supabase Auth rồi thử lại.") from None
    return {"email": request.email}


@contextmanager
def _account_mutation(user_id: UUID):
    # Serialize the target check and mutation across backend workers sharing this database.
    try:
        with _account_lock(f"rag_vlu_account:{user_id}"), _admin_client() as client:
            result = client.get(f"admin/users/{user_id}")
            if result.status_code == 404:
                raise HTTPException(404, "Không tìm thấy tài khoản.")
            result.raise_for_status()
            user = ProviderUser.model_validate_json(result.content)
            if user.id != user_id:
                raise ValueError("Auth returned a different account")
            account = _account(user, datetime.now(UTC))
            if account.status == "deleted":
                raise HTTPException(404, "Tài khoản đã bị xóa.")
            yield client, account
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, SQLAlchemyError):
        raise HTTPException(503, "Không cập nhật được tài khoản từ Supabase Auth. Hãy kiểm tra lại danh sách.") from None


@router.patch("/{user_id}/access", status_code=204)
def change_account_access(user_id: UUID, request: AccountAccess):
    with _account_mutation(user_id) as (client, account):
        if account.role != "user":
            raise HTTPException(403, "Chỉ có thể khóa hoặc mở khóa tài khoản người dùng.")
        if (account.status == "banned") != request.banned:
            client.put(f"admin/users/{user_id}",
                       json={"ban_duration": ADMIN_BAN_DURATION if request.banned else "none"}).raise_for_status()


@router.patch("/{user_id}/role", status_code=204, dependencies=[Depends(require_system_admin)])
def change_account_role(user_id: UUID, request: AccountRoleChange):
    with _account_mutation(user_id) as (client, account):
        if account.role == "system_admin":
            raise HTTPException(403, "Không thể đổi vai trò của quản trị hệ thống.")
        if request.role == "admin" and account.status == "banned":
            raise HTTPException(409, "Hãy mở khóa tài khoản trước khi cấp quyền admin.")
        if account.role != request.role:
            client.put(f"admin/users/{user_id}",
                       json={"app_metadata": {ACCOUNT_ROLE_KEY: request.role}}).raise_for_status()


@router.delete("/{user_id}", status_code=204, dependencies=[Depends(require_system_admin)])
def delete_account(user_id: UUID, confirmation: AccountEmail):
    with _account_mutation(user_id) as (client, account):
        if account.role != "user":
            raise HTTPException(403, "Chỉ có thể xóa tài khoản người dùng.")
        if not account.email or confirmation.email != account.email.casefold():
            raise HTTPException(409, "Email xác nhận không khớp với email hiện tại của tài khoản.")
        # Keep application data and Storage objects while discarding Auth sign-in data.
        client.request("DELETE", f"admin/users/{user_id}", json={"should_soft_delete": True}).raise_for_status()
