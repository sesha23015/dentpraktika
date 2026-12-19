"""Organizer cabinet HTTP models and draft projections."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    WithJsonSchema,
)

from dentcourse import courses
from dentcourse.course_data import CourseData
from dentcourse.http_models import JsonId


ORGANIZER_MAX_BYTES = 64 * 1024
_RUBLES = r"^[0-9]{1,10}(\.[0-9]{1,2})?$"
_EXTERNAL_URL = r"^[hH][tT][tT][pP][sS]?://"
_OFFSET_PATTERN = r"(Z|[+-][0-9]{2}:[0-9]{2})$"
_RFC3339 = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})$"
)
_PUBLICATION_STATES = Literal["unpublished", "published", "blocked"]
CourseFormat = Literal["offline", "online"]
_Rubles = Annotated[str, Field(pattern=_RUBLES)]
_ExternalUrl = Annotated[str, Field(pattern=_EXTERNAL_URL)]
OffsetDateTime = Annotated[
    AwareDatetime,
    WithJsonSchema(
        {"type": "string", "format": "date-time", "pattern": _OFFSET_PATTERN}
    ),
]


def _read_offset_datetime(value: object) -> datetime:
    if not isinstance(value, str) or _RFC3339.fullmatch(value) is None:
        raise ValueError("Expected an RFC 3339 date-time with an explicit offset")
    try:
        parsed = datetime.fromisoformat(
            value[:-1] + "+00:00" if value.endswith("Z") else value
        )
    except ValueError:
        raise ValueError("Expected a valid RFC 3339 date-time") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Expected an explicit UTC offset")
    return parsed


_InputDateTime = Annotated[
    datetime,
    BeforeValidator(_read_offset_datetime),
    WithJsonSchema(
        {"type": "string", "format": "date-time", "pattern": _OFFSET_PATTERN}
    ),
]


def _unique_ids(value: list[int]) -> list[int]:
    if len(set(value)) != len(value):
        raise ValueError("IDs must be unique")
    return value


_Selection = Annotated[
    list[JsonId],
    Field(json_schema_extra={"uniqueItems": True}),
    AfterValidator(_unique_ids),
]
_SelectionOut = Annotated[
    tuple[JsonId, ...], Field(json_schema_extra={"uniqueItems": True})
]


class _StrictBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class ExpectedRevision(_StrictBody):
    expected_revision: JsonId


class DraftPatch(_StrictBody):
    expected_revision: JsonId
    title: str | None
    theory_program: str | None
    practice_program: str | None
    lecturer: str | None
    requirements: str | None
    format: CourseFormat | None
    city_id: JsonId | None
    tzid: str | None
    starts_at: _InputDateTime | None
    ends_at: _InputDateTime | None
    price_rub: _Rubles | None
    external_url: _ExternalUrl | None
    direction_ids: _Selection
    level_ids: _Selection


def course_data_from_patch(patch: DraftPatch) -> CourseData:
    return CourseData(
        title=patch.title,
        theory_program=patch.theory_program,
        practice_program=patch.practice_program,
        lecturer=patch.lecturer,
        requirements=patch.requirements,
        format=patch.format,
        city_id=patch.city_id,
        tzid=patch.tzid,
        starts_at=patch.starts_at,
        ends_at=patch.ends_at,
        price_rub=None if patch.price_rub is None else Decimal(patch.price_rub),
        external_url=patch.external_url,
        direction_ids=tuple(patch.direction_ids),
        level_ids=tuple(patch.level_ids),
    )


class CourseStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: JsonId
    revision: JsonId
    publication_state: _PUBLICATION_STATES
    published_at: OffsetDateTime | None

    @classmethod
    def from_status(cls, status: courses.CourseStatus) -> "CourseStatus":
        return cls(
            course_id=status.course_id,
            revision=status.revision,
            publication_state=status.publication_state,
            published_at=status.published_at,
        )


def _display_time(value: datetime | None, tzid: str | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        instant = value.replace(tzinfo=timezone.utc)
    else:
        instant = value.astimezone(timezone.utc)
    if tzid is not None:
        try:
            local = instant.astimezone(ZoneInfo(tzid))
        except (ZoneInfoNotFoundError, ValueError, OSError, OverflowError):
            return instant
        offset = local.utcoffset()
        if offset is not None and not offset % timedelta(minutes=1):
            return local
    return instant


class DraftData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None
    theory_program: str | None
    practice_program: str | None
    lecturer: str | None
    requirements: str | None
    format: CourseFormat | None
    city_id: JsonId | None
    tzid: str | None
    starts_at: OffsetDateTime | None
    ends_at: OffsetDateTime | None
    price_rub: _Rubles | None
    external_url: _ExternalUrl | None
    direction_ids: _SelectionOut
    level_ids: _SelectionOut

    @classmethod
    def from_data(cls, data: CourseData) -> "DraftData":
        return cls(
            title=data.title,
            theory_program=data.theory_program,
            practice_program=data.practice_program,
            lecturer=data.lecturer,
            requirements=data.requirements,
            format=data.format,
            city_id=data.city_id,
            tzid=data.tzid,
            starts_at=_display_time(data.starts_at, data.tzid),
            ends_at=_display_time(data.ends_at, data.tzid),
            price_rub=None if data.price_rub is None else format(data.price_rub, ".2f"),
            external_url=data.external_url,
            direction_ids=tuple(data.direction_ids),
            level_ids=tuple(data.level_ids),
        )


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: CourseStatus
    data: DraftData

    @classmethod
    def from_draft(cls, draft: courses.Draft) -> "Draft":
        return cls(
            status=CourseStatus.from_status(draft.status),
            data=DraftData.from_data(draft.data),
        )


class OwnCourseSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: JsonId
    revision: JsonId
    publication_state: _PUBLICATION_STATES
    published_at: OffsetDateTime | None
    title: str | None

    @classmethod
    def from_summary(cls, item: courses.CourseSummary) -> "OwnCourseSummary":
        return cls(
            course_id=item.status.course_id,
            revision=item.status.revision,
            publication_state=item.status.publication_state,
            published_at=item.status.published_at,
            title=item.title,
        )


class OwnCourseList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OwnCourseSummary]

    @classmethod
    def from_summaries(
        cls, items: tuple[courses.CourseSummary, ...]
    ) -> "OwnCourseList":
        return cls(items=[OwnCourseSummary.from_summary(item) for item in items])
