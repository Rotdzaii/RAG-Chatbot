from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from httpx import RequestError
from pydantic import AwareDatetime, BaseModel, Field, ValidationError
from supabase import Client, create_client
from supabase_auth.errors import (
    AuthApiError,
    AuthInvalidJwtError,
    AuthRetryableError,
    AuthUnknownError,
)


bearer_scheme = HTTPBearer(auto_error=False)
ACCOUNT_ROLE_KEY = "rag_vlu_role"
AccountRole = Literal["system_admin", "admin", "user"]


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    id: UUID
    delegated_admin: bool = False


class ProviderUser(BaseModel):
    id: UUID
    email: str | None = None
    email_confirmed_at: AwareDatetime | None = None
    banned_until: AwareDatetime | None = None
    deleted_at: AwareDatetime | None = None
    app_metadata: dict[str, Any] = Field(default_factory=dict)

    def is_banned(self, now: datetime) -> bool:
        return self.banned_until is not None and self.banned_until > now

    def identity(self) -> AuthenticatedUser:
        return AuthenticatedUser(self.id, self.app_metadata.get(ACCOUNT_ROLE_KEY) == "admin")


def _authentication_error(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


@cache
def _get_supabase_client() -> Client:
    from config import settings

    url = getattr(settings, "supabase_url", None)
    publishable_key = getattr(settings, "supabase_publishable_key", None)
    if url is None or publishable_key is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is unavailable",
        )

    normalized_url = url.strip()
    normalized_key = publishable_key.get_secret_value().strip()
    if not normalized_url or not normalized_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is unavailable",
        )
    return create_client(normalized_url, normalized_key)


def _authentication_unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Authentication is unavailable",
    )


def _is_token_api_error(error: AuthApiError) -> bool:
    return error.status == 401 or error.code in {
        "bad_jwt",
        "invalid_jwt",
        "no_authorization",
        "unexpected_audience",
        "user_banned",
        "user_not_found",
        "session_not_found",
        "session_expired",
    }


def get_authenticated_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ],
) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _authentication_error("Authentication required")

    try:
        # A previously issued JWT can carry a stale role or belong to a newly banned user.
        response = _get_supabase_client().auth.get_user(credentials.credentials)
        if response is None:
            raise _authentication_error("Invalid or expired authentication token")
        user = ProviderUser.model_validate(response.user, from_attributes=True)
    except AuthInvalidJwtError as error:
        raise _authentication_error(
            "Invalid or expired authentication token"
        ) from error
    except AuthApiError as error:
        if _is_token_api_error(error):
            raise _authentication_error(
                "Invalid or expired authentication token"
            ) from error
        raise _authentication_unavailable() from error
    except (
        AuthRetryableError,
        AuthUnknownError,
        RequestError,
        ValidationError,
    ) as error:
        raise _authentication_unavailable() from error

    if user.deleted_at or user.is_banned(datetime.now(UTC)):
        raise _authentication_error("Invalid or expired authentication token")

    return user.identity()


def get_account_role(user: AuthenticatedUser) -> AccountRole:
    from config import settings

    admin_user_id = getattr(settings, "admin_user_id", None)
    if admin_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is unavailable",
        )
    if user.id == admin_user_id:
        return "system_admin"
    return "admin" if user.delegated_admin else "user"


def require_admin(
    user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
) -> AuthenticatedUser:
    if get_account_role(user) == "user":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return user


def require_system_admin(
    user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
) -> AuthenticatedUser:
    if get_account_role(user) != "system_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="System admin access required")
    return user


def require_chat_user(
    user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
) -> AuthenticatedUser:
    if get_account_role(user) != "user":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User access required for chat")
    return user
