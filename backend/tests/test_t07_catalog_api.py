"""Public catalog behavior over real HTTP and isolated PostgreSQL."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

import sqlalchemy as sa

from dentcourse import access, courses
from dentcourse.course_data import CourseData
from dentcourse.db import create_db_engine
from dentcourse.http_models import MAX_HTTP_ID
from dentcourse.models import City
from test_t05_api import PostgreSQLHttpTests


BASE = "/api/v1"
COURSES = f"{BASE}/courses"
URL = "https://пример.invalid/курс?src=%D0%B0#Часть"
PERIOD_START = datetime.fromisoformat("2027-02-20T00:30:00.000001+03:00")
PERIOD_END = datetime.fromisoformat("2027-02-20T15:00:00+03:00")
SUMMARY_FIELDS = {
    "course_id",
    "title",
    "levels",
    "price_rub",
    "starts_at",
    "ends_at",
    "source_tzid",
    "display_tzid",
    "format",
    "city",
}
DETAIL_FIELDS = SUMMARY_FIELDS | {
    "directions",
    "theory_program",
    "practice_program",
    "lecturer",
    "requirements",
    "external_url",
}


class PublicCatalogHttpTests(PostgreSQLHttpTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with patch.dict("os.environ", {"DATABASE_URL": cls.dsn}):
            cls.engine = create_db_engine(check_pool_connections=True)
        cls.addClassCleanup(cls.engine.dispose)
        with cls.engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE test_catalog_clock (instant timestamptz NOT NULL)"
            )
            connection.exec_driver_sql("INSERT INTO test_catalog_clock VALUES (now())")
            connection.exec_driver_sql("""
                CREATE OR REPLACE FUNCTION catalog_statement_time()
                RETURNS timestamptz LANGUAGE sql STABLE PARALLEL SAFE
                RETURN (SELECT instant FROM test_catalog_clock)
            """)
            for id_, name, tzid in (
                (8, "Вымышленный город", "Europe/Moscow"),
                (9, "Другой вымышленный город", "Asia/Yekaterinburg"),
            ):
                connection.execute(
                    sa.insert(City).values(
                        id=id_, name=name, region="Вымышленная область", tzid=tzid
                    )
                )
        cls.production_socket = cls.directory / "catalog.sock"
        cls.start_http("dentcourse.api:app", cls.production_socket)

    def setUp(self):
        self.marker = f"catalog{uuid4().hex}"
        self.clock(datetime(2027, 2, 19, tzinfo=timezone.utc))
        password = "synthetic-catalog-password"
        with self.engine.begin() as connection:
            access.create_admin(connection, f"{self.marker}-admin", password)
            self.admin = access.sign_in(connection, f"{self.marker}-admin", password)
            self.owner = access.create_organizer(
                connection,
                admin_token=self.admin,
                name="Вымышленный организатор",
                kind="lecturer",
                login=f"{self.marker}-owner",
                password=password,
            )
            self.owner_token = access.sign_in(
                connection, f"{self.marker}-owner", password
            )

    def clock(self, instant):
        with self.engine.begin() as connection:
            connection.execute(
                sa.text("UPDATE test_catalog_clock SET instant = :instant"),
                {"instant": instant},
            )

    def data(self, **fields):
        return replace(
            CourseData(
                title="Лечение",
                theory_program=f"{self.marker} Диагностика корневых каналов",
                lecturer="Вымышленный лектор",
                requirements="Базовая подготовка",
                format="online",
                starts_at=PERIOD_START,
                ends_at=PERIOD_END,
                price_rub=Decimal("6500.00"),
                external_url=URL,
                direction_ids=(2,),
                level_ids=(1,),
            ),
            **fields,
        )

    def add(self, *, publish=True, **fields):
        with self.engine.begin() as connection:
            draft = courses.create_course(connection, self.owner_token)
            saved = courses.save_draft(
                connection,
                self.owner_token,
                course_id=draft.status.course_id,
                expected_revision=draft.status.revision,
                data=self.data(**fields),
            )
            if not publish:
                return saved.status
            return courses.publish_course(
                connection,
                self.owner_token,
                course_id=saved.status.course_id,
                expected_revision=saved.status.revision,
            )

    def query(self, **filters):
        return self.request(
            "GET",
            f"{COURSES}?{urlencode({'search': self.marker, **filters}, doseq=True)}",
        )

    def card(self, course_id, **options):
        query = "?" + urlencode(options) if options else ""
        return self.request("GET", f"{COURSES}/{course_id}{query}")

    def items(self, **filters):
        status, page, cache = self.query(**filters)
        self.assertEqual((status, cache), (200, "no-store"))
        return [item["course_id"] for item in page["items"]]

    def assert_error(self, result, status, code):
        actual, body, cache = result
        self.assertEqual(actual, status)
        self.assertEqual(set(body), {"error"})
        self.assertEqual(set(body["error"]), {"code", "message"})
        self.assertEqual(body["error"]["code"], code)
        self.assertEqual(cache, "no-store")

    def test_filter_dictionaries_and_exact_public_projections(self):
        status, options, cache = self.request("GET", f"{BASE}/filter-options")
        self.assertEqual((status, cache), (200, "no-store"))
        self.assertEqual(set(options), {"directions", "levels", "formats", "cities"})
        self.assertEqual(len(options["directions"]), 24)
        self.assertEqual(options["directions"][1], {"id": 2, "name": "Эндодонтия"})
        self.assertEqual(
            options["levels"],
            [{"id": 1, "name": "Базовый"}, {"id": 2, "name": "Продвинутый"}],
        )
        self.assertEqual(options["formats"], ["offline", "online"])
        self.assertEqual(
            options["cities"][0],
            {"id": 8, "name": "Вымышленный город", "tzid": "Europe/Moscow"},
        )
        self.assertTrue(
            all(set(city) == {"id", "name", "tzid"} for city in options["cities"])
        )

        public = self.add(format="offline", city_id=8, price_rub=Decimal("0"))
        self.add(publish=False)
        with self.engine.begin() as connection:
            courses.save_draft(
                connection,
                self.owner_token,
                course_id=public.course_id,
                expected_revision=public.revision,
                data=self.data(
                    title="Внутренний черновик",
                    external_url="https://other.example.invalid/",
                ),
            )
        status, listing, cache = self.query(tzid="America/New_York")
        self.assertEqual((status, cache), (200, "no-store"))
        self.assertIsNone(listing["next_cursor"])
        (item,) = listing["items"]
        self.assertEqual(set(item), SUMMARY_FIELDS)
        self.assertIs(type(item["course_id"]), int)
        self.assertEqual(item["course_id"], public.course_id)
        self.assertEqual(item["title"], "Лечение")
        self.assertEqual(item["price_rub"], "0.00")
        self.assertEqual(item["source_tzid"], "Europe/Moscow")
        self.assertEqual(item["display_tzid"], "America/New_York")
        self.assertEqual(item["starts_at"], "2027-02-19T16:30:00.000001-05:00")
        self.assertEqual(item["city"], {"id": 8, "name": "Вымышленный город"})

        status, detail, cache = self.card(public.course_id, tzid="America/New_York")
        self.assertEqual((status, cache), (200, "no-store"))
        self.assertEqual(set(detail), DETAIL_FIELDS)
        self.assertEqual({key: detail[key] for key in SUMMARY_FIELDS}, item)
        self.assertEqual(detail["directions"], ["Эндодонтия"])
        self.assertIsNone(detail["practice_program"])
        self.assertEqual(detail["external_url"].encode(), URL.encode())
        status, schema, _ = self.request("GET", f"{BASE}/openapi.json")
        self.assertEqual(status, 200)
        for path, required_null in (
            (COURSES, "next_cursor"),
            (f"{COURSES}/{{id}}", "practice_program"),
        ):
            content = schema["paths"][path]["get"]["responses"]["200"]["content"]
            self.assertIn(required_null, content["application/json"]["example"])
            self.assertIsNone(content["application/json"]["example"][required_null])

    def test_joint_search_and_orthogonal_filters_use_published_local_period(self):
        offline = self.add(format="offline", city_id=8)
        online = self.add(direction_ids=(3,), level_ids=(2,))
        self.add(format="offline", city_id=9)
        self.add(direction_ids=(4,))
        self.add(price_rub=Decimal("6500.01"))
        self.add(ends_at=PERIOD_END + timedelta(days=1))
        unmatched = self.add(theory_program=f"{self.marker} Вымышленная программа")
        with self.engine.begin() as connection:
            courses.save_draft(
                connection,
                self.owner_token,
                course_id=unmatched.course_id,
                expected_revision=unmatched.revision,
                data=self.data(),
            )
        filters = dict(
            search=f"каналов {self.marker} лечения",
            direction_ids=[2, 3],
            level_ids=[1, 2],
            city_id=8,
            tzid="America/New_York",
            date_from="2027-02-20",
            date_to="2027-02-20",
            min_price_rub="6500",
            max_price_rub="6500.00",
        )
        self.assertEqual(self.items(**filters), [offline.course_id, online.course_id])
        self.assertEqual(
            self.items(**{**filters, "tzid": "Asia/Tokyo"}),
            [offline.course_id, online.course_id],
        )
        self.assertEqual(
            self.items(**{**filters, "format": "offline"}), [offline.course_id]
        )
        self.assertEqual(
            self.items(**{**filters, "level_ids": [2]}), [online.course_id]
        )
        self.assertEqual(
            self.query(**{**filters, "city_id": MAX_HTTP_ID}),
            (200, {"items": [], "next_cursor": None}, "no-store"),
        )

    def test_cursor_handles_ties_microseconds_removal_and_corruption(self):
        first = self.add()
        second = self.add()
        third = self.add(starts_at=PERIOD_START + timedelta(microseconds=1))
        status, page, _ = self.query(limit=1, tzid="Asia/Tokyo")
        self.assertEqual(status, 200)
        self.assertEqual(page["items"][0]["course_id"], first.course_id)
        cursor = page["next_cursor"]
        self.assertIsInstance(cursor, str)
        corrupt = ("A" if cursor[0] != "A" else "B") + cursor[1:]
        self.assert_error(self.query(limit=1, cursor=corrupt), 422, "validation_error")
        with self.engine.begin() as connection:
            courses.unpublish_course(
                connection,
                self.owner_token,
                course_id=first.course_id,
                expected_revision=first.revision,
            )
        self.add(starts_at=PERIOD_START - timedelta(microseconds=1))
        status, page, _ = self.query(limit=1, cursor=cursor, tzid="America/New_York")
        self.assertEqual(status, 200)
        self.assertEqual(page["items"][0]["course_id"], second.course_id)
        status, page, _ = self.query(limit=1, cursor=page["next_cursor"])
        self.assertEqual(status, 200)
        self.assertEqual(page["items"][0]["course_id"], third.course_id)
        self.assertIsNone(page["next_cursor"])

    def test_midnight_and_unavailable_states_have_same_visibility(self):
        expiring = self.add()
        draft = self.add(publish=False)
        withdrawn = self.add(ends_at=PERIOD_END + timedelta(days=1))
        blocked = self.add(ends_at=PERIOD_END + timedelta(days=1))
        with self.engine.begin() as connection:
            courses.unpublish_course(
                connection,
                self.owner_token,
                course_id=withdrawn.course_id,
                expected_revision=withdrawn.revision,
            )
            courses.block_course(
                connection,
                self.admin,
                course_id=blocked.course_id,
                expected_revision=blocked.revision,
            )
        self.clock(datetime.fromisoformat("2027-02-20T20:59:59.999999Z"))
        self.assertEqual(self.items(tzid="America/New_York"), [expiring.course_id])
        self.assertEqual(self.card(expiring.course_id, tzid="Asia/Tokyo")[0], 200)
        for item in (draft, withdrawn, blocked):
            self.assert_error(self.card(item.course_id), 404, "not_found")
        self.clock(datetime.fromisoformat("2027-02-20T21:00:00Z"))
        self.assertEqual(self.items(tzid="Asia/Tokyo"), [])
        self.assert_error(
            self.card(expiring.course_id, tzid="America/New_York"), 404, "not_found"
        )
        with self.engine.begin() as connection:
            access.set_organizer_enabled(
                connection,
                admin_token=self.admin,
                account_id=self.owner.account_id,
                enabled=False,
            )
        self.clock(datetime.fromisoformat("2027-02-20T20:59:59.999999Z"))
        self.assertEqual(self.items(), [])
        self.assert_error(self.card(expiring.course_id), 404, "not_found")

    def test_classification_filters_enforce_and_document_id_bounds(self):
        status, schema, _ = self.request("GET", f"{BASE}/openapi.json")
        self.assertEqual(status, 200)
        parameters = {
            item["name"]: item["schema"]
            for item in schema["paths"][COURSES]["get"]["parameters"]
        }
        for field in ("direction_ids", "level_ids"):
            with self.subTest(field=field):
                self.assertEqual(
                    parameters[field]["items"],
                    {"type": "integer", "minimum": 1, "maximum": 32767},
                )
                self.assertEqual(self.items(**{field: [1, 32767]}), [])
                for invalid in (0, 32768):
                    with self.subTest(invalid=invalid):
                        self.assert_error(
                            self.query(**{field: [1, invalid]}), 422, "validation_error"
                        )

    def test_boundary_validation_and_database_errors_are_distinct(self):
        for invalid in (
            {"cursor": "garbled"},
            {"limit": 0},
            {"city_id": 0},
            {"city_id": MAX_HTTP_ID + 1},
            {"level_ids": list(range(1, 102))},
            {"tzid": "Missing/Zone"},
            {"tzid": "localtime"},
            {"format": "hybrid"},
            {"date_from": "2027-02-20T00:00:00Z"},
            {"date_from": "2027-02-21", "date_to": "2027-02-20"},
            {"min_price_rub": "1.000"},
            {"min_price_rub": "2", "max_price_rub": "1"},
            {"search": "а" * 257},
        ):
            with self.subTest(invalid=invalid):
                self.assert_error(self.query(**invalid), 422, "validation_error")
        for invalid in ("1.0", 0, MAX_HTTP_ID + 1):
            self.assert_error(self.card(invalid), 422, "validation_error")
        self.assert_error(self.card(MAX_HTTP_ID), 404, "not_found")

        listed = self.add()
        with self.engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER VIEW public_courses RENAME TO test_catalog_backup"
            )
        try:
            self.assert_error(self.query(), 500, "database_error")
            self.assert_error(self.card(listed.course_id), 500, "database_error")
        finally:
            with self.engine.begin() as connection:
                connection.exec_driver_sql(
                    "ALTER VIEW test_catalog_backup RENAME TO public_courses"
                )
        self.stop_database()
        try:
            self.assert_error(self.query(), 503, "database_unavailable")
            self.assert_error(self.card(listed.course_id), 503, "database_unavailable")
            self.assert_error(
                self.request("GET", f"{BASE}/filter-options"),
                503,
                "database_unavailable",
            )
            self.assert_error(self.query(cursor="garbled"), 422, "validation_error")
        finally:
            self.start_database()
        self.assertEqual(self.items(), [listed.course_id])
        self.assertEqual(self.card(listed.course_id)[0], 200)
        self.assertEqual(self.request("GET", f"{BASE}/filter-options")[0], 200)

    def test_historical_second_offset_falls_back_to_utc_without_changing_instants(self):
        self.clock(datetime(1900, 1, 1, tzinfo=timezone.utc))
        start = datetime(1900, 1, 2, 9, tzinfo=timezone.utc)
        end = start + timedelta(hours=1)
        published = self.add(starts_at=start, ends_at=end)
        for item in (
            self.card(published.course_id, tzid="Europe/Paris")[1],
            self.query(tzid="Europe/Paris")[1]["items"][0],
        ):
            self.assertEqual(item["display_tzid"], "UTC")
            self.assertEqual(datetime.fromisoformat(item["starts_at"]), start)
            self.assertEqual(datetime.fromisoformat(item["ends_at"]), end)

    def test_http_id_ceiling_preserves_safe_numbers_and_rejects_unsafe_output(self):
        with self.engine.begin() as connection:
            prior_id, was_used = connection.execute(
                sa.text("SELECT last_value, is_called FROM courses_id_seq")
            ).one()
            connection.execute(
                sa.text("SELECT setval('courses_id_seq', :id, false)"),
                {"id": MAX_HTTP_ID},
            )
        try:
            self.assertEqual(self.add().course_id, MAX_HTTP_ID)
            status, payload, _ = self.card(MAX_HTTP_ID)
            self.assertEqual(
                (status, payload["course_id"], type(payload["course_id"])),
                (200, MAX_HTTP_ID, int),
            )
            self.assertEqual(self.add().course_id, MAX_HTTP_ID + 1)
            self.assert_error(self.query(), 500, "internal_error")
            self.assert_error(self.card(MAX_HTTP_ID + 1), 422, "validation_error")
        finally:
            with self.engine.begin() as connection:
                connection.execute(
                    sa.text("SELECT setval('courses_id_seq', :id, :used)"),
                    {"id": prior_id, "used": was_used},
                )
