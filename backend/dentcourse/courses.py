"""Organizer cabinet and moderation operations for a caller-owned transaction."""

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.engine import Connection, Row

from dentcourse.access import (
    AccessDenied,
    authenticate,
    authenticate_admin_for_organizer,
)
from dentcourse.course_data import (
    CourseData,
    is_id,
    validate_course_data,
    version_fields,
)
from dentcourse.models import (
    Account,
    Course,
    CourseVersion,
    VersionDirection,
    VersionLevel,
)


class RevisionConflict(Exception):
    def __init__(self) -> None:
        super().__init__("Карточка изменилась. Откройте актуальную версию.")


class PublicationBlocked(Exception):
    def __init__(self) -> None:
        super().__init__("Для публикации нужно разрешение администратора.")


class ModerationCourseNotFound(AccessDenied):
    """No course matches the target of an authorized moderation action."""


@dataclass(frozen=True)
class CourseStatus:
    course_id: int
    revision: int
    publication_state: str
    published_at: datetime | None
    organizer_id: int


@dataclass(frozen=True)
class CourseSummary:
    status: CourseStatus
    title: str | None


@dataclass(frozen=True)
class Draft:
    status: CourseStatus
    data: CourseData


_courses = Course.__table__
_versions = CourseVersion.__table__
_directions = VersionDirection.__table__
_levels = VersionLevel.__table__


def _status(row: Row) -> CourseStatus:
    return CourseStatus(
        row.id,
        row.revision,
        row.publication_state,
        None if row.published_at is None else row.published_at.astimezone(timezone.utc),
        row.organizer_id,
    )


def _version(connection: Connection, course_id: int, kind: str, *, lock: bool = False):
    statement = select(_versions).where(
        _versions.c.course_id == course_id, _versions.c.kind == kind
    )
    if lock:
        statement = statement.with_for_update()
    return connection.execute(statement).one_or_none()


def _version_data(connection: Connection, version: Row) -> CourseData:
    fields = {name: version._mapping[name] for name in version_fields}
    for name in ("starts_at", "ends_at"):
        if fields[name] is not None:
            fields[name] = fields[name].astimezone(timezone.utc)
    for table, key in ((_directions, "direction_id"), (_levels, "level_id")):
        column = table.c[key]
        fields[f"{key}s"] = tuple(
            connection.scalars(
                select(column).where(table.c.version_id == version.id).order_by(column)
            )
        )
    return CourseData(**fields)


def _replace_links(
    connection: Connection, table, key: str, version_id: int, ids: tuple[int, ...]
):
    connection.execute(delete(table).where(table.c.version_id == version_id))
    if ids:
        connection.execute(
            insert(table), [{"version_id": version_id, key: value} for value in ids]
        )


def _write_version(
    connection: Connection,
    course_id: int,
    kind: str,
    data: CourseData,
    now: datetime,
    *,
    existing: Row | None,
) -> None:
    fields = {name: getattr(data, name) for name in version_fields}
    if existing is None:
        version_id = connection.scalar(
            insert(_versions)
            .values(course_id=course_id, kind=kind, updated_at=now, **fields)
            .returning(_versions.c.id)
        )
    else:
        version_id = existing.id
        connection.execute(
            update(_versions)
            .where(_versions.c.id == version_id)
            .values(updated_at=now, **fields)
        )
    _replace_links(
        connection, _directions, "direction_id", version_id, data.direction_ids
    )
    _replace_links(connection, _levels, "level_id", version_id, data.level_ids)


def _advance(
    connection: Connection,
    course: Row,
    now: datetime,
    **changes,
) -> CourseStatus:
    row = connection.execute(
        update(_courses)
        .where(_courses.c.id == course.id)
        .values(revision=course.revision + 1, updated_at=now, **changes)
        .returning(_courses)
    ).one()
    return _status(row)


def _clock(connection: Connection) -> datetime:
    return connection.scalar(select(func.clock_timestamp()))


def _owned_course(
    connection: Connection,
    token: str,
    course_id: int,
    *,
    lock: bool = False,
) -> Row:
    actor = authenticate(connection, token, role="organizer")
    if not is_id(course_id):
        raise AccessDenied()
    statement = select(_courses).where(
        _courses.c.id == course_id, _courses.c.organizer_id == actor.organizer_id
    )
    if lock:
        statement = statement.with_for_update()
    course = connection.execute(statement).one_or_none()
    if course is None:
        raise AccessDenied()
    return course


def _course_for_moderation(connection: Connection, token: str, course_id: int) -> Row:
    if not is_id(course_id):
        raise AccessDenied()
    # Resolve the account for lock ordering. No card contents are fetched here.
    owner_account_id = connection.scalar(
        select(Account.id)
        .join(_courses, _courses.c.organizer_id == Account.organizer_id)
        .where(_courses.c.id == course_id)
    )
    if owner_account_id is None:
        authenticate(connection, token, role="admin")
        raise ModerationCourseNotFound()
    authenticate_admin_for_organizer(connection, token, owner_account_id)
    course = connection.execute(
        select(_courses)
        .join(Account, Account.organizer_id == _courses.c.organizer_id)
        .where(_courses.c.id == course_id, Account.id == owner_account_id)
        .with_for_update(of=_courses)
    ).one_or_none()
    if course is None:
        raise ModerationCourseNotFound()
    return course


def _check_revision(course: Row, expected_revision: int) -> None:
    if not is_id(expected_revision) or course.revision != expected_revision:
        raise RevisionConflict()


def _draft_version(
    connection: Connection, course_id: int, *, lock: bool = False
) -> Row:
    draft = _version(connection, course_id, "draft", lock=lock)
    if draft is None:
        raise RuntimeError("У запуска отсутствует обязательный черновик.")
    return draft


def create_course(connection: Connection, token: str) -> Draft:
    with connection.begin_nested():
        actor = authenticate(connection, token, role="organizer")
        course = connection.execute(
            insert(_courses).values(organizer_id=actor.organizer_id).returning(_courses)
        ).one()
        connection.execute(insert(_versions).values(course_id=course.id, kind="draft"))
        return Draft(_status(course), CourseData())


def list_courses(connection: Connection, token: str) -> tuple[CourseSummary, ...]:
    actor = authenticate(connection, token, role="organizer")
    rows = connection.execute(
        select(
            _courses.c.id,
            _courses.c.organizer_id,
            _courses.c.revision,
            _courses.c.publication_state,
            _courses.c.published_at,
            _versions.c.title,
        )
        .join(
            _versions,
            and_(_versions.c.course_id == _courses.c.id, _versions.c.kind == "draft"),
        )
        .where(_courses.c.organizer_id == actor.organizer_id)
        .order_by(_courses.c.id)
    )
    return tuple(CourseSummary(_status(row), row.title) for row in rows)


def get_draft(connection: Connection, token: str, *, course_id: int) -> Draft:
    with connection.begin_nested():
        course = _owned_course(connection, token, course_id)
        return Draft(
            _status(course),
            _version_data(connection, _draft_version(connection, course.id)),
        )


def save_draft(
    connection: Connection,
    token: str,
    *,
    course_id: int,
    expected_revision: int,
    data: CourseData,
) -> Draft:
    with connection.begin_nested():
        course = _owned_course(connection, token, course_id, lock=True)
        _check_revision(course, expected_revision)
        draft = _draft_version(connection, course.id, lock=True)
        valid = validate_course_data(connection, data)
        now = _clock(connection)
        _write_version(connection, course.id, "draft", valid, now, existing=draft)
        return Draft(_advance(connection, course, now), valid)


def publish_course(
    connection: Connection,
    token: str,
    *,
    course_id: int,
    expected_revision: int,
) -> CourseStatus:
    with connection.begin_nested():
        course = _owned_course(connection, token, course_id, lock=True)
        _check_revision(course, expected_revision)
        if course.publication_state == "blocked":
            raise PublicationBlocked()
        draft = _draft_version(connection, course.id, lock=True)
        data = validate_course_data(
            connection,
            _version_data(connection, draft),
            for_publication=True,
        )
        snapshot = _version(connection, course.id, "snapshot", lock=True)
        now = _clock(connection)
        _write_version(connection, course.id, "snapshot", data, now, existing=snapshot)
        return _advance(
            connection,
            course,
            now,
            publication_state="published",
            published_at=now,
        )


def unpublish_course(
    connection: Connection,
    token: str,
    *,
    course_id: int,
    expected_revision: int,
) -> CourseStatus:
    with connection.begin_nested():
        course = _owned_course(connection, token, course_id, lock=True)
        _check_revision(course, expected_revision)
        if course.publication_state == "published":
            return _advance(
                connection, course, _clock(connection), publication_state="unpublished"
            )
        return _status(course)


def delete_course(connection: Connection, token: str, *, course_id: int, expected_revision: int) -> None:
    with connection.begin_nested():
        course = _owned_course(connection, token, course_id, lock=True)
        _check_revision(course, expected_revision)
        connection.execute(delete(_versions).where(_versions.c.course_id == course.id))
        connection.execute(delete(_courses).where(_courses.c.id == course.id))


def block_course(
    connection: Connection,
    admin_token: str,
    *,
    course_id: int,
    expected_revision: int,
) -> CourseStatus:
    with connection.begin_nested():
        course = _course_for_moderation(connection, admin_token, course_id)
        _check_revision(course, expected_revision)
        if course.publication_state != "blocked":
            return _advance(
                connection, course, _clock(connection), publication_state="blocked"
            )
        return _status(course)


def permit_publication(
    connection: Connection,
    admin_token: str,
    *,
    course_id: int,
    expected_revision: int,
) -> CourseStatus:
    with connection.begin_nested():
        course = _course_for_moderation(connection, admin_token, course_id)
        _check_revision(course, expected_revision)
        if course.publication_state == "blocked":
            return _advance(
                connection, course, _clock(connection), publication_state="unpublished"
            )
        return _status(course)
