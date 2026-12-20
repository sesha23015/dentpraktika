"""Browser session checks shared by the pilot HTTP routes."""

from dataclasses import dataclass
import hmac
import os
from typing import Literal, TypeVar
from urllib.parse import urlsplit

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.engine import Connection

from dentcourse.access import (
    SESSION_LIFETIME,
    AccessDenied,
    Principal,
    RoleDenied,
    authenticate,
    is_session_token,
)
from dentcourse.http_models import ErrorDetails, JsonId
from dentcourse.login_limits import AttemptLimit


SESSION_COOKIE = "__Host-dentcourse_session"
SESSION_COOKIE_TTL = int(SESSION_LIFETIME.total_seconds())
SESSION_COOKIE_ATTRIBUTES = {
    "secure": True,
    "httponly": True,
    "samesite": "lax",
    "path": "/",
}
CSRF_HEADER = "X-CSRF-Token"
LOGIN_MAX_BYTES = 64 * 1024
_Body = TypeVar("_Body", bound=BaseModel)

AUTH_ERRORS = {
    "invalid_credentials": (401, "Не удалось войти с указанными данными."),
    "authentication_required": (401, "Войдите в кабинет."),
    "forbidden": (403, "Недостаточно прав для операции."),
    "origin_forbidden": (403, "Источник запроса не разрешён."),
    "csrf_invalid": (403, "Не удалось подтвердить запрос."),
    "request_too_large": (413, "Запрос превышает допустимый размер."),
    "unsupported_media_type": (415, "Отправьте запрос в формате JSON."),
    "validation_error": (422, "Проверьте данные запроса."),
    "rate_limited": (429, "Попробуйте войти позже."),
    "auth_unavailable": (503, "Вход временно недоступен."),
}


class AuthError(Exception):
    def __init__(self, code: str, headers: dict[str, str] | None = None):
        self.status, message = AUTH_ERRORS[code]
        self.error = ErrorDetails(code=code, message=message)
        self.headers = headers


@dataclass(frozen=True)
class AuthSettings:
    origin: str | None
    login_limit: AttemptLimit
    ip_limit: AttemptLimit

    @classmethod
    def from_environment(cls) -> "AuthSettings":
        origin = os.environ.get("DENTCOURSE_AUTH_ORIGIN")
        if origin is not None:
            try:
                parsed = urlsplit(origin)
                if (
                    not origin.isascii()
                    or any(ord(char) <= 32 or ord(char) == 127 for char in origin)
                    or parsed.scheme != "https"
                    or not parsed.hostname
                    or parsed.username is not None
                    or parsed.path
                    or parsed.query
                    or parsed.fragment
                    or parsed.geturl() != origin
                    or parsed.port in (0, 443)
                    or parsed.netloc.lower() != parsed.netloc
                    or parsed.netloc.endswith(":")
                    or "\\" in parsed.netloc
                    or "%" in parsed.netloc
                ):
                    raise ValueError
            except ValueError:
                raise RuntimeError("Invalid DENTCOURSE_AUTH_ORIGIN") from None
        return cls(
            origin,
            AttemptLimit.from_environment("LOGIN", 10),
            AttemptLimit.from_environment("IP", 60),
        )


class LoginCredentials(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    login: str = Field(pattern=r"^[^\x00]*$")
    password: str = Field(json_schema_extra={"format": "password", "writeOnly": True})


class BrowserSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["admin", "organizer", "buyer"]
    organizer_id: JsonId | None
    csrf_token: str = Field(pattern="^[0-9a-f]{64}$")


def require_origin(request: Request) -> None:
    origin = request.app.state.auth_settings.origin
    if origin is None:
        raise AuthError("auth_unavailable")
    if request.headers.getlist("origin") != [origin]:
        raise AuthError("origin_forbidden")


async def login_credentials(request: Request) -> LoginCredentials:
    require_origin(request)
    return await read_json_body(request, LoginCredentials, max_bytes=LOGIN_MAX_BYTES)


async def read_json_body(
    request: Request, model: type[_Body], *, max_bytes: int
) -> _Body:
    media_types = request.headers.getlist("content-type")
    if (
        len(media_types) != 1
        or media_types[0].split(";", 1)[0].strip().lower() != "application/json"
    ):
        raise AuthError("unsupported_media_type")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            raise AuthError("request_too_large")
        body.extend(chunk)
    try:
        return model.model_validate_json(body)
    except ValidationError:
        raise AuthError("validation_error") from None


def require_cookie(token: str | None) -> str:
    if not is_session_token(token):
        raise AuthError("authentication_required")
    return token


def _csrf_for(token: str) -> str:
    # The opaque cookie is a random per-session key. The labeled MAC never
    # exposes that key and works across workers and restarts without extra state.
    return hmac.new(token.encode("ascii"), b"dentcourse:csrf:v1", "sha256").hexdigest()


def require_csrf(request: Request, token: str | None) -> str:
    """Validate browser headers before opening a protected write transaction."""
    require_origin(request)
    token = require_cookie(token)
    values = request.headers.getlist(CSRF_HEADER)
    if (
        len(values) != 1
        or len(values[0]) != 64
        or not values[0].isascii()
        or not hmac.compare_digest(values[0], _csrf_for(token))
    ):
        raise AuthError("csrf_invalid")
    return token


def require_session(
    connection: Connection, token: str, *, role: str | None = None
) -> Principal:
    """Check a session when the operation does not need multiple account locks."""
    try:
        return authenticate(connection, token, role=role)
    except RoleDenied:
        raise AuthError("forbidden") from None
    except AccessDenied:
        raise AuthError("authentication_required") from None


def browser_session(principal: Principal, token: str) -> BrowserSession:
    return BrowserSession(
        role=principal.role,
        organizer_id=principal.organizer_id,
        csrf_token=_csrf_for(token),
    )
