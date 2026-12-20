"""Minimal administrative HTTP models and transaction-scoped reads."""

import base64
from struct import Struct
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema
from sqlalchemy import select
from sqlalchemy.engine import Connection

from dentcourse import access
from dentcourse.http_models import JsonId, MAX_HTTP_ID, UrlId, read_url_id
from dentcourse.models import Course, CourseVersion


ADMIN_MAX_BYTES = 64 * 1024
_PUBLICATION_STATES = Literal["unpublished", "published", "blocked"]
_OrganizerKind = Literal["lecturer", "training_center"]
_ORGANIZER_TEXT_PATTERN = r"^[^\x00]*[^\s\x00][^\x00]*$"
_OrganizerText = Annotated[
    str, Field(min_length=1, max_length=256, pattern=_ORGANIZER_TEXT_PATTERN)
]
_ExactLogin = Annotated[str, Field(min_length=1, pattern=_ORGANIZER_TEXT_PATTERN)]
_Password = Annotated[SecretStr, Field(min_length=1, max_length=1024)]
_AdminCursor = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{12}$")]
_CURSOR = Struct(">cQ")

_accounts = access.accounts
_organizers = access.organizers
_courses = Course.__table__

_ORGANIZER_ACCOUNTS = (
    select(
        _organizers.c.id.label("organizer_id"),
        _organizers.c.name,
        _organizers.c.kind,
        _accounts.c.login,
        _accounts.c.enabled,
    )
    .join(_accounts, _accounts.c.organizer_id == _organizers.c.id)
    .where(_accounts.c.role == "organizer")
)


class _StrictBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class PasswordChange(_StrictBody):
    password: _Password


class OrganizerCreate(PasswordChange):
    name: _OrganizerText
    kind: _OrganizerKind
    login: _OrganizerText


class AccessChange(_StrictBody):
    enabled: bool


class ExpectedRevision(_StrictBody):
    expected_revision: JsonId


class _AdminQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organizer_id: UrlId | SkipJsonSchema[None] = Field(
        default=None, description="Точный ID кабинета."
    )
    limit: Annotated[
        int, Field(strict=True, ge=1, le=100), BeforeValidator(read_url_id)
    ] = Field(default=20, description="Максимальное число записей.")
    cursor: _AdminCursor | SkipJsonSchema[None] = Field(
        default=None, description="Продолжение выборки с теми же параметрами."
    )


class OrganizerQuery(_AdminQuery):
    login: _ExactLogin | SkipJsonSchema[None] = Field(
        default=None,
        description="Точный логин, включая сохранённые логины длиннее 256 символов.",
    )

    @model_validator(mode="after")
    def require_filter(self):
        if self.organizer_id is None and self.login is None:
            raise ValueError("An organizer ID or login is required")
        return self


class ModerationQuery(_AdminQuery):
    course_id: UrlId | SkipJsonSchema[None] = Field(
        default=None, description="Точный ID карточки."
    )

class _Projection(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


class OrganizerAccount(_Projection):
    organizer_id: JsonId
    name: str
    kind: _OrganizerKind
    login: str
    enabled: bool


class OrganizerPage(_Projection):
    items: list[OrganizerAccount]
    next_cursor: _AdminCursor | None


class ModerationCourse(_Projection):
    course_id: JsonId
    organizer_id: JsonId
    revision: JsonId
    publication_state: _PUBLICATION_STATES


class ModerationListItem(ModerationCourse):
    title: str | None
    organizer_name: str


class ModerationPage(_Projection):
    items: list[ModerationListItem]
    next_cursor: _AdminCursor | None


class InvalidAdminQuery(ValueError):
    """The supplied cursor does not address the requested collection."""


def _cursor_start(cursor: str | None, collection: bytes) -> int:
    if cursor is None:
        return 0
    scope, after = _CURSOR.unpack(base64.urlsafe_b64decode(cursor))
    if scope != collection or not 1 <= after <= MAX_HTTP_ID:
        raise InvalidAdminQuery()
    return after


def _next_cursor(
    rows: list, limit: int, collection: bytes, id_label: str
) -> str | None:
    if len(rows) <= limit:
        return None
    last_id = getattr(rows[limit - 1], id_label)
    return base64.urlsafe_b64encode(_CURSOR.pack(collection, last_id)).decode("ascii")


def list_organizers(connection: Connection, query: OrganizerQuery) -> OrganizerPage:
    collection = b"o"
    after = _cursor_start(query.cursor, collection)
    statement = _ORGANIZER_ACCOUNTS.where(_organizers.c.id > after)
    if query.organizer_id is not None:
        statement = statement.where(_organizers.c.id == query.organizer_id)
    if query.login is not None:
        statement = statement.where(
            access.normalize_login(_accounts.c.login)
            == access.normalize_login(query.login)
        )
    rows = connection.execute(
        statement.order_by(_organizers.c.id).limit(query.limit + 1)
    ).all()
    return OrganizerPage(
        items=[OrganizerAccount.model_validate(row) for row in rows[: query.limit]],
        next_cursor=_next_cursor(rows, query.limit, collection, "organizer_id"),
    )


def organizer_account(connection: Connection, organizer_id: int) -> OrganizerAccount:
    row = connection.execute(
        _ORGANIZER_ACCOUNTS.where(_organizers.c.id == organizer_id)
    ).one()
    return OrganizerAccount.model_validate(row)


def organizer_account_id(connection: Connection, token: str, organizer_id: int) -> int:
    account_id = connection.scalar(
        select(_accounts.c.id).where(
            _accounts.c.organizer_id == organizer_id, _accounts.c.role == "organizer"
        )
    )
    # The preliminary ID lookup only routes the action. The service validates
    # the session and target under the shared account lock order.
    if account_id is None:
        access.authenticate(connection, token, role="admin")
        raise access.OrganizerNotFound()
    return account_id


def list_moderation_courses(
    connection: Connection, query: ModerationQuery
) -> ModerationPage:
    collection = b"c"
    after = _cursor_start(query.cursor, collection)
    draft = CourseVersion.__table__.alias("moderation_draft")
    statement = select(
        _courses.c.id.label("course_id"),
        _courses.c.organizer_id,
        _courses.c.revision,
        _courses.c.publication_state,
        draft.c.title,
        _organizers.c.name.label("organizer_name"),
    ).join(_organizers, _organizers.c.id == _courses.c.organizer_id).join(
        draft, (draft.c.course_id == _courses.c.id) & (draft.c.kind == "draft")
    ).where(_courses.c.id > after)
    if query.course_id is not None:
        statement = statement.where(_courses.c.id == query.course_id)
    if query.organizer_id is not None:
        statement = statement.where(_courses.c.organizer_id == query.organizer_id)
    rows = connection.execute(
        statement.order_by(_courses.c.id).limit(query.limit + 1)
    ).all()
    return ModerationPage(
        items=[ModerationListItem.model_validate(row) for row in rows[: query.limit]],
        next_cursor=_next_cursor(rows, query.limit, collection, "course_id"),
    )
