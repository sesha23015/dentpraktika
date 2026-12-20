from dataclasses import fields, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import unittest
from uuid import uuid4
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext

from dentcourse import access, catalog, courses
from dentcourse.course_data import CourseData, InvalidCourseInput
from dentcourse.db import create_db_engine
from dentcourse.models import Account, Base, City, CourseVersion


BACKEND = Path(__file__).resolve().parents[1]
PASSWORD = "synthetic-catalog-test-passphrase"
COMPLETE = CourseData(
    title="Вымышленное занятие",
    theory_program="Теоретическая программа",
    lecturer="Вымышленный лектор",
    requirements="Базовые знания",
    format="online",
    starts_at=datetime(2090, 5, 3, 10),
    ends_at=datetime(2090, 5, 3, 18),
    price_rub=Decimal("1500.01"),
    external_url="https://example.invalid/course?from=catalog",
    direction_ids=(1,),
    level_ids=(1,),
)


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_db_engine()
        cls.addClassCleanup(cls.engine.dispose)
        cls.alembic = Config(BACKEND / "alembic.ini")
        command.upgrade(cls.alembic, "head")

    def setUp(self):
        self.marker = "vym" + uuid4().hex
        self.login = f"{self.marker}-teacher"
        with self.engine.begin() as connection:
            admin_login = f"{self.marker}-admin"
            access.create_admin(connection, admin_login, PASSWORD)
            self.admin = access.sign_in(connection, admin_login, PASSWORD)
            self.owner = access.create_organizer(
                connection,
                admin_token=self.admin,
                name="Вымышленный учебный центр",
                kind="training_center",
                login=self.login,
                password=PASSWORD,
            )
            self.token = access.sign_in(connection, self.login, PASSWORD)

    def call(self, operation, token, **kwargs):
        with self.engine.begin() as connection:
            return operation(connection, token, **kwargs)

    @staticmethod
    def course_arg(resource):
        status = resource.status if isinstance(resource, courses.Draft) else resource
        return {"course_id": status.course_id, "expected_revision": status.revision}

    def add(self, *, publish=True, **changes):
        data = replace(COMPLETE, **changes)
        data = replace(data, theory_program=f"{self.marker} {data.theory_program}")
        with self.engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
            draft = courses.create_course(connection, self.token)
            saved = courses.save_draft(
                connection, self.token, **self.course_arg(draft), data=data
            )
            if publish:
                return courses.publish_course(
                    connection, self.token, **self.course_arg(saved)
                )
            return saved.status

    def public(self, course, **options):
        with self.engine.connect() as connection:
            return catalog.get_course(
                connection, self.course_arg(course)["course_id"], **options
            )

    def result(self, search="", *, connection=None, **filters):
        options = catalog.CatalogFilters(search=f"{self.marker} {search}", **filters)
        if connection is not None:
            return catalog.list_courses(connection, filters=options)
        with self.engine.connect() as own:
            return catalog.list_courses(own, filters=options)

    def ids(self, search="", **filters):
        return {card.course_id for card in self.result(search, **filters).items}

    def assert_hidden(self, course, **options):
        self.assertIsNone(self.public(course, **options))
        self.assertNotIn(course.course_id, self.ids())

    def test_anonymous_journey_and_private_snapshots(self):
        draft = self.add(publish=False, title="Лечение корневых каналов")
        self.assert_hidden(draft)
        published = self.call(
            courses.publish_course, self.token, **self.course_arg(draft)
        )
        self.assertEqual(self.ids("лечение каналов"), {published.course_id})
        card = self.public(published)
        self.assertEqual(card.course_id, draft.course_id)
        self.assertEqual(card.external_url, COMPLETE.external_url)
        self.assertIsNone(card.practice_program)
        self.assertEqual(card.price_rub, Decimal("1500.01"))

        changes = replace(COMPLETE, title="Редкий черновой текст", theory_program=None)
        saved = self.call(
            courses.save_draft, self.token, **self.course_arg(published), data=changes
        )
        self.assertFalse(self.ids("черновой"))
        self.assertEqual(self.public(saved), card)
        with self.assertRaises(InvalidCourseInput):
            self.call(courses.publish_course, self.token, **self.course_arg(saved))
        self.assertEqual(self.public(saved), card)
        self.assertEqual(self.ids("лечение каналов"), {published.course_id})

        blocked = self.call(courses.block_course, self.admin, **self.course_arg(saved))
        self.assert_hidden(blocked)
        with self.assertRaises(courses.PublicationBlocked):
            self.call(courses.publish_course, self.token, **self.course_arg(blocked))
        permitted = self.call(
            courses.permit_publication, self.admin, **self.course_arg(blocked)
        )
        self.assert_hidden(permitted)
        changed = self.call(
            courses.save_draft,
            self.token,
            **self.course_arg(permitted),
            data=replace(
                COMPLETE,
                title="Обновлённая карточка",
                theory_program=f"{self.marker} Новая программа",
            ),
        )
        again = self.call(
            courses.publish_course, self.token, **self.course_arg(changed)
        )
        self.assertEqual(self.public(again).title, "Обновлённая карточка")
        self.assertEqual(self.ids("обновлённая"), {published.course_id})
        self.assertFalse(self.ids("лечение каналов"))
        hidden = self.call(
            courses.unpublish_course, self.token, **self.course_arg(again)
        )
        self.assert_hidden(hidden)

    def test_disabled_owner_and_restore_do_not_expose_catalog_entries(self):
        published = self.add()
        self.assertEqual(self.ids(), {published.course_id})
        # Model data left published by an older client while the owner was disabled.
        with self.engine.begin() as connection:
            connection.execute(
                sa.update(Account)
                .where(Account.id == self.owner.account_id)
                .values(enabled=False)
            )
        self.assert_hidden(published)
        with self.engine.begin() as connection:
            access.set_organizer_enabled(
                connection,
                admin_token=self.admin,
                account_id=self.owner.account_id,
                enabled=True,
            )
            self.token = access.sign_in(connection, self.login, PASSWORD)
        self.assert_hidden(published)
        current = self.call(
            courses.get_draft, self.token, course_id=published.course_id
        )
        republished = self.call(
            courses.publish_course, self.token, **self.course_arg(current)
        )
        self.assertIsNotNone(self.public(republished))
        with self.engine.begin() as connection:
            access.set_organizer_enabled(
                connection,
                admin_token=self.admin,
                account_id=self.owner.account_id,
                enabled=False,
            )
        self.assert_hidden(republished)

    def test_russian_plain_search_across_snapshot_title_and_program(self):
        grouped = self.add(title="Лечение корневых каналов")
        split = self.add(title="Лечение", practice_program="Диагностика каналов")
        stems = self.add(
            title="Основы имплантации", theory_program="Подготовка и введение"
        )
        self.assertEqual(
            self.ids("лечение каналов"), {grouped.course_id, split.course_id}
        )
        self.assertEqual(
            self.ids("каналы лечение"), {grouped.course_id, split.course_id}
        )
        self.assertEqual(
            self.ids('"каналы лечение"'), {grouped.course_id, split.course_id}
        )
        self.assertEqual(self.ids("имплантация"), {stems.course_id})
        self.assertEqual(self.ids("имплантация и"), {stems.course_id})
        self.assertEqual(self.ids("и"), {stems.course_id})
        self.assertFalse(self.ids("имплантация но"))
        self.assertFalse(self.ids("лечение отсутствующее"))
        self.assertFalse(self.ids("лечение | отсутствующее"))
        self.assertFalse(self.ids("лечение OR отсутствующее"))
        self.assertFalse(self.ids("лечение -отсутствующее"))
        self.assertFalse(self.ids("лечение'; SELECT чужой_запрос"))
        with self.engine.connect() as connection:
            english_stop_word = connection.scalar(
                sa.text("SELECT numnode(plainto_tsquery('catalog_russian', 'and'))")
            )
        self.assertEqual(english_stop_word, 1)

    def test_combined_filters_and_display_timezone(self):
        with self.engine.begin() as connection:
            city_a, city_b = connection.scalars(
                sa.insert(City).returning(City.id),
                [
                    {
                        "name": "Вымышленный А",
                        "region": "Вымышленный регион",
                        "tzid": "Europe/Moscow",
                    },
                    {
                        "name": "Вымышленный Б",
                        "region": "Вымышленный регион",
                        "tzid": "Europe/Moscow",
                    },
                ],
            ).all()
        offline = self.add(
            format="offline", city_id=city_a, direction_ids=(1, 2), level_ids=(1, 2)
        )
        online = self.add(
            direction_ids=(2,),
            level_ids=(2,),
            price_rub=Decimal("0"),
            starts_at=datetime(2090, 5, 3, 0, 30),
            ends_at=datetime(2090, 5, 3, 1),
        )
        self.add(format="offline", city_id=city_b)
        self.add(starts_at=datetime(2090, 5, 2, 23), ends_at=datetime(2090, 5, 3, 1))
        self.add(starts_at=datetime(2090, 5, 3, 23), ends_at=datetime(2090, 5, 4, 1))
        self.add(direction_ids=(3,), level_ids=(2,))
        expensive = self.add(price_rub=Decimal("1500.02"))
        filters = {
            "city_id": city_a,
            "date_from": date(2090, 5, 3),
            "date_to": date(2090, 5, 3),
            "direction_ids": (1, 2),
            "level_ids": (1, 2),
        }
        priced = filters | {
            "min_price_rub": Decimal("0"),
            "max_price_rub": Decimal("1500.01"),
        }
        self.assertEqual(self.ids(**priced), {offline.course_id, online.course_id})
        self.assertEqual(
            self.ids(**(priced | {"format": "offline"})), {offline.course_id}
        )
        self.assertEqual(
            self.ids(**(priced | {"format": "online"})), {online.course_id}
        )
        self.assertEqual(
            self.ids(**(priced | {"max_price_rub": Decimal("0")})), {online.course_id}
        )
        self.assertEqual(
            self.ids(**(priced | {"level_ids": (2,)})),
            {offline.course_id, online.course_id},
        )
        self.assertEqual(
            self.ids(**(priced | {"direction_ids": (1,), "level_ids": (2,)})),
            {offline.course_id},
        )
        self.assertEqual(
            self.ids(**(priced | {"direction_ids": (2,), "level_ids": (1,)})),
            {offline.course_id},
        )
        self.assertNotIn(expensive.course_id, self.ids(**priced))
        self.assertFalse(self.ids(**(priced | {"city_id": 10**9})))

        with self.engine.begin() as connection:
            connection.execute(
                sa.text("SELECT set_config('TimeZone', 'Pacific/Auckland', true)")
            )
            options = catalog.CatalogFilters(search=self.marker, **priced)
            for visitor, expected_day in (
                ("Pacific/Honolulu", 2),
                ("Pacific/Auckland", 3),
            ):
                list_ = catalog.list_courses(
                    connection, filters=options, visitor_tzid=visitor
                ).items
                self.assertEqual(len(list_), 2)
                self.assertEqual(
                    {row.course_id for row in list_},
                    {offline.course_id, online.course_id},
                )
                card = catalog.get_course(
                    connection, online.course_id, visitor_tzid=visitor
                )
                self.assertEqual(card.starts_at.day, expected_day)
                self.assertIsNotNone(card.starts_at.utcoffset())
                self.assertIsNone(card.city)
            self.assertEqual(
                catalog.get_course(connection, offline.course_id).city,
                catalog.CatalogCity(city_a, "Вымышленный А"),
            )

    def test_visibility_boundary_in_local_time_and_across_an_offset_change(self):
        cases = (
            (
                "Europe/Moscow",
                date(2024, 4, 6),
                datetime(2024, 4, 6, 21, tzinfo=timezone.utc),
                (),
            ),
            (
                "Pacific/Honolulu",
                date(2024, 4, 6),
                datetime(2024, 4, 7, 10, tzinfo=timezone.utc),
                (),
            ),
            (
                "America/Santiago",
                date(2024, 4, 6),
                datetime(2024, 4, 7, 4, tzinfo=timezone.utc),
                (),
            ),
            # CET is an IANA name as well as a PostgreSQL abbreviation.
            (
                "CET",
                date(1916, 4, 30),
                datetime(1916, 4, 30, 22, tzinfo=timezone.utc),
                (),
            ),
            # The same local midnight occurs again an hour later.
            (
                "Atlantic/Azores",
                date(2027, 10, 30),
                datetime(2027, 10, 31, 0, tzinfo=timezone.utc),
                (datetime(2027, 10, 31, 1, tzinfo=timezone.utc),),
            ),
            # From 23:29:59 straight to 00:30. Resolving the missing midnight with
            # the old offset would hide this course half an hour too late.
            (
                "America/Toronto",
                date(1919, 3, 30),
                datetime(1919, 3, 31, 4, 30, tzinfo=timezone.utc),
                (),
            ),
            # The day begins, then the wall clock moves back to the preceding date.
            (
                "America/Goose_Bay",
                date(1987, 10, 24),
                datetime(1987, 10, 25, 3, tzinfo=timezone.utc),
                (datetime(1987, 10, 25, 3, 30, tzinfo=timezone.utc),),
            ),
        )
        cards = [
            self.add(
                tzid=zone,
                starts_at=datetime(day.year, day.month, day.day, 14),
                ends_at=datetime(day.year, day.month, day.day, 18),
            )
            for zone, day, _, _ in cases
        ]
        tick = timedelta(microseconds=1)
        for (zone, _, cutoff, extra), course in zip(cases, cards, strict=True):
            with self.subTest(zone=zone):
                instants = (
                    (cutoff - tick, True),
                    (cutoff, False),
                    (cutoff + tick, False),
                )
                with (
                    self.engine.connect() as connection,
                    connection.begin() as transaction,
                ):
                    try:
                        for db_zone, visitor in (
                            ("UTC", "Asia/Tokyo"),
                            ("Pacific/Auckland", "America/Santiago"),
                        ):
                            connection.execute(
                                sa.text("SELECT set_config('TimeZone', :zone, true)"),
                                {"zone": db_zone},
                            )
                            for instant, visible in (
                                *instants,
                                *((item, False) for item in extra),
                            ):
                                # Only a migration-owner test connection can override the function.
                                fixed = str(
                                    sa.literal(
                                        instant, type_=sa.DateTime(timezone=True)
                                    ).compile(
                                        dialect=connection.dialect,
                                        compile_kwargs={"literal_binds": True},
                                    )
                                )
                                connection.exec_driver_sql(
                                    "CREATE OR REPLACE FUNCTION catalog_statement_time() RETURNS timestamptz "
                                    f"LANGUAGE sql STABLE PARALLEL SAFE RETURN {fixed}::timestamptz"
                                )
                                page = catalog.list_courses(
                                    connection,
                                    filters=catalog.CatalogFilters(search=self.marker),
                                    visitor_tzid=visitor,
                                )
                                card = catalog.get_course(
                                    connection, course.course_id, visitor_tzid=visitor
                                )
                                self.assertEqual(
                                    course.course_id
                                    in {item.course_id for item in page.items},
                                    visible,
                                )
                                self.assertEqual(card is not None, visible)
                                if visible:
                                    self.assertLess(card.ends_at, instant)
                                    if zone == "America/Santiago":
                                        self.assertEqual(
                                            card.ends_at.astimezone(
                                                ZoneInfo(zone)
                                            ).utcoffset(),
                                            timedelta(hours=-3),
                                        )
                    finally:
                        transaction.rollback()
        self.assert_hidden(cards[0])

    def test_extreme_instants_use_utc_fallback_and_preserve_cursor_order(self):
        minimum = datetime.min.replace(tzinfo=timezone.utc)
        maximum = datetime.max.replace(tzinfo=timezone.utc)
        ordinary = self.add(tzid="UTC")
        late = self.add(tzid="UTC", starts_at=datetime(2090, 5, 3, 9), ends_at=maximum)
        early = self.add(tzid="UTC", starts_at=minimum)
        options = catalog.CatalogFilters(search=self.marker)
        for db_zone in ("UTC", "Pacific/Kiritimati"):
            with self.subTest(db_zone=db_zone), self.engine.begin() as connection:
                connection.execute(
                    sa.text("SELECT set_config('TimeZone', :zone, true)"),
                    {"zone": db_zone},
                )
                positive_offset = "Pacific/Kiritimati"
                first = catalog.list_courses(
                    connection,
                    filters=options,
                    page_size=1,
                    visitor_tzid=positive_offset,
                )
                self.assertEqual(first.items[0].course_id, early.course_id)
                self.assertEqual(
                    first.next_cursor, catalog.CatalogCursor(minimum, early.course_id)
                )
                second = catalog.list_courses(
                    connection,
                    filters=options,
                    page_size=1,
                    after=first.next_cursor,
                    visitor_tzid=positive_offset,
                )
                self.assertEqual(second.items[0].course_id, late.course_id)
                self.assertEqual(second.items[0].ends_at, maximum)
                self.assertIs(second.items[0].ends_at.tzinfo, timezone.utc)
                self.assertEqual(
                    second.next_cursor.starts_at,
                    datetime(2090, 5, 3, 9, tzinfo=timezone.utc),
                )
                third = catalog.list_courses(
                    connection,
                    filters=options,
                    page_size=1,
                    after=second.next_cursor,
                    visitor_tzid=positive_offset,
                )
                self.assertEqual(third.items[0].course_id, ordinary.course_id)
                self.assertEqual(
                    third.items[0].ends_at.tzinfo, ZoneInfo(positive_offset)
                )
                self.assertIsNone(third.next_cursor)
                self.assertEqual(
                    catalog.get_course(
                        connection, late.course_id, visitor_tzid=positive_offset
                    ).ends_at,
                    maximum,
                )
                lower = catalog.get_course(
                    connection, early.course_id, visitor_tzid="Etc/GMT+10"
                )
                self.assertEqual(lower.starts_at, minimum)
                self.assertIs(lower.starts_at.tzinfo, timezone.utc)

    def test_postgresql_only_snapshot_range_is_excluded_without_changing_the_row(self):
        ordinary = self.add()
        outside = self.add(tzid="Pacific/Kiritimati")
        with self.engine.begin() as connection:
            connection.execute(
                sa.text("""
                UPDATE course_versions SET ends_at = '294276-12-31 23:59:59.999999+00'::timestamptz
                WHERE course_id = :id AND kind = 'snapshot'
            """),
                {"id": outside.course_id},
            )
        self.assert_hidden(outside)
        self.assertEqual(self.ids(date_to=date.max), {ordinary.course_id})
        with self.engine.connect() as connection:
            connection.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
            self.assertEqual(
                connection.scalar(
                    sa.text("""
                SELECT ends_at::text FROM course_versions WHERE course_id = :id AND kind = 'snapshot'
            """),
                    {"id": outside.course_id},
                ),
                "294276-12-31 23:59:59.999999+00",
            )

    def test_keyset_projection_and_single_queries(self):
        first = self.add(title="Первый")
        second = self.add(title="Второй", direction_ids=(1, 2), level_ids=(1, 2))
        third = self.add(title="Третий", starts_at=datetime(2090, 5, 3, 9))
        seen = []

        def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
            seen.append(statement)

        options = catalog.CatalogFilters(search=self.marker)
        with self.engine.connect() as connection:
            sa.event.listen(connection, "before_cursor_execute", capture)
            pages = []
            after = None
            for i in range(3):
                page = catalog.list_courses(
                    connection,
                    filters=options,
                    after=after,
                    page_size=1,
                    visitor_tzid="Asia/Tokyo" if i == 0 else "Pacific/Honolulu",
                )
                self.assertEqual(len(page.items), 1)
                pages.append(page.items[0])
                after = page.next_cursor
            self.assertIsNone(after)
            self.assertEqual(len(seen), 3)
            self.assertTrue(
                all("FROM public_courses" in statement for statement in seen)
            )
            for forbidden in (
                "theory_program",
                "practice_program",
                "lecturer",
                "password_hash",
                "external_url",
            ):
                self.assertTrue(all(forbidden not in statement for statement in seen))
            card = catalog.get_course(connection, second.course_id)
        self.assertEqual(len(seen), 4)
        self.assertEqual(
            [item.course_id for item in pages],
            [third.course_id, first.course_id, second.course_id],
        )
        self.assertEqual(card.levels, ("Базовый", "Продвинутый"))
        self.assertEqual(
            card.directions,
            ("Терапевтическая и реставрационная стоматология", "Эндодонтия"),
        )
        self.assertNotIn("practice_program", {field.name for field in fields(pages[0])})
        self.assertNotIn("password_hash", {field.name for field in fields(card)})

    def test_invalid_filters_empty_results_and_storage_failure_are_distinct(self):
        options = catalog.CatalogFilters(search=self.marker)
        with self.engine.begin() as connection:
            self.assertEqual(
                catalog.list_courses(connection, filters=options),
                catalog.CatalogPage((), None),
            )
            self.assertIsNone(catalog.get_course(connection, 10**12))
            for changes in (
                {"search": "x" * 257},
                {"search": "x\0y"},
                {"direction_ids": (True,)},
                {"level_ids": tuple(range(1, 102))},
                {"city_id": -1},
                {"format": "other"},
                {"date_from": date(2090, 5, 3), "date_to": date(2090, 5, 2)},
                {"date_to": datetime(2090, 5, 3)},
                {"max_price_rub": Decimal("NaN")},
                {"min_price_rub": Decimal("-1")},
                {"min_price_rub": Decimal("0.001")},
            ):
                with (
                    self.subTest(changes=changes),
                    self.assertRaises(catalog.InvalidCatalogQuery),
                ):
                    catalog.list_courses(
                        connection, filters=replace(options, **changes)
                    )
            for kwargs in (
                {"page_size": 0},
                {"page_size": 101},
                {"visitor_tzid": "Wrong/Zone"},
                {"after": catalog.CatalogCursor(datetime(2090, 5, 3), 1)},
            ):
                with self.assertRaises(catalog.InvalidCatalogQuery):
                    catalog.list_courses(connection, **kwargs)
        with self.engine.connect() as connection, connection.begin() as transaction:
            try:
                connection.exec_driver_sql("DROP VIEW public_courses")
                for operation in (
                    lambda: catalog.list_courses(connection),
                    lambda: catalog.get_course(connection, 1),
                ):
                    with (
                        self.assertRaises(catalog.CatalogUnavailable) as error,
                        connection.begin_nested(),
                    ):
                        operation()
                    self.assertEqual(
                        str(error.exception), "Каталог временно недоступен."
                    )
            finally:
                transaction.rollback()

    def test_db03_upgrade_downgrade_and_repeat_preserve_0001_rows(self):
        def rows():
            with self.engine.connect() as connection:
                return [
                    connection.execute(
                        table.select().order_by(*table.primary_key)
                    ).all()
                    for table in tables
                ]

        command.downgrade(self.alembic, "0001")
        try:
            # Compare the same baseline columns after newer migrations add fields.
            historical = sa.MetaData()
            with self.engine.connect() as connection:
                tables = [sa.Table(table.name, historical, autoload_with=connection)
                          for table in Base.metadata.sorted_tables]
            published = self.add(title="Опубликованная карточка")
            closed = self.add(title="Закрытая карточка")
            self.call(courses.block_course, self.admin, **self.course_arg(closed))
            draft = self.add(publish=False, title="Рабочая карточка")
            unknown_zone = self.add(title="Снимок со старым часовым поясом")
            with self.engine.begin() as connection:
                connection.execute(
                    sa.update(CourseVersion)
                    .where(
                        CourseVersion.course_id == unknown_zone.course_id,
                        CourseVersion.kind == "snapshot",
                    )
                    .values(tzid="Unknown/Zone")
                )
            before = rows()
            command.upgrade(self.alembic, "0002")
            command.upgrade(self.alembic, "0002")
            self.assertTrue(
                rows() == before, "First or repeated upgrade changed subject data"
            )
            with self.engine.connect() as connection:
                self.assertEqual(
                    MigrationContext.configure(connection).get_current_revision(),
                    "0002",
                )
            self.assertEqual(self.ids(), {published.course_id})
            self.assert_hidden(closed)
            self.assert_hidden(draft)
            self.assert_hidden(unknown_zone)
            self.assertEqual(
                self.ids(date_from=date(2090, 5, 3), date_to=date(2090, 5, 3)),
                {published.course_id},
            )

            command.downgrade(self.alembic, "0001")
            self.assertTrue(rows() == before, "Downgrade changed subject data")
            with self.engine.connect() as connection:
                self.assertEqual(
                    MigrationContext.configure(connection).get_current_revision(),
                    "0001",
                )
                self.assertNotIn(
                    "public_courses", sa.inspect(connection).get_view_names()
                )
                self.assertFalse(
                    connection.scalar(
                        sa.text(
                            "SELECT EXISTS (SELECT FROM pg_ts_config WHERE cfgname = 'catalog_russian')"
                        )
                    )
                )
            command.upgrade(self.alembic, "head")
            self.assertTrue(rows() == before, "Re-upgrade changed subject data")
            self.assertEqual(self.ids(), {published.course_id})
            self.assertIsNone(self.public(unknown_zone))
            self.assertEqual(self.ids(date_to=date(2090, 5, 3)), {published.course_id})
        finally:
            command.upgrade(self.alembic, "head")
        command.check(self.alembic)
