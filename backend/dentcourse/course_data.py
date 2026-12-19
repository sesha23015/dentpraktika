"""Input and validation shared by draft saving and snapshot creation."""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Context, Decimal, localcontext
from ipaddress import IPv6Address
import re
from unicodedata import category
from urllib.parse import unquote_to_bytes, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import idna
from sqlalchemy import select, text
from sqlalchemy.engine import Connection

from dentcourse.models import City, Direction, Level


class InvalidCourseInput(ValueError):
    """A card field cannot be saved or published as supplied."""


@dataclass(frozen=True)
class CourseData:
    """A full draft edit. Naive times are local; aware times specify instants.

    Use an explicit offset or UTC to choose an occurrence of an ambiguous
    local time. The read representation uses absolute UTC times.
    """

    title: str | None = None
    theory_program: str | None = None
    practice_program: str | None = None
    lecturer: str | None = None
    requirements: str | None = None
    format: str | None = None
    city_id: int | None = None
    tzid: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    price_rub: Decimal | None = None
    external_url: str | None = None
    direction_ids: tuple[int, ...] = ()
    level_ids: tuple[int, ...] = ()


version_fields = (
    "title",
    "theory_program",
    "practice_program",
    "lecturer",
    "requirements",
    "format",
    "city_id",
    "tzid",
    "starts_at",
    "ends_at",
    "price_rub",
    "external_url",
)
_text_fields = (
    "title",
    "theory_program",
    "practice_program",
    "lecturer",
    "requirements",
)
_max_text_bytes = 64 * 1024
_max_price = Decimal("9999999999.99")
_kopeck = Decimal("0.01")
_host_label = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
_ipv4_hex_part = re.compile(r"0x[0-9a-f]*", re.IGNORECASE)
_bad_percent_escape = re.compile(r"%(?![0-9a-fA-F]{2})")
_ipv6_authority = re.compile(r"\[[^\[\]]+\](?::[0-9]+)?")


def is_id(value: object, *, maximum: int = 2**63 - 1) -> bool:
    return type(value) is int and 0 < value <= maximum


def _valid_text(value: object) -> bool:
    if not isinstance(value, str) or "\0" in value:
        return False
    try:
        return len(value.encode("utf-8")) <= _max_text_bytes
    except UnicodeEncodeError:
        return False


def _ipv4_part(label: str) -> int | None:
    if _ipv4_hex_part.fullmatch(label):
        return int(label[2:] or "0", 16)
    if not label.isdecimal():
        return None
    try:
        return int(label, 8 if label.startswith("0") else 10)
    except ValueError:
        return None


def _valid_domain_or_ipv4(hostname: str) -> bool:
    labels = hostname.split(".")
    if len(hostname) > 253 or not all(_host_label.fullmatch(label) for label in labels):
        return False

    # Browsers read domains that end in a number as IPv4, including hex and octal forms.
    last = labels[-1]
    if not last.isdecimal() and not _ipv4_hex_part.fullmatch(last):
        return True
    if len(labels) > 4:
        return False
    for label in labels[:-1]:
        number = _ipv4_part(label)
        if number is None or number > 255:
            return False
    final = _ipv4_part(last)
    return final is not None and final < 256 ** (5 - len(labels))


def _valid_external_url(value: str) -> bool:
    if any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 or char == "\\"
        for char in value
    ) or _bad_percent_escape.search(value):
        return False
    try:
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or not url.hostname or "@" in url.netloc:
            return False
        port = url.port
        if url.netloc.endswith(":") or port == 0:
            return False
        if url.netloc.startswith("["):
            if "%" in url.hostname or not _ipv6_authority.fullmatch(url.netloc):
                return False
            IPv6Address(url.hostname)
            return True
        unicode_host = unquote_to_bytes(url.hostname).decode("utf-8")
        # Let IDNA check contextual joiners. Other invisible format controls
        # can disappear during mapping, changing the host supplied by the user.
        if any(
            category(char) == "Cf" and char not in {"\u200c", "\u200d"}
            for char in unicode_host
        ):
            return False
        hostname = (
            idna.encode(unicode_host, uts46=True, std3_rules=True, transitional=False)
            .decode("ascii")
            .removesuffix(".")
        )
    except (ValueError, UnicodeError):
        return False
    return _valid_domain_or_ipv4(hostname)


def _price(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    if (
        not isinstance(value, Decimal)
        or not value.is_finite()
        or not 0 <= value <= _max_price
    ):
        raise InvalidCourseInput("Укажите допустимую цену в рублях.")
    with localcontext(Context(prec=12)):
        kopecks = value.quantize(_kopeck)
    if kopecks != value:
        raise InvalidCourseInput("Цена должна быть указана с точностью до копейки.")
    return kopecks


def _zone(connection: Connection, tzid: str | None) -> ZoneInfo | None:
    if tzid is None:
        return None
    if (
        not _valid_text(tzid)
        or tzid in {"localtime", "posixrules"}
        or tzid.startswith(("posix/", "right/"))
    ):
        raise InvalidCourseInput("Укажите именованный часовой пояс IANA.")
    try:
        zone = ZoneInfo(tzid)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise InvalidCourseInput("Укажите именованный часовой пояс IANA.") from None
    if not connection.scalar(
        text("SELECT EXISTS (SELECT FROM pg_timezone_names WHERE name = :tzid)"),
        {"tzid": tzid},
    ):
        raise InvalidCourseInput("Этот часовой пояс недоступен в базе данных.")
    return zone


def _absolute_time(value: datetime | None, zone: ZoneInfo | None) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise InvalidCourseInput("Укажите дату и время.")
    try:
        wall_time = value.replace(tzinfo=None)
        if value.utcoffset() is not None:
            instant = value.astimezone(timezone.utc)
            if instant.astimezone(value.tzinfo).replace(tzinfo=None) == wall_time:
                return instant
            raise InvalidCourseInput("Указанного местного времени не существует.")
        if zone is None:
            raise InvalidCourseInput("Укажите часовой пояс для местного времени.")
        candidates = set()
        for fold in (0, 1):
            instant = wall_time.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
            if instant.astimezone(zone).replace(tzinfo=None) == wall_time:
                candidates.add(instant)
        if not candidates:
            raise InvalidCourseInput("Указанного местного времени не существует.")
        if len(candidates) > 1:
            raise InvalidCourseInput(
                "Уточните смещение неоднозначного местного времени."
            )
        return candidates.pop()
    except OverflowError:
        raise InvalidCourseInput("Дата выходит за допустимый диапазон.") from None


def _selection(
    connection: Connection, model, values: tuple[int, ...]
) -> tuple[int, ...]:
    if (
        not isinstance(values, (tuple, list))
        or len(values) > 32767
        or any(not is_id(value, maximum=32767) for value in values)
        or len(set(values)) != len(values)
    ):
        raise InvalidCourseInput("Укажите уникальные значения из справочника.")
    if values:
        known = connection.scalars(select(model.id).where(model.id.in_(values))).all()
        if len(known) != len(values):
            raise InvalidCourseInput("Выбрано неизвестное значение справочника.")
    return tuple(sorted(values))


def validate_course_data(
    connection: Connection,
    data: CourseData,
    *,
    for_publication: bool = False,
) -> CourseData:
    if not isinstance(data, CourseData):
        raise InvalidCourseInput("Укажите поля карточки.")
    for name in _text_fields:
        value = getattr(data, name)
        if value is not None and not _valid_text(value):
            raise InvalidCourseInput("Проверьте символы и объём текста карточки.")
    if data.format not in (None, "online", "offline"):
        raise InvalidCourseInput("Укажите допустимый формат курса.")

    tzid = None if data.tzid == "" else data.tzid
    if data.city_id is not None:
        if data.format == "online" or not is_id(data.city_id):
            raise InvalidCourseInput("Проверьте город и формат курса.")
        tzid = connection.scalar(select(City.tzid).where(City.id == data.city_id))
        if tzid is None:
            raise InvalidCourseInput("Выбран неизвестный город.")
    elif data.format == "offline":
        tzid = None
    elif data.format == "online" and tzid is None:
        tzid = "Europe/Moscow"

    zone = _zone(connection, tzid)
    start = _absolute_time(data.starts_at, zone)
    end = _absolute_time(data.ends_at, zone)
    if start is not None and end is not None and start > end:
        raise InvalidCourseInput("Окончание курса должно быть не раньше начала.")
    price = _price(data.price_rub)
    url = None if data.external_url == "" else data.external_url
    if url is not None and (not _valid_text(url) or not _valid_external_url(url)):
        raise InvalidCourseInput("Укажите корректную внешнюю ссылку HTTP или HTTPS.")

    directions = _selection(connection, Direction, data.direction_ids)
    levels = _selection(connection, Level, data.level_ids)
    if for_publication:
        if not data.theory_program or not data.theory_program.strip():
            raise InvalidCourseInput("Заполните теоретическую программу курса.")
        if (
            any(
                not value or not value.strip()
                for value in (data.title, data.lecturer, data.requirements)
            )
            or data.format is None
            or (data.format == "offline" and data.city_id is None)
            or zone is None
            or start is None
            or end is None
            or price is None
            or url is None
            or not directions
            or not levels
        ):
            raise InvalidCourseInput(
                "Заполните обязательные поля, направления и уровни курса."
            )

    return replace(
        data,
        external_url=url,
        tzid=tzid,
        starts_at=start,
        ends_at=end,
        price_rub=price,
        direction_ids=directions,
        level_ids=levels,
    )
