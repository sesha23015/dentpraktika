"""Anonymous reads from the shared PostgreSQL visibility view."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Context, Decimal, localcontext
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import TSVECTOR, aggregate_order_by, array_agg
from sqlalchemy.engine import Connection, Row
from sqlalchemy.exc import SQLAlchemyError

from dentcourse.course_data import is_id
from dentcourse.models import City, Direction, Level, VersionDirection, VersionLevel


MAX_CLASSIFICATION_FILTER_ID = 32767


class InvalidCatalogQuery(ValueError):
    """The catalog request has invalid filters, cursor, or presentation settings."""


class CatalogUnavailable(Exception):
    def __init__(self, db_error: SQLAlchemyError) -> None:
        super().__init__("Каталог временно недоступен.")
        self.db_error = db_error


@dataclass(frozen=True)
class CatalogFilters:
    search: str = ""
    direction_ids: tuple[int, ...] = ()
    level_ids: tuple[int, ...] = ()
    format: str | None = None
    city_id: int | None = None
    date_from: date | None = None
    date_to: date | None = None
    min_price_rub: Decimal | None = None
    max_price_rub: Decimal | None = None


@dataclass(frozen=True)
class CatalogCursor:
    starts_at: datetime
    course_id: int


@dataclass(frozen=True)
class CatalogReferenceValue:
    id: int
    name: str


@dataclass(frozen=True)
class CatalogCity(CatalogReferenceValue):
    pass


@dataclass(frozen=True)
class FilterCity(CatalogCity):
    tzid: str


@dataclass(frozen=True)
class CatalogFilterOptions:
    directions: tuple[CatalogReferenceValue, ...]
    levels: tuple[CatalogReferenceValue, ...]
    cities: tuple[FilterCity, ...]


@dataclass(frozen=True)
class CourseSummary:
    course_id: int
    title: str
    levels: tuple[str, ...]
    price_rub: Decimal
    starts_at: datetime
    ends_at: datetime
    source_tzid: str
    format: str
    city: CatalogCity | None


@dataclass(frozen=True)
class PublicCourse(CourseSummary):
    directions: tuple[str, ...]
    theory_program: str
    practice_program: str | None
    lecturer: str
    requirements: str
    external_url: str


@dataclass(frozen=True)
class CatalogPage:
    items: tuple[CourseSummary, ...]
    next_cursor: CatalogCursor | None


_view = sa.table(
    "public_courses",
    sa.column("course_id", sa.BigInteger),
    sa.column("version_id", sa.BigInteger),
    sa.column("title", sa.Text),
    sa.column("theory_program", sa.Text),
    sa.column("practice_program", sa.Text),
    sa.column("lecturer", sa.Text),
    sa.column("requirements", sa.Text),
    sa.column("external_url", sa.Text),
    sa.column("format", sa.Text),
    sa.column("city_id", sa.BigInteger),
    sa.column("city_name", sa.Text),
    sa.column("source_tzid", sa.Text),
    sa.column("starts_at", sa.DateTime(timezone=True)),
    sa.column("ends_at", sa.DateTime(timezone=True)),
    sa.column("price_rub", sa.Numeric(12, 2)),
    sa.column("local_start_date", sa.Date),
    sa.column("local_end_date", sa.Date),
    sa.column("search_document", TSVECTOR),
)
_v = _view.c
_query_config = sa.literal_column("'catalog_russian'::regconfig")
_max_price = Decimal("9999999999.99")


def _classification_names(catalog, links, ref_id):
    return (
        sa.select(array_agg(aggregate_order_by(catalog.name, catalog.id)))
        .join(links, catalog.id == ref_id)
        .where(links.version_id == _v.version_id)
        .correlate(_view)
        .scalar_subquery()
    )


_summary_columns = (
    _v.course_id,
    _v.title,
    _classification_names(Level, VersionLevel, VersionLevel.level_id).label("levels"),
    _v.price_rub,
    sa.func.timezone(sa.literal_column("'UTC'"), _v.starts_at).label("starts_at_utc"),
    sa.func.timezone(sa.literal_column("'UTC'"), _v.ends_at).label("ends_at_utc"),
    _v.source_tzid,
    _v.format,
    _v.city_id,
    _v.city_name,
)
_card_columns = (
    *_summary_columns,
    _classification_names(
        Direction, VersionDirection, VersionDirection.direction_id
    ).label("directions"),
    _v.theory_program,
    _v.practice_program,
    _v.lecturer,
    _v.requirements,
    _v.external_url,
)


def visitor_zone(name: str) -> ZoneInfo:
    if not isinstance(name, str) or not 0 < len(name) <= 255:
        raise InvalidCatalogQuery("Укажите часовой пояс посетителя.")
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError, OSError):
        raise InvalidCatalogQuery("Укажите часовой пояс посетителя.") from None


def _check_selection(values: tuple[int, ...]) -> None:
    if (
        not isinstance(values, (tuple, list))
        or len(values) > 100
        or any(
            not is_id(value, maximum=MAX_CLASSIFICATION_FILTER_ID) for value in values
        )
    ):
        raise InvalidCatalogQuery("Укажите допустимые значения фильтра.")


def _check_price(price: Decimal) -> None:
    if (
        not isinstance(price, Decimal)
        or not price.is_finite()
        or not 0 <= price <= _max_price
    ):
        raise InvalidCatalogQuery("Укажите допустимую цену в рублях.")
    with localcontext(Context(prec=12)):
        if price != price.quantize(Decimal("0.01")):
            raise InvalidCatalogQuery("Укажите цену с точностью до копейки.")


def validate_filters(filters: CatalogFilters) -> None:
    if not isinstance(filters, CatalogFilters):
        raise InvalidCatalogQuery("Укажите допустимые фильтры каталога.")
    query = filters.search
    if not isinstance(query, str) or len(query) > 256 or "\0" in query:
        raise InvalidCatalogQuery("Проверьте длину и символы поискового запроса.")
    try:
        query.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidCatalogQuery("Проверьте символы поискового запроса.") from None
    _check_selection(filters.direction_ids)
    _check_selection(filters.level_ids)
    if filters.format not in (None, "online", "offline"):
        raise InvalidCatalogQuery("Укажите допустимый формат курса.")
    if filters.city_id is not None and not is_id(filters.city_id):
        raise InvalidCatalogQuery("Укажите допустимый идентификатор города.")

    dates = filters.date_from, filters.date_to
    if any(value is not None and type(value) is not date for value in dates):
        raise InvalidCatalogQuery("Укажите даты начала и окончания фильтра.")
    if all(value is not None for value in dates) and dates[0] > dates[1]:
        raise InvalidCatalogQuery("Конец интервала не может быть раньше начала.")
    prices = filters.min_price_rub, filters.max_price_rub
    for value in prices:
        if value is not None:
            _check_price(value)
    if all(value is not None for value in prices) and prices[0] > prices[1]:
        raise InvalidCatalogQuery("Максимальная цена не может быть ниже минимальной.")


def _apply_filters(statement, filters: CatalogFilters):
    if filters.search.strip():
        query = sa.func.plainto_tsquery(_query_config, filters.search)
        statement = statement.where(_v.search_document.bool_op("@@")(query))
    if filters.direction_ids:
        statement = statement.where(
            sa.select(1)
            .where(
                VersionDirection.version_id == _v.version_id,
                VersionDirection.direction_id.in_(filters.direction_ids),
            )
            .exists()
        )
    if filters.level_ids:
        statement = statement.where(
            sa.select(1)
            .where(
                VersionLevel.version_id == _v.version_id,
                VersionLevel.level_id.in_(filters.level_ids),
            )
            .exists()
        )
    if filters.city_id is not None:
        statement = statement.where(
            sa.select(1).where(City.id == filters.city_id).exists(),
            sa.or_(_v.city_id == filters.city_id, _v.format == "online"),
        )
    if filters.format is not None:
        statement = statement.where(_v.format == filters.format)
    for column, minimum in (
        (_v.local_start_date, filters.date_from),
        (_v.price_rub, filters.min_price_rub),
    ):
        if minimum is not None:
            statement = statement.where(column >= minimum)
    for column, maximum in (
        (_v.local_end_date, filters.date_to),
        (_v.price_rub, filters.max_price_rub),
    ):
        if maximum is not None:
            statement = statement.where(column <= maximum)
    return statement


def _summary_fields(row: Row, zone: ZoneInfo) -> dict:
    # Decode UTC wall timestamps so the connection TimeZone cannot push a
    # representable instant outside the range of Python's datetime first.
    starts_at = row.starts_at_utc.replace(tzinfo=timezone.utc)
    ends_at = row.ends_at_utc.replace(tzinfo=timezone.utc)
    try:
        starts_at, ends_at = starts_at.astimezone(zone), ends_at.astimezone(zone)
    except OverflowError:
        # Keep both moments in UTC if either local representation would overflow.
        pass
    return {
        "course_id": row.course_id,
        "title": row.title,
        "levels": tuple(row.levels),
        "price_rub": row.price_rub,
        "starts_at": starts_at,
        "ends_at": ends_at,
        "source_tzid": row.source_tzid,
        "format": row.format,
        "city": None
        if row.city_id is None
        else CatalogCity(row.city_id, row.city_name),
    }


def _cursor_time(cursor: CatalogCursor) -> datetime:
    if (
        not isinstance(cursor, CatalogCursor)
        or not is_id(cursor.course_id)
        or not isinstance(cursor.starts_at, datetime)
        or cursor.starts_at.utcoffset() is None
    ):
        raise InvalidCatalogQuery("Некорректный курсор каталога.")
    try:
        return cursor.starts_at.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise InvalidCatalogQuery("Некорректный курсор каталога.") from None


def list_courses(
    connection: Connection,
    *,
    filters: CatalogFilters = CatalogFilters(),
    page_size: int = 20,
    after: CatalogCursor | None = None,
    visitor_tzid: str = "UTC",
) -> CatalogPage:
    """Read one page, using a cursor from the same filter set for continuation."""
    if type(page_size) is not int or not 1 <= page_size <= 100:
        raise InvalidCatalogQuery("Размер страницы должен быть от 1 до 100.")
    zone = visitor_zone(visitor_tzid)
    validate_filters(filters)
    statement = _apply_filters(sa.select(*_summary_columns), filters)
    if after is not None:
        statement = statement.where(
            sa.tuple_(_v.starts_at, _v.course_id)
            > sa.tuple_(
                sa.literal(_cursor_time(after), type_=sa.DateTime(timezone=True)),
                sa.literal(after.course_id, type_=sa.BigInteger),
            )
        )
    statement = statement.order_by(_v.starts_at, _v.course_id).limit(page_size + 1)
    try:
        rows = connection.execute(statement).all()
    except SQLAlchemyError as error:
        raise CatalogUnavailable(error) from None

    visible_rows = rows[:page_size]
    next_cursor = None
    if len(rows) > page_size:
        last = visible_rows[-1]
        next_cursor = CatalogCursor(
            last.starts_at_utc.replace(tzinfo=timezone.utc), last.course_id
        )
    return CatalogPage(
        tuple(CourseSummary(**_summary_fields(row, zone)) for row in visible_rows),
        next_cursor,
    )


def get_course(
    connection: Connection,
    course_id: int,
    *,
    visitor_tzid: str = "UTC",
) -> PublicCourse | None:
    """Read the public card by its stable course ID."""
    if not is_id(course_id):
        raise InvalidCatalogQuery("Укажите допустимый идентификатор курса.")
    zone = visitor_zone(visitor_tzid)
    statement = sa.select(*_card_columns).where(_v.course_id == course_id)
    try:
        row = connection.execute(statement).one_or_none()
    except SQLAlchemyError as error:
        raise CatalogUnavailable(error) from None
    if row is None:
        return None
    return PublicCourse(
        **_summary_fields(row, zone),
        directions=tuple(row.directions),
        theory_program=row.theory_program,
        practice_program=row.practice_program,
        lecturer=row.lecturer,
        requirements=row.requirements,
        external_url=row.external_url,
    )


def list_filter_options(connection: Connection) -> CatalogFilterOptions:
    """Read the filter dictionaries in stable ID order from PostgreSQL."""
    directions = connection.execute(
        sa.select(Direction.id, Direction.name).order_by(Direction.id)
    )
    levels = connection.execute(sa.select(Level.id, Level.name).order_by(Level.id))
    cities = connection.execute(
        sa.select(City.id, City.name, City.tzid).order_by(City.id)
    )
    return CatalogFilterOptions(
        directions=tuple(CatalogReferenceValue(*row) for row in directions),
        levels=tuple(CatalogReferenceValue(*row) for row in levels),
        cities=tuple(FilterCity(*row) for row in cities),
    )
