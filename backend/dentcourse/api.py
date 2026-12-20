"""FastAPI entry point for the implemented routes of the pilot API."""

from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager
from copy import deepcopy
import logging
from secrets import token_hex
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Path, Query, Request, Response, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyCookie
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import (
    ArgumentError,
    DisconnectionError,
    OperationalError,
    SQLAlchemyError,
    TimeoutError,
)
from starlette.exceptions import HTTPException

from dentcourse import access, admin_http, analytics, catalog, course_data, courses, organizer_http
from dentcourse.access import AccessDenied, sign_out
from dentcourse.auth_http import (
    AUTH_ERRORS,
    CSRF_HEADER,
    SESSION_COOKIE,
    SESSION_COOKIE_ATTRIBUTES,
    SESSION_COOKIE_TTL,
    AuthError,
    AuthSettings,
    BrowserSession,
    LoginCredentials,
    browser_session,
    login_credentials,
    read_json_body,
    require_cookie,
    require_csrf,
    require_origin,
    require_session,
)
from dentcourse.catalog_http import (
    COURSE_FORMATS,
    DEFAULT_VISITOR_ZONE,
    CatalogPage,
    CatalogQuery,
    FilterOptions,
    PublicCourse,
    VisitorZone,
    decode_cursor,
)
from dentcourse.db import create_db_engine
from dentcourse.http_models import ErrorDetails, ErrorResponse, UrlId
from dentcourse.login_limits import RateLimited, limited_sign_in


logger = logging.getLogger(__name__)
_NO_CACHE = {"Cache-Control": "no-store"}

_VALIDATION = ErrorDetails(code="validation_error", message="Проверьте данные запроса.")
_UNAVAILABLE = ErrorDetails(
    code="database_unavailable", message="База данных временно недоступна."
)
_DATABASE_ERROR = ErrorDetails(
    code="database_error", message="Ошибка обработки данных."
)
_INTERNAL = ErrorDetails(code="internal_error", message="Ошибка обработки запроса.")
_HTTP_ERRORS = {
    404: ErrorDetails(code="not_found", message="Ресурс не найден."),
    405: ErrorDetails(code="method_not_allowed", message="Метод не поддерживается."),
}
_SESSION_EXAMPLE = {
    "role": "organizer",
    "organizer_id": 11,
    "csrf_token": "0123456789abcdef" * 4,
}
_COOKIE_OPENAPI = {
    "description": "Cookie с HttpOnly, Secure, SameSite=Lax и Path=/.",
    "schema": {"type": "string"},
}
_ORIGIN_PARAMETER = {
    "name": "Origin",
    "in": "header",
    "required": True,
    "schema": {"type": "string"},
    "description": "Настроенный HTTPS origin интерфейса.",
}
_CSRF_PARAMETER = {
    "name": CSRF_HEADER,
    "in": "header",
    "required": True,
    "schema": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
    "description": "Отдельный токен из данных текущего сеанса.",
}
_COOKIE_SCHEME = APIKeyCookie(
    name=SESSION_COOKIE, scheme_name="SessionCookie", auto_error=False
)
BrowserCookie = Annotated[str | None, Security(_COOKIE_SCHEME)]
_FILTER_OPTIONS_EXAMPLE = {
    "directions": [{"id": 2, "name": "Эндодонтия"}],
    "levels": [{"id": 1, "name": "Базовый"}],
    "formats": list(COURSE_FORMATS),
    "cities": [{"id": 8, "name": "Вымышленный город", "tzid": "Europe/Moscow"}],
}
_SUMMARY_EXAMPLE = {
    "course_id": 42,
    "title": "Современная эндодонтия",
    "levels": ["Базовый"],
    "price_rub": "6500.00",
    "starts_at": "2027-02-20T10:00:00+03:00",
    "ends_at": "2027-02-20T17:00:00+03:00",
    "source_tzid": "Europe/Moscow",
    "display_tzid": "Europe/Moscow",
    "format": "online",
    "city": None,
}
_DETAIL_EXAMPLE = {
    **_SUMMARY_EXAMPLE,
    "directions": ["Эндодонтия"],
    "theory_program": "Диагностика и планирование лечения",
    "practice_program": None,
    "lecturer": "Вымышленный лектор",
    "requirements": "Базовая подготовка",
    "external_url": "https://пример.invalid/курс?src=%D0%B0",
}
_PAGE_EXAMPLE = {"items": [_SUMMARY_EXAMPLE], "next_cursor": None}
_ORGANIZER_EXAMPLE = {
    "organizer_id": 11,
    "name": "Вымышленный учебный центр",
    "kind": "training_center",
    "login": "demo-center",
    "enabled": True,
}
_MODERATION_EXAMPLE = {
    "course_id": 42,
    "organizer_id": 11,
    "revision": 3,
    "publication_state": "unpublished",
}
_DUPLICATE_LOGIN = ErrorDetails(
    code="duplicate_login", message="Логин уже используется."
)
_REVISION_CONFLICT = ErrorDetails(
    code="revision_conflict", message="Карточка изменилась. Откройте актуальную версию."
)
_PUBLICATION_BLOCKED = ErrorDetails(
    code="publication_blocked",
    message="Для публикации нужно разрешение администратора.",
)
_ADMIN_TAGS = ["Администратор"]
_ORGANIZER_TAGS = ["Организатор"]
_OWN_COURSE_LIST_EXAMPLE = {
    "items": [
        {
            "course_id": 42,
            "revision": 3,
            "publication_state": "unpublished",
            "published_at": None,
            "title": "Современная эндодонтия",
        }
    ]
}
_EMPTY_DRAFT_EXAMPLE = {
    "status": {
        "course_id": 42,
        "revision": 1,
        "publication_state": "unpublished",
        "published_at": None,
    },
    "data": {
        "title": None,
        "theory_program": None,
        "practice_program": None,
        "lecturer": None,
        "requirements": None,
        "format": None,
        "city_id": None,
        "tzid": None,
        "starts_at": None,
        "ends_at": None,
        "price_rub": None,
        "external_url": None,
        "direction_ids": [],
        "level_ids": [],
    },
}
_DRAFT_DATA_EXAMPLE = {
    "title": "Современная эндодонтия",
    "theory_program": "Диагностика и планирование лечения",
    "practice_program": None,
    "lecturer": "Вымышленный лектор",
    "requirements": "Базовая подготовка",
    "format": "online",
    "city_id": None,
    "tzid": "Europe/Moscow",
    "starts_at": "2027-02-20T10:00:00+03:00",
    "ends_at": "2027-02-20T17:00:00+03:00",
    "price_rub": "6500.00",
    "external_url": "https://пример.invalid/курс?src=%D0%B0",
    "direction_ids": [2],
    "level_ids": [1],
}
_DRAFT_EXAMPLE = {
    "status": {
        "course_id": 42,
        "revision": 3,
        "publication_state": "unpublished",
        "published_at": None,
    },
    "data": _DRAFT_DATA_EXAMPLE,
}
_SAVED_DRAFT_EXAMPLE = {
    "status": {
        "course_id": 42,
        "revision": 4,
        "publication_state": "unpublished",
        "published_at": None,
    },
    "data": _DRAFT_DATA_EXAMPLE,
}
_PUBLISHED_STATUS_EXAMPLE = {
    "course_id": 42,
    "revision": 4,
    "publication_state": "published",
    "published_at": "2026-12-18T09:00:00Z",
}
_UNPUBLISHED_STATUS_EXAMPLE = {
    "course_id": 42,
    "revision": 4,
    "publication_state": "unpublished",
    "published_at": "2026-12-18T09:00:00Z",
}
_ORGANIZER_PATCH_EXAMPLES = {
    "online": {
        "summary": "Черновик онлайн-курса с исходной Unicode-ссылкой и поясом по умолчанию",
        "value": {
            "expected_revision": 3,
            **_DRAFT_DATA_EXAMPLE,
            "tzid": None,
        },
    },
    "incomplete": {
        "summary": "Повторное сохранение очного черновика с датами до выбора города",
        "value": {
            "expected_revision": 2,
            "title": "Вымышленный очный курс",
            "theory_program": None,
            "practice_program": None,
            "lecturer": None,
            "requirements": None,
            "format": "offline",
            "city_id": None,
            "tzid": None,
            "starts_at": "2027-02-20T07:00:00Z",
            "ends_at": "2027-02-20T14:00:00Z",
            "price_rub": None,
            "external_url": None,
            "direction_ids": [],
            "level_ids": [],
        },
    },
}


class LiveStatus(BaseModel):
    status: Literal["live"]


class ReadyStatus(BaseModel):
    status: Literal["ready"]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.auth_settings = AuthSettings.from_environment()
    try:
        engine = create_db_engine(
            check_pool_connections=True, pool_timeout=3, connect_timeout=3
        )
    except (ArgumentError, TypeError, ValueError):
        raise RuntimeError("Invalid database configuration") from None
    app.state.db_engine = engine
    try:
        yield
    finally:
        engine.dispose()


def transaction(request: Request) -> AbstractContextManager[Connection]:
    """Finish a unit of work in the route before returning its response."""
    return request.app.state.db_engine.begin()


def error_response(
    status: int, error: ErrorDetails, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content=ErrorResponse(error=error).model_dump(),
        headers={**(headers or {}), **_NO_CACHE},
    )


def _auth_responses(*codes: str) -> dict:
    responses = {
        503: {
            "model": ErrorResponse,
            "description": "Сервис временно недоступен.",
            "content": {
                "application/json": {
                    "examples": {
                        _UNAVAILABLE.code: {
                            "value": {"error": _UNAVAILABLE.model_dump()}
                        }
                    }
                }
            },
        },
    }
    for code in codes:
        status, message = AUTH_ERRORS[code]
        response = responses.setdefault(
            status,
            {
                "model": ErrorResponse,
                "description": message,
                "content": {"application/json": {"examples": {}}},
            },
        )
        response["content"]["application/json"]["examples"][code] = {
            "value": {"error": {"code": code, "message": message}},
        }
    if 429 in responses:
        responses[429]["headers"] = {
            "Retry-After": {
                "description": "Число секунд до следующей доступной попытки.",
                "schema": {"type": "integer", "minimum": 1},
            },
        }
    return responses


def _catalog_responses(example: dict, description: str, *errors: int) -> dict:
    responses = {
        200: {
            "description": description,
            "content": {"application/json": {"example": example}},
        },
        500: {
            "model": ErrorResponse,
            "description": "Внутренняя ошибка сервиса.",
            "content": {
                "application/json": {
                    "examples": {
                        error.code: {"value": {"error": error.model_dump()}}
                        for error in (_INTERNAL, _DATABASE_ERROR)
                    }
                }
            },
        },
    }
    details = {404: _HTTP_ERRORS[404], 422: _VALIDATION, 503: _UNAVAILABLE}
    for code in (*errors, 503):
        error = details[code]
        responses[code] = {
            "model": ErrorResponse,
            "description": error.message,
            "content": {"application/json": {"example": {"error": error.model_dump()}}},
        }
    return responses


class PilotAPI(FastAPI):
    def openapi(self) -> dict:
        schema = super().openapi()
        # FastAPI strips nested nulls during schema serialization. Keep the
        # nullable response fields in the published examples, as on the wire.
        for method, path, status, example in (
            ("get", "/api/v1/courses", "200", _PAGE_EXAMPLE),
            ("get", "/api/v1/courses/{id}", "200", _DETAIL_EXAMPLE),
            (
                "get",
                "/api/v1/admin/organizers",
                "200",
                {"items": [_ORGANIZER_EXAMPLE], "next_cursor": None},
            ),
            (
                "get",
                "/api/v1/admin/courses",
                "200",
                {"items": [{**_MODERATION_EXAMPLE, "title": "Учебный курс", "organizer_name": "Учебный центр"}], "next_cursor": None},
            ),
            ("get", "/api/v1/organizer/courses", "200", _OWN_COURSE_LIST_EXAMPLE),
            ("post", "/api/v1/organizer/courses", "201", _EMPTY_DRAFT_EXAMPLE),
            ("get", "/api/v1/organizer/courses/{id}", "200", _DRAFT_EXAMPLE),
            ("patch", "/api/v1/organizer/courses/{id}", "200", _SAVED_DRAFT_EXAMPLE),
            (
                "post",
                "/api/v1/organizer/courses/{id}/publish",
                "200",
                _PUBLISHED_STATUS_EXAMPLE,
            ),
            (
                "post",
                "/api/v1/organizer/courses/{id}/unpublish",
                "200",
                _UNPUBLISHED_STATUS_EXAMPLE,
            ),
        ):
            media = schema["paths"][path][method]["responses"][status]["content"]
            media["application/json"]["example"] = deepcopy(example)
        patch_media = schema["paths"]["/api/v1/organizer/courses/{id}"]["patch"][
            "requestBody"
        ]["content"]["application/json"]
        patch_media["examples"] = deepcopy(_ORGANIZER_PATCH_EXAMPLES)
        return schema


app = PilotAPI(
    title="API поиска стоматологических курсов",
    version="1.0.0",
    lifespan=lifespan,
    openapi_url="/api/v1/openapi.json",
    docs_url=None,
    redoc_url=None,
    responses={
        500: {
            "model": ErrorResponse,
            "description": "Внутренняя ошибка сервиса",
            "content": {
                "application/json": {"example": {"error": _INTERNAL.model_dump()}}
            },
        },
    },
)


@app.middleware("http")
async def safe_internal_error(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception:
        logger.error("Unhandled HTTP request error")
        return error_response(500, _INTERNAL)


@app.exception_handler(RequestValidationError)
async def handle_request_validation(_request: Request, _exc: RequestValidationError):
    return error_response(422, _VALIDATION)


@app.exception_handler(catalog.InvalidCatalogQuery)
async def handle_catalog_validation(
    _request: Request, _exc: catalog.InvalidCatalogQuery
):
    return error_response(422, _VALIDATION)


@app.exception_handler(catalog.CatalogUnavailable)
async def handle_catalog_storage(request: Request, exc: catalog.CatalogUnavailable):
    return await handle_database_error(request, exc.db_error)


@app.exception_handler(AuthError)
async def handle_auth_error(_request: Request, exc: AuthError):
    return error_response(exc.status, exc.error, exc.headers)


@app.exception_handler(HTTPException)
async def handle_http_error(_request: Request, exc: HTTPException):
    error = _HTTP_ERRORS.get(
        exc.status_code,
        ErrorDetails(code="http_error", message="Запрос не выполнен."),
    )
    return error_response(exc.status_code, error, exc.headers)


@app.exception_handler(SQLAlchemyError)
async def handle_database_error(_request: Request, exc: SQLAlchemyError):
    if isinstance(exc, (OperationalError, DisconnectionError, TimeoutError)) or getattr(
        exc, "connection_invalidated", False
    ):
        return error_response(503, _UNAVAILABLE)
    logger.error("Database operation failed")
    return error_response(500, _DATABASE_ERROR)


@app.get(
    "/api/v1/health/live",
    tags=["health"],
    responses={200: {"content": {"application/json": {"example": {"status": "live"}}}}},
)
def live(response: Response) -> LiveStatus:
    response.headers.update(_NO_CACHE)
    return LiveStatus(status="live")


@app.get(
    "/api/v1/health/ready",
    tags=["health"],
    response_model=ReadyStatus,
    responses={
        200: {"content": {"application/json": {"example": {"status": "ready"}}}},
        503: {
            "model": ErrorResponse,
            "description": "База данных временно недоступна",
            "content": {
                "application/json": {"example": {"error": _UNAVAILABLE.model_dump()}}
            },
        },
    },
)
def ready(request: Request, response: Response) -> ReadyStatus | JSONResponse:
    try:
        with transaction(request) as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return error_response(503, _UNAVAILABLE)
    response.headers.update(_NO_CACHE)
    return ReadyStatus(status="ready")


@app.post(
    "/api/v1/auth/login",
    tags=["auth"],
    operation_id="login",
    responses={
        200: {
            "headers": {"Set-Cookie": _COOKIE_OPENAPI},
            "content": {"application/json": {"example": _SESSION_EXAMPLE}},
        },
        **_auth_responses(
            "invalid_credentials",
            "origin_forbidden",
            "request_too_large",
            "unsupported_media_type",
            "validation_error",
            "rate_limited",
            "auth_unavailable",
        ),
    },
    openapi_extra={
        "parameters": [_ORIGIN_PARAMETER],
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": LoginCredentials.model_json_schema(),
                }
            },
        },
    },
)
def login(
    request: Request,
    response: Response,
    credentials: Annotated[LoginCredentials, Depends(login_credentials)],
) -> BrowserSession:
    settings = request.app.state.auth_settings
    peer = request.client
    limited = None
    session = None
    token = None
    with transaction(request) as connection:
        try:
            token = limited_sign_in(
                connection,
                credentials.login,
                credentials.password,
                None if peer is None else peer.host,
                login_limit=settings.login_limit,
                ip_limit=settings.ip_limit,
            )
        except RateLimited as exc:
            limited = exc
        else:
            if token is not None:
                session = browser_session(require_session(connection, token), token)

    if limited is not None:
        raise AuthError("rate_limited", {"Retry-After": str(limited.retry_after)})
    if token is None or session is None:
        raise AuthError("invalid_credentials")
    response.headers.update(_NO_CACHE)
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_COOKIE_TTL, **SESSION_COOKIE_ATTRIBUTES
    )
    return session


class BuyerRegistration(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    password: str = Field(min_length=12, max_length=128, pattern=r"^[^\x00]+$")


class RegisteredBuyer(BaseModel):
    login: str
    session: BrowserSession


async def buyer_registration(request: Request) -> BuyerRegistration:
    require_origin(request)
    body = await read_json_body(request, BuyerRegistration, max_bytes=2048)
    if not body.password.strip():
        raise AuthError("validation_error")
    return body


@app.post("/api/v1/auth/register", tags=["auth"], operation_id="registerDemoBuyer", status_code=201,
          responses={201: {"headers": {"Set-Cookie": _COOKIE_OPENAPI}},
                     **_auth_responses("origin_forbidden", "request_too_large", "unsupported_media_type",
                                       "validation_error", "rate_limited", "auth_unavailable")},
          openapi_extra={"parameters": [_ORIGIN_PARAMETER], "requestBody": {"required": True, "content": {"application/json": {
              "schema": BuyerRegistration.model_json_schema()}}}})
def register_buyer(request: Request, response: Response,
                   data: Annotated[BuyerRegistration, Depends(buyer_registration)]) -> RegisteredBuyer:
    with transaction(request) as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(913517, 1)"))
        registrations = connection.scalar(text("""
            SELECT count(*) FROM accounts WHERE role = 'buyer'
                AND created_at >= now() - interval '1 day'
        """))
        if registrations >= 50:
            raise AuthError("rate_limited", {"Retry-After": "3600"})
        login_name = "student-" + token_hex(8)
        principal = access.create_demo_buyer(connection, login_name, data.password)
        token = access.sign_in(connection, login_name, data.password)
    response.headers.update(_NO_CACHE)
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_COOKIE_TTL, **SESSION_COOKIE_ATTRIBUTES)
    return RegisteredBuyer(login=login_name, session=browser_session(principal, token))


@app.get(
    "/api/v1/auth/session",
    tags=["auth"],
    operation_id="getSession",
    responses={
        200: {"content": {"application/json": {"example": _SESSION_EXAMPLE}}},
        **_auth_responses("authentication_required"),
    },
)
def current_session(
    request: Request, response: Response, cookie: BrowserCookie
) -> BrowserSession:
    token = require_cookie(cookie)
    with transaction(request) as connection:
        session = browser_session(require_session(connection, token), token)
    response.headers.update(_NO_CACHE)
    return session


@app.post(
    "/api/v1/auth/logout",
    tags=["auth"],
    operation_id="logout",
    status_code=204,
    responses={
        204: {"headers": {"Set-Cookie": _COOKIE_OPENAPI}},
        **_auth_responses(
            "authentication_required",
            "origin_forbidden",
            "csrf_invalid",
            "auth_unavailable",
        ),
    },
    openapi_extra={"parameters": [_ORIGIN_PARAMETER, _CSRF_PARAMETER]},
)
def logout(request: Request, response: Response, cookie: BrowserCookie) -> None:
    token = require_csrf(request, cookie)
    try:
        with transaction(request) as connection:
            sign_out(connection, token)
    except AccessDenied:
        raise AuthError("authentication_required") from None
    response.headers.update(_NO_CACHE)
    response.delete_cookie(SESSION_COOKIE, **SESSION_COOKIE_ATTRIBUTES)


@app.get(
    "/api/v1/filter-options",
    tags=["catalog"],
    operation_id="getFilterOptions",
    summary="Прочитать справочники фильтра",
    responses=_catalog_responses(
        _FILTER_OPTIONS_EXAMPLE,
        "Значения из справочников. Пример показывает по одному значению направлений, уровней и городов.",
    ),
)
def public_filter_options(request: Request, response: Response) -> FilterOptions:
    with transaction(request) as connection:
        options = catalog.list_filter_options(connection)
    response.headers.update(_NO_CACHE)
    return FilterOptions(
        directions=options.directions,
        levels=options.levels,
        cities=options.cities,
        formats=COURSE_FORMATS,
    )


@app.get(
    "/api/v1/courses",
    tags=["catalog"],
    operation_id="listCourses",
    summary="Найти опубликованные курсы",
    description=(
        "Поиск учитывает все слова с русскими словоформами по названию и программе одного опубликованного снимка. "
        "Между фильтрами действует AND, внутри каждого списка направлений и уровней действует OR. "
        "Период должен целиком входить в границы по исходному календарю. Фильтр города включает подходящие онлайн-курсы. "
        "Выдача упорядочена по времени начала и ID. Используйте непрозрачный курсор с теми же фильтрами. "
        "Список и карточка скрывают завершившиеся курсы в полночь после последнего дня в исходном поясе."
    ),
    responses=_catalog_responses(
        _PAGE_EXAMPLE,
        "Подходящие курсы. Пустая выдача содержит массив items: [] и next_cursor: null.",
        422,
    ),
)
def public_courses(
    request: Request, response: Response, query: Annotated[CatalogQuery, Query()]
) -> CatalogPage:
    filters = query.filters()
    cursor = decode_cursor(query.cursor)
    with transaction(request) as connection:
        page = catalog.list_courses(
            connection,
            filters=filters,
            page_size=query.limit,
            after=cursor,
            visitor_tzid=query.tzid,
        )
    response.headers.update(_NO_CACHE)
    return CatalogPage.from_page(page)


@app.get(
    "/api/v1/courses/{id}",
    tags=["catalog"],
    operation_id="readCourse",
    summary="Прочитать опубликованную карточку",
    responses=_catalog_responses(
        _DETAIL_EXAMPLE, "Опубликованная карточка с исходной ссылкой.", 404, 422
    ),
)
def public_course(
    request: Request,
    response: Response,
    course_id: Annotated[UrlId, Path(alias="id")],
    tzid: Annotated[VisitorZone, Query()] = DEFAULT_VISITOR_ZONE,
) -> PublicCourse:
    with transaction(request) as connection:
        card = catalog.get_course(connection, course_id, visitor_tzid=tzid)
    if card is None:
        raise HTTPException(404)
    response.headers.update(_NO_CACHE)
    return PublicCourse.from_course(card)


def _admin_responses(
    success: int,
    description: str,
    *,
    example: dict | None = None,
    write: bool = False,
    missing: bool = False,
    conflict: ErrorDetails | None = None,
) -> dict:
    codes = ["authentication_required", "forbidden", "validation_error"]
    if write:
        codes.extend(
            [
                "origin_forbidden",
                "csrf_invalid",
                "request_too_large",
                "unsupported_media_type",
                "auth_unavailable",
            ]
        )
    responses = _auth_responses(*codes)
    responses[success] = {"description": description}
    if example is not None:
        responses[success]["content"] = {"application/json": {"example": example}}
    errors = {500: (_INTERNAL, _DATABASE_ERROR)}
    if missing:
        errors[404] = (_HTTP_ERRORS[404],)
    if conflict is not None:
        errors[409] = (conflict,)
    for status, details in errors.items():
        responses[status] = {
            "model": ErrorResponse,
            "description": details[0].message,
            "content": {
                "application/json": {
                    "examples": {
                        detail.code: {"value": {"error": detail.model_dump()}}
                        for detail in details
                    }
                }
            },
        }
    return responses


def _admin_write_extra(model: type[BaseModel], example: dict | None = None) -> dict:
    media = {"schema": model.model_json_schema()}
    if example is not None:
        media["example"] = example
    return {
        "x-access": "admin",
        "parameters": [_ORIGIN_PARAMETER, _CSRF_PARAMETER],
        "requestBody": {
            "required": True,
            "description": "Тело запроса в JSON размером до 64 КиБ.",
            "content": {"application/json": media},
        },
    }


def _admin_write_body(model: type[BaseModel]):
    async def parse(request: Request, cookie: BrowserCookie):
        token = require_csrf(request, cookie)
        data = await read_json_body(
            request, model, max_bytes=admin_http.ADMIN_MAX_BYTES
        )
        return token, data

    return Depends(parse)


@contextmanager
def _admin_transaction(request: Request, response: Response) -> Iterator[Connection]:
    try:
        with transaction(request) as connection:
            yield connection
    except (access.OrganizerNotFound, courses.ModerationCourseNotFound):
        raise HTTPException(404) from None
    except access.RoleDenied:
        raise AuthError("forbidden") from None
    except AccessDenied:
        raise AuthError("authentication_required") from None
    except (access.InvalidAccountInput, admin_http.InvalidAdminQuery):
        raise AuthError("validation_error") from None
    response.headers.update(_NO_CACHE)


async def _analytics_event(request: Request) -> analytics.EventBody:
    require_origin(request)
    return await read_json_body(request, analytics.EventBody, max_bytes=128)


@app.post(
    "/api/v1/analytics/events",
    tags=["analytics"],
    operation_id="recordAnalyticsEvent",
    summary="Добавить событие к дневному счётчику",
    status_code=204,
    response_class=Response,
    responses={
        **_auth_responses(
            "origin_forbidden", "validation_error", "request_too_large",
            "unsupported_media_type", "auth_unavailable",
        ),
        500: {"model": ErrorResponse, "description": "Внутренняя ошибка сервиса."},
    },
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": analytics.EventBody.model_json_schema()},
    }}},
)
def post_analytics_event(
    response: Response,
    _event: Annotated[analytics.EventBody, Depends(_analytics_event)],
) -> None:
    # Cached clients may continue sending events until their assets reload.
    response.headers.update(_NO_CACHE)


@app.get(
    "/api/v1/admin/analytics",
    tags=["analytics"],
    operation_id="readAnalyticsTotals",
    summary="Получить счётчики за 30 календарных дней по UTC",
    responses=_admin_responses(200, "Суммы за последние 30 дней, включая текущий."),
)
def admin_analytics(
    request: Request, response: Response, cookie: BrowserCookie,
) -> analytics.AnalyticsTotals:
    token = require_cookie(cookie)
    with _admin_transaction(request, response) as connection:
        require_session(connection, token, role="admin")
        return analytics.read_totals(connection)


@app.exception_handler(access.DuplicateLogin)
async def handle_duplicate_login(_request: Request, _exc: access.DuplicateLogin):
    return error_response(409, _DUPLICATE_LOGIN)


@app.exception_handler(courses.RevisionConflict)
async def handle_revision_conflict(_request: Request, _exc: courses.RevisionConflict):
    return error_response(409, _REVISION_CONFLICT)


@app.exception_handler(courses.PublicationBlocked)
async def handle_publication_blocked(
    _request: Request, _exc: courses.PublicationBlocked
):
    return error_response(409, _PUBLICATION_BLOCKED)


@app.exception_handler(course_data.InvalidCourseInput)
async def handle_course_validation(
    _request: Request, _exc: course_data.InvalidCourseInput
):
    return error_response(422, _VALIDATION)


@app.get(
    "/api/v1/admin/organizers",
    tags=_ADMIN_TAGS,
    operation_id="listOrganizerAccounts",
    summary="Найти кабинет организатора",
    description=(
        "Укажите ID кабинета или точный логин. Логин сопоставляется без учёта регистра "
        "и крайних пробелов. Если заданы оба параметра, применяются оба."
    ),
    responses=_admin_responses(200, "Минимальные сведения о кабинетах."),
    openapi_extra={"x-access": "admin"},
)
def admin_organizers(
    request: Request,
    response: Response,
    cookie: BrowserCookie,
    query: Annotated[admin_http.OrganizerQuery, Query()],
) -> admin_http.OrganizerPage:
    token = require_cookie(cookie)
    with _admin_transaction(request, response) as connection:
        require_session(connection, token, role="admin")
        return admin_http.list_organizers(connection, query)


@app.post(
    "/api/v1/admin/organizers",
    tags=_ADMIN_TAGS,
    operation_id="createOrganizerAccount",
    summary="Создать кабинет организатора и его аккаунт",
    status_code=201,
    responses=_admin_responses(
        201,
        "Кабинет создан.",
        example=_ORGANIZER_EXAMPLE,
        write=True,
        conflict=_DUPLICATE_LOGIN,
    ),
    openapi_extra=_admin_write_extra(admin_http.OrganizerCreate),
)
def admin_create_organizer(
    request: Request,
    response: Response,
    protected: tuple[str, admin_http.OrganizerCreate] = _admin_write_body(
        admin_http.OrganizerCreate
    ),
) -> admin_http.OrganizerAccount:
    token, data = protected
    with _admin_transaction(request, response) as connection:
        principal = access.create_organizer(
            connection,
            admin_token=token,
            name=data.name,
            kind=data.kind,
            login=data.login,
            password=data.password.get_secret_value(),
        )
        return admin_http.organizer_account(connection, principal.organizer_id)


@app.patch(
    "/api/v1/admin/organizers/{id}/password",
    tags=_ADMIN_TAGS,
    operation_id="changeOrganizerPassword",
    summary="Сменить пароль организатора",
    status_code=204,
    responses=_admin_responses(
        204,
        "Пароль сменён, все сеансы организатора отозваны.",
        write=True,
        missing=True,
    ),
    openapi_extra=_admin_write_extra(admin_http.PasswordChange),
)
def admin_change_password(
    request: Request,
    response: Response,
    organizer_id: Annotated[UrlId, Path(alias="id")],
    protected: tuple[str, admin_http.PasswordChange] = _admin_write_body(
        admin_http.PasswordChange
    ),
) -> None:
    token, data = protected
    with _admin_transaction(request, response) as connection:
        account_id = admin_http.organizer_account_id(connection, token, organizer_id)
        access.change_organizer_password(
            connection,
            admin_token=token,
            account_id=account_id,
            password=data.password.get_secret_value(),
        )


@app.patch(
    "/api/v1/admin/organizers/{id}/access",
    tags=_ADMIN_TAGS,
    operation_id="setOrganizerAccess",
    summary="Отключить или вернуть доступ",
    description=(
        "Отключение отзывает все сеансы и скрывает публикации одной транзакцией. "
        "После возврата доступа организатор публикует карточки повторно."
    ),
    responses=_admin_responses(
        200,
        "Состояние кабинета после операции.",
        example={**_ORGANIZER_EXAMPLE, "enabled": False},
        write=True,
        missing=True,
    ),
    openapi_extra=_admin_write_extra(admin_http.AccessChange, {"enabled": False}),
)
def admin_set_access(
    request: Request,
    response: Response,
    organizer_id: Annotated[UrlId, Path(alias="id")],
    protected: tuple[str, admin_http.AccessChange] = _admin_write_body(
        admin_http.AccessChange
    ),
) -> admin_http.OrganizerAccount:
    token, data = protected
    with _admin_transaction(request, response) as connection:
        account_id = admin_http.organizer_account_id(connection, token, organizer_id)
        access.set_organizer_enabled(
            connection, admin_token=token, account_id=account_id, enabled=data.enabled
        )
        return admin_http.organizer_account(connection, organizer_id)


@app.get(
    "/api/v1/admin/courses",
    tags=_ADMIN_TAGS,
    operation_id="listModerationCourses",
    summary="Найти карточку для модерации",
    description=(
        "Без фильтров возвращаются все карточки постранично. Если заданы оба ID, применяются оба фильтра. "
        "Возвращаются название карточки, имя организатора, идентификаторы, ревизия и состояние публикации."
    ),
    responses=_admin_responses(
        200, "Только сведения, необходимые для выбора карточки."
    ),
    openapi_extra={"x-access": "admin"},
)
def admin_courses(
    request: Request,
    response: Response,
    cookie: BrowserCookie,
    query: Annotated[admin_http.ModerationQuery, Query()],
) -> admin_http.ModerationPage:
    token = require_cookie(cookie)
    with _admin_transaction(request, response) as connection:
        require_session(connection, token, role="admin")
        return admin_http.list_moderation_courses(connection, query)


_MODERATION_WRITE = _admin_write_body(admin_http.ExpectedRevision)
_MODERATION_EXTRA = _admin_write_extra(
    admin_http.ExpectedRevision, {"expected_revision": 3}
)


def _moderation_responses(state: str) -> dict:
    return _admin_responses(
        200,
        "Состояние после модерации.",
        example={**_MODERATION_EXAMPLE, "revision": 4, "publication_state": state},
        write=True,
        missing=True,
        conflict=_REVISION_CONFLICT,
    )


@app.post(
    "/api/v1/admin/courses/{id}/block",
    tags=_ADMIN_TAGS,
    operation_id="blockCourse",
    summary="Снять публикацию и заблокировать повторную",
    description=(
        "Переводит карточку в blocked. Уже заблокированная карточка сохраняет состояние и ревизию."
    ),
    responses=_moderation_responses("blocked"),
    openapi_extra=_MODERATION_EXTRA,
)
def admin_block_course(
    request: Request,
    response: Response,
    course_id: Annotated[UrlId, Path(alias="id")],
    protected: tuple[str, admin_http.ExpectedRevision] = _MODERATION_WRITE,
) -> admin_http.ModerationCourse:
    token, data = protected
    with _admin_transaction(request, response) as connection:
        status = courses.block_course(
            connection,
            token,
            course_id=course_id,
            expected_revision=data.expected_revision,
        )
        return admin_http.ModerationCourse.model_validate(status)


@app.post(
    "/api/v1/admin/courses/{id}/permit-publication",
    tags=_ADMIN_TAGS,
    operation_id="permitPublication",
    summary="Разрешить повторную публикацию",
    description=(
        "Переводит blocked в unpublished. Карточка в другом состоянии сохраняет состояние и ревизию. "
        "Для новой публикации требуется действие организатора."
    ),
    responses=_moderation_responses("unpublished"),
    openapi_extra=_MODERATION_EXTRA,
)
def admin_permit_publication(
    request: Request,
    response: Response,
    course_id: Annotated[UrlId, Path(alias="id")],
    protected: tuple[str, admin_http.ExpectedRevision] = _MODERATION_WRITE,
) -> admin_http.ModerationCourse:
    token, data = protected
    with _admin_transaction(request, response) as connection:
        status = courses.permit_publication(
            connection,
            token,
            course_id=course_id,
            expected_revision=data.expected_revision,
        )
        return admin_http.ModerationCourse.model_validate(status)


def _organizer_responses(
    success: int,
    description: str,
    *,
    example: dict | None = None,
    write: bool = False,
    validation: bool = False,
    missing: bool = False,
    conflicts: tuple[ErrorDetails, ...] = (),
) -> dict:
    if write:
        codes = [
            "authentication_required",
            "forbidden",
            "origin_forbidden",
            "csrf_invalid",
            "auth_unavailable",
        ]
    else:
        codes = ["authentication_required", "forbidden"]
    if validation:
        codes.append("validation_error")
    responses = _auth_responses(*codes)
    responses[success] = {"description": description}
    if example is not None:
        responses[success]["content"] = {
            "application/json": {"example": deepcopy(example)}
        }
    errors: dict[int, tuple[ErrorDetails, ...]] = {500: (_INTERNAL, _DATABASE_ERROR)}
    if missing:
        errors[404] = (_HTTP_ERRORS[404],)
    if conflicts:
        errors[409] = conflicts
    for status, details in errors.items():
        responses[status] = {
            "model": ErrorResponse,
            "description": "Операция отклонена."
            if status == 409 and len(details) > 1
            else details[0].message,
            "content": {
                "application/json": {
                    "examples": {
                        detail.code: {"value": {"error": detail.model_dump()}}
                        for detail in details
                    }
                }
            },
        }
    return responses


def _organizer_write_extra(
    model: type[BaseModel] | None = None,
    *,
    example: dict | None = None,
    examples: dict | None = None,
) -> dict:
    extra = {
        "x-access": "organizer",
        "parameters": [_ORIGIN_PARAMETER, _CSRF_PARAMETER],
    }
    if model is not None:
        media = {"schema": model.model_json_schema()}
        if example is not None:
            media["example"] = deepcopy(example)
        if examples is not None:
            media["examples"] = deepcopy(examples)
        extra["requestBody"] = {
            "required": True,
            "content": {"application/json": media},
        }
    return extra


def _organizer_write_body(model: type[BaseModel]):
    async def parse(request: Request, cookie: BrowserCookie):
        token = require_csrf(request, cookie)
        data = await read_json_body(
            request, model, max_bytes=organizer_http.ORGANIZER_MAX_BYTES
        )
        return token, data

    return Depends(parse)


@contextmanager
def _organizer_transaction(
    request: Request, response: Response, *, hidden: bool = True
) -> Iterator[Connection]:
    try:
        with transaction(request) as connection:
            yield connection
    except access.RoleDenied:
        raise AuthError("forbidden") from None
    except AccessDenied:
        if hidden:
            raise HTTPException(404) from None
        raise AuthError("authentication_required") from None
    except course_data.InvalidCourseInput:
        raise AuthError("validation_error") from None
    response.headers.update(_NO_CACHE)


_ORGANIZER_PATCH_BODY = _organizer_write_body(organizer_http.DraftPatch)
_ORGANIZER_REVISION_BODY = _organizer_write_body(organizer_http.ExpectedRevision)
_ORGANIZER_REVISION_EXTRA = _organizer_write_extra(
    organizer_http.ExpectedRevision, example={"expected_revision": 3}
)


@app.get(
    "/api/v1/organizer/courses",
    tags=_ORGANIZER_TAGS,
    operation_id="listOwnCourses",
    summary="Прочитать список своих карточек",
    responses=_organizer_responses(
        200,
        "Карточки кабинета.",
        example=_OWN_COURSE_LIST_EXAMPLE,
    ),
    openapi_extra={"x-access": "organizer"},
)
def organizer_courses(
    request: Request,
    response: Response,
    cookie: BrowserCookie,
) -> organizer_http.OwnCourseList:
    token = require_cookie(cookie)
    with _organizer_transaction(request, response, hidden=False) as connection:
        require_session(connection, token, role="organizer")
        summaries = courses.list_courses(connection, token)
        return organizer_http.OwnCourseList.from_summaries(summaries)


@app.post(
    "/api/v1/organizer/courses",
    tags=_ORGANIZER_TAGS,
    operation_id="createDraft",
    summary="Создать пустой черновик",
    status_code=201,
    responses=_organizer_responses(
        201,
        "Создана собственная карточка.",
        example=_EMPTY_DRAFT_EXAMPLE,
        write=True,
    ),
    openapi_extra=_organizer_write_extra(),
)
def organizer_create_course(
    request: Request,
    response: Response,
    cookie: BrowserCookie,
) -> organizer_http.Draft:
    token = require_csrf(request, cookie)
    with _organizer_transaction(request, response, hidden=False) as connection:
        require_session(connection, token, role="organizer")
        draft = courses.create_course(connection, token)
        return organizer_http.Draft.from_draft(draft)


@app.get(
    "/api/v1/organizer/courses/{id}",
    tags=_ORGANIZER_TAGS,
    operation_id="readDraft",
    summary="Прочитать свой черновик",
    responses=_organizer_responses(
        200,
        "Черновик и состояние публикации.",
        example=_DRAFT_EXAMPLE,
        validation=True,
        missing=True,
    ),
    openapi_extra={"x-access": "organizer"},
)
def organizer_read_course(
    request: Request,
    response: Response,
    cookie: BrowserCookie,
    course_id: Annotated[UrlId, Path(alias="id")],
) -> organizer_http.Draft:
    token = require_cookie(cookie)
    with _organizer_transaction(request, response) as connection:
        require_session(connection, token, role="organizer")
        draft = courses.get_draft(connection, token, course_id=course_id)
        return organizer_http.Draft.from_draft(draft)


@app.patch(
    "/api/v1/organizer/courses/{id}",
    tags=_ORGANIZER_TAGS,
    operation_id="saveDraft",
    summary="Сохранить всю форму черновика",
    description=(
        "Кнопка «Сохранить» передаёт все поля формы вместе с ожидаемой ревизией. "
        "Пропуск любого поля даёт 422. Явный null очищает скалярное поле, если оно допускает null. "
        "Для tzid значение null поручает серверу определить пояс по правилам DraftPatch. "
        "Для направлений и уровней пустое значение — [], а null даёт 422. "
        "Сохранение меняет лишь черновик. При 409 перечитайте карточку и разрешите конфликт перед повторной отправкой."
    ),
    responses=_organizer_responses(
        200,
        "Сохранённая форма и её новая ревизия.",
        example=_SAVED_DRAFT_EXAMPLE,
        write=True,
        validation=True,
        missing=True,
        conflicts=(_REVISION_CONFLICT,),
    ),
    openapi_extra=_organizer_write_extra(
        organizer_http.DraftPatch, examples=_ORGANIZER_PATCH_EXAMPLES
    ),
)
def organizer_save_course(
    request: Request,
    response: Response,
    course_id: Annotated[UrlId, Path(alias="id")],
    protected: tuple[str, organizer_http.DraftPatch] = _ORGANIZER_PATCH_BODY,
) -> organizer_http.Draft:
    token, data = protected
    with _organizer_transaction(request, response) as connection:
        require_session(connection, token, role="organizer")
        draft = courses.save_draft(
            connection,
            token,
            course_id=course_id,
            expected_revision=data.expected_revision,
            data=organizer_http.course_data_from_patch(data),
        )
        return organizer_http.Draft.from_draft(draft)


@app.post(
    "/api/v1/organizer/courses/{id}/publish",
    tags=_ORGANIZER_TAGS,
    operation_id="publishDraft",
    summary="Опубликовать актуальный черновик",
    description=(
        "Снимок создаётся атомарно из проверенной формы. Теория, направление и уровень обязательны. "
        "Практика может быть null. При отказе предыдущий снимок сохраняется."
    ),
    responses=_organizer_responses(
        200,
        "Состояние после операции.",
        example=_PUBLISHED_STATUS_EXAMPLE,
        write=True,
        validation=True,
        missing=True,
        conflicts=(_REVISION_CONFLICT, _PUBLICATION_BLOCKED),
    ),
    openapi_extra=_ORGANIZER_REVISION_EXTRA,
)
def organizer_publish_course(
    request: Request,
    response: Response,
    course_id: Annotated[UrlId, Path(alias="id")],
    protected: tuple[str, organizer_http.ExpectedRevision] = _ORGANIZER_REVISION_BODY,
) -> organizer_http.CourseStatus:
    token, data = protected
    with _organizer_transaction(request, response) as connection:
        require_session(connection, token, role="organizer")
        status = courses.publish_course(
            connection,
            token,
            course_id=course_id,
            expected_revision=data.expected_revision,
        )
        return organizer_http.CourseStatus.from_status(status)


@app.post(
    "/api/v1/organizer/courses/{id}/unpublish",
    tags=_ORGANIZER_TAGS,
    operation_id="unpublishOwnCourse",
    summary="Снять свою карточку с публикации",
    description="Снятие сразу скрывает карточку из каталога и по прямой ссылке.",
    responses=_organizer_responses(
        200,
        "Состояние после операции.",
        example=_UNPUBLISHED_STATUS_EXAMPLE,
        write=True,
        validation=True,
        missing=True,
        conflicts=(_REVISION_CONFLICT,),
    ),
    openapi_extra=_ORGANIZER_REVISION_EXTRA,
)
def organizer_unpublish_course(
    request: Request,
    response: Response,
    course_id: Annotated[UrlId, Path(alias="id")],
    protected: tuple[str, organizer_http.ExpectedRevision] = _ORGANIZER_REVISION_BODY,
) -> organizer_http.CourseStatus:
    token, data = protected
    with _organizer_transaction(request, response) as connection:
        require_session(connection, token, role="organizer")
        status = courses.unpublish_course(
            connection,
            token,
            course_id=course_id,
            expected_revision=data.expected_revision,
        )
        return organizer_http.CourseStatus.from_status(status)


@app.post(
    "/api/v1/organizer/courses/{id}/delete",
    tags=_ORGANIZER_TAGS,
    operation_id="deleteOwnCourse",
    status_code=204,
    summary="Удалить свою карточку",
    responses=_organizer_responses(204, "Карточка удалена.", write=True, validation=True,
                                  missing=True, conflicts=(_REVISION_CONFLICT,)),
    openapi_extra=_ORGANIZER_REVISION_EXTRA,
)
def organizer_delete_course(
    request: Request,
    response: Response,
    course_id: Annotated[UrlId, Path(alias="id")],
    protected: tuple[str, organizer_http.ExpectedRevision] = _ORGANIZER_REVISION_BODY,
) -> None:
    token, data = protected
    with _organizer_transaction(request, response) as connection:
        require_session(connection, token, role="organizer")
        courses.delete_course(connection, token, course_id=course_id, expected_revision=data.expected_revision)
