"""Public catalog query and response models at the HTTP boundary."""

import base64
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import re
from struct import Struct
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    WithJsonSchema,
)

from dentcourse import catalog
from dentcourse.course_data import is_id
from dentcourse.http_models import JsonId, MAX_HTTP_ID, UrlId, read_url_id


DEFAULT_VISITOR_ZONE = "Europe/Moscow"
COURSE_FORMATS = ("offline", "online")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_RUBLES = r"^[0-9]{1,10}(\.[0-9]{1,2})?$"
_RUBLES_OUT = r"^[0-9]{1,10}\.[0-9]{2}$"
_OFFSET = r"(Z|[+-][0-9]{2}:[0-9]{2})$"
_CURSOR_CHARACTERS = re.compile(r"[A-Za-z0-9_-]+")
_CURSOR_FIELDS = Struct(">BqQ")
_CURSOR_VERSION = 1
_CURSOR_CHECKSUM_BYTES = 8
_CURSOR_BYTES = _CURSOR_FIELDS.size + _CURSOR_CHECKSUM_BYTES
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _read_date(value: object) -> date:
    if isinstance(value, str) and _DATE.fullmatch(value):
        return date.fromisoformat(value)
    raise ValueError("Expected a date in YYYY-MM-DD format")


def _read_visitor_zone(value: object) -> str:
    if (
        not isinstance(value, str)
        or value in {"localtime", "posixrules"}
        or value.startswith(("posix/", "right/"))
    ):
        raise ValueError("Expected a named IANA time zone")
    catalog.visitor_zone(value)
    return value


CalendarDate = Annotated[date, BeforeValidator(_read_date)]
VisitorZone = Annotated[
    str, Field(min_length=1, max_length=255), BeforeValidator(_read_visitor_zone)
]
CourseFormat = Literal["offline", "online"]
ClassificationFilterId = Annotated[
    int,
    Field(strict=True, ge=1, le=catalog.MAX_CLASSIFICATION_FILTER_ID),
    BeforeValidator(read_url_id),
]
PriceFilter = Annotated[str, Field(pattern=_RUBLES)]
Rubles = Annotated[str, Field(pattern=_RUBLES_OUT)]
OpaqueCursor = Annotated[str, Field(min_length=1, max_length=128)]
OffsetDateTime = Annotated[
    AwareDatetime,
    WithJsonSchema({"type": "string", "format": "date-time", "pattern": _OFFSET}),
]


class CatalogQuery(BaseModel):
    search: str = Field(default="", max_length=256, description="Слова запроса.")
    direction_ids: list[ClassificationFilterId] = Field(
        default_factory=list,
        max_length=100,
        description="Повторяющийся параметр направлений. Достаточно одного совпадения. ID справочника до 32767.",
        examples=[[2, 3]],
    )
    level_ids: list[ClassificationFilterId] = Field(
        default_factory=list,
        max_length=100,
        description="Повторяющийся параметр уровней. Достаточно одного совпадения. ID справочника до 32767.",
        examples=[[1, 2]],
    )
    format: CourseFormat | None = None
    city_id: UrlId | None = None
    date_from: CalendarDate | None = None
    date_to: CalendarDate | None = None
    min_price_rub: PriceFilter | None = None
    max_price_rub: PriceFilter | None = None
    tzid: VisitorZone = DEFAULT_VISITOR_ZONE
    limit: int = Field(default=20, ge=1, le=100)
    cursor: OpaqueCursor | None = Field(
        default=None,
        description="Непрозрачный курсор. Передавайте его без изменений с теми же фильтрами.",
    )

    def filters(self) -> catalog.CatalogFilters:
        filters = catalog.CatalogFilters(
            search=self.search,
            direction_ids=tuple(self.direction_ids),
            level_ids=tuple(self.level_ids),
            format=self.format,
            city_id=self.city_id,
            date_from=self.date_from,
            date_to=self.date_to,
            min_price_rub=None
            if self.min_price_rub is None
            else Decimal(self.min_price_rub),
            max_price_rub=None
            if self.max_price_rub is None
            else Decimal(self.max_price_rub),
        )
        catalog.validate_filters(filters)
        return filters


class ReferenceValue(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    id: JsonId
    name: str


class FilterCity(ReferenceValue):
    tzid: str


class FilterOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    directions: tuple[ReferenceValue, ...]
    levels: tuple[ReferenceValue, ...]
    formats: tuple[CourseFormat, ...]
    cities: tuple[FilterCity, ...]


class CatalogSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: JsonId
    title: str
    levels: tuple[str, ...]
    price_rub: Rubles
    starts_at: OffsetDateTime
    ends_at: OffsetDateTime
    source_tzid: str
    display_tzid: str = Field(
        description=(
            "Пояс фактического отображения. UTC используется, если перевод в запрошенный пояс "
            "вышел бы за поддерживаемый диапазон или потребовал бы смещения с секундами."
        ),
    )
    format: CourseFormat
    city: ReferenceValue | None

    @staticmethod
    def representation(item: catalog.CourseSummary) -> dict:
        starts_at, ends_at = item.starts_at, item.ends_at
        if any(
            value.utcoffset() % timedelta(minutes=1) for value in (starts_at, ends_at)
        ):
            # Historical IANA offsets with seconds cannot be expressed in RFC 3339.
            starts_at = starts_at.astimezone(timezone.utc)
            ends_at = ends_at.astimezone(timezone.utc)
        return {
            "course_id": item.course_id,
            "title": item.title,
            "levels": item.levels,
            "price_rub": format(item.price_rub, ".2f"),
            "starts_at": starts_at,
            "ends_at": ends_at,
            "source_tzid": item.source_tzid,
            "display_tzid": getattr(starts_at.tzinfo, "key", "UTC"),
            "format": item.format,
            "city": item.city,
        }


class PublicCourse(CatalogSummary):
    directions: tuple[str, ...]
    theory_program: str
    practice_program: str | None
    lecturer: str
    requirements: str
    external_url: Annotated[str, Field(pattern=r"^[hH][tT][tT][pP][sS]?://")]

    @classmethod
    def from_course(cls, item: catalog.PublicCourse) -> "PublicCourse":
        return cls(
            **cls.representation(item),
            directions=item.directions,
            theory_program=item.theory_program,
            practice_program=item.practice_program,
            lecturer=item.lecturer,
            requirements=item.requirements,
            external_url=item.external_url,
        )


class CatalogPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: tuple[CatalogSummary, ...]
    next_cursor: OpaqueCursor | None

    @classmethod
    def from_page(cls, page: catalog.CatalogPage) -> "CatalogPage":
        return cls(
            items=tuple(
                CatalogSummary(**CatalogSummary.representation(item))
                for item in page.items
            ),
            next_cursor=None
            if page.next_cursor is None
            else encode_cursor(page.next_cursor),
        )


def _base64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def encode_cursor(cursor: catalog.CatalogCursor) -> str:
    delta = cursor.starts_at - _EPOCH
    microseconds = (
        delta.days * 86_400 + delta.seconds
    ) * 1_000_000 + delta.microseconds
    fields = _CURSOR_FIELDS.pack(_CURSOR_VERSION, microseconds, cursor.course_id)
    return _base64(fields + sha256(fields).digest()[:_CURSOR_CHECKSUM_BYTES])


def decode_cursor(token: str | None) -> catalog.CatalogCursor | None:
    if token is None:
        return None
    try:
        if not _CURSOR_CHARACTERS.fullmatch(token):
            raise ValueError
        data = base64.b64decode(
            token + "=" * (-len(token) % 4), altchars=b"-_", validate=True
        )
        if len(data) != _CURSOR_BYTES or _base64(data) != token:
            raise ValueError
        fields, checksum = data[: _CURSOR_FIELDS.size], data[_CURSOR_FIELDS.size :]
        if checksum != sha256(fields).digest()[:_CURSOR_CHECKSUM_BYTES]:
            raise ValueError
        version, microseconds, course_id = _CURSOR_FIELDS.unpack(fields)
        if version != _CURSOR_VERSION or not is_id(course_id, maximum=MAX_HTTP_ID):
            raise ValueError
        return catalog.CatalogCursor(
            _EPOCH + timedelta(microseconds=microseconds), course_id
        )
    except (ValueError, OverflowError):
        raise catalog.InvalidCatalogQuery("Некорректный курсор каталога.") from None
