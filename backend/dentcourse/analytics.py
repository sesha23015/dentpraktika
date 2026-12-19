"""First-party analytics stored as daily counters."""

from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, Date, Text, cast, column, func, select, table
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection


AnalyticsEvent = Literal["search", "course_open", "organizer_click"]
EVENTS = ("search", "course_open", "organizer_click")
REPORT_DAYS = 30

_daily = table(
    "analytics_daily",
    column("day", Date),
    column("event", Text),
    column("total", BigInteger),
)


class EventBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: AnalyticsEvent


class AnalyticsTotals(BaseModel):
    search: int
    course_open: int
    organizer_click: int


def _utc_day():
    return cast(func.timezone("UTC", func.statement_timestamp()), Date)


def record_event(connection: Connection, event: AnalyticsEvent) -> None:
    statement = insert(_daily).values(day=_utc_day(), event=event, total=1)
    connection.execute(statement.on_conflict_do_update(
        index_elements=[_daily.c.day, _daily.c.event],
        set_={"total": _daily.c.total + 1},
    ))


def read_totals(connection: Connection) -> AnalyticsTotals:
    today = _utc_day()
    statement = (
        select(_daily.c.event, func.sum(_daily.c.total))
        .where(_daily.c.day.between(today - (REPORT_DAYS - 1), today))
        .group_by(_daily.c.event)
    )
    totals = dict.fromkeys(EVENTS, 0)
    totals.update(connection.execute(statement).tuples().all())
    return AnalyticsTotals.model_validate(totals)
