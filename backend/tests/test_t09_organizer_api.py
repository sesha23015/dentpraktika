"""Organizer cabinet HTTP operations against isolated PostgreSQL with synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
import json
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from dentcourse import access
from dentcourse.auth_http import CSRF_HEADER, SESSION_COOKIE
from dentcourse.db import create_db_engine
from dentcourse.http_models import MAX_HTTP_ID
from dentcourse.models import City, Course, CourseVersion
from test_t05_api import PostgreSQLHttpTests, UnixHTTPConnection


ORIGIN = "https://courses.example.invalid"
AUTH = "/api/v1/auth"
ORGANIZER = "/api/v1/organizer/courses"
ADMIN_COURSES = "/api/v1/admin/courses"
CATALOG = "/api/v1/courses"
ZONE = "Europe/Moscow"
STATUS_FIELDS = {"course_id", "revision", "publication_state", "published_at"}
DRAFT_FIELDS = {"status", "data"}
SUMMARY_FIELDS = {
    "course_id",
    "revision",
    "publication_state",
    "published_at",
    "title",
}
DATA_FIELDS = {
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
    "direction_ids",
    "level_ids",
}
PATCH_FIELDS = {"expected_revision", *DATA_FIELDS}


class OrganizerHttpTests(PostgreSQLHttpTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with patch.dict("os.environ", {"DATABASE_URL": cls.dsn}):
            cls.engine = create_db_engine(check_pool_connections=True)
        cls.addClassCleanup(cls.engine.dispose)
        with cls.engine.begin() as connection:
            connection.execute(
                sa.insert(City).values(
                    id=8,
                    name="Вымышленный город",
                    region="Вымышленная область",
                    tzid="Europe/Moscow",
                )
            )
            connection.execute(
                sa.insert(City).values(
                    id=9,
                    name="Другой вымышленный город",
                    region="Вымышленная область",
                    tzid="Asia/Yekaterinburg",
                )
            )
        cls.env["DENTCOURSE_AUTH_ORIGIN"] = ORIGIN
        cls.production_socket = cls.directory / "organizer.sock"
        cls.start_http("dentcourse.api:app", cls.production_socket)

    def setUp(self):
        self.marker = f"t09{uuid4().hex}"
        self.password = f"fixture-pass-{self.marker}"
        self.admin_login = f"{self.marker}-admin"
        with self.engine.begin() as connection:
            access.create_admin(connection, self.admin_login, self.password)
        self.admin = self.login(self.admin_login)
        self.owner_login = f"{self.marker}-owner"
        self.other_login = f"{self.marker}-other"
        with self.engine.begin() as connection:
            owner = access.create_organizer(
                connection,
                admin_token=self.admin[0],
                name=f"Вымышленный учебный центр {self.marker}",
                kind="training_center",
                login=self.owner_login,
                password=self.password,
            )
            access.create_organizer(
                connection,
                admin_token=self.admin[0],
                name=f"Вымышленный лектор {self.marker}",
                kind="lecturer",
                login=self.other_login,
                password=self.password,
            )
        self.owner_id = owner.organizer_id
        self.organizer = self.login(self.owner_login)
        self.other_organizer = self.login(self.other_login)
        self.start = (datetime.now(timezone.utc) + timedelta(days=30)).replace(
            microsecond=0
        )
        self.end = self.start + timedelta(hours=7)
        self.start_utc = self.start.isoformat().replace("+00:00", "Z")
        self.end_utc = self.end.isoformat().replace("+00:00", "Z")
        self.local_start = self.start.astimezone(ZoneInfo(ZONE)).isoformat()
        self.local_end = self.end.astimezone(ZoneInfo(ZONE)).isoformat()

    def http(
        self,
        method,
        path,
        *,
        session=None,
        body=None,
        headers=None,
        raw=None,
        with_csrf=True,
    ):
        request_headers = {}
        if session is not None:
            token, csrf = session
            request_headers["Cookie"] = f"{SESSION_COOKIE}={token}"
            if method in {"POST", "PATCH"} and with_csrf:
                request_headers.update({"Origin": ORIGIN, CSRF_HEADER: csrf})
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        with closing(UnixHTTPConnection(self.production_socket)) as conn:
            conn.request(method, path, body=raw, headers=request_headers)
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return (
                response.status,
                json.loads(data) if data else None,
                response.getheader("Set-Cookie"),
            )

    def login(self, login, password=None, expected=200):
        status, body, cookie = self.http(
            "POST",
            f"{AUTH}/login",
            body={
                "login": login,
                "password": self.password if password is None else password,
            },
            headers={"Origin": ORIGIN},
        )
        self.assertEqual(status, expected, body)
        if expected != 200:
            self.assertEqual(body["error"]["code"], "invalid_credentials")
            return
        return SimpleCookie(cookie)[SESSION_COOKIE].value, body["csrf_token"]

    def assert_error(self, expected_status, code, method, path, **kwargs):
        status, body, cookie = self.http(method, path, **kwargs)
        self.assertEqual(status, expected_status, (method, path, body))
        self.assertEqual(set(body), {"error"})
        self.assertEqual(set(body["error"]), {"code", "message"})
        self.assertEqual(body["error"]["code"], code)
        self.assertTrue(body["error"]["message"])
        self.assertIsNone(cookie)
        return body

    def patch_payload(self, revision, **changes):
        payload = {
            "expected_revision": revision,
            "title": f"Вымышленная эндодонтия {self.marker}",
            "theory_program": "Вымышленная теория для занятия",
            "practice_program": None,
            "lecturer": "Вымышленный лектор",
            "requirements": "Базовая подготовка",
            "format": "online",
            "city_id": None,
            "tzid": None,
            "starts_at": self.local_start,
            "ends_at": self.local_end,
            "price_rub": "6500.00",
            "external_url": "https://пример.invalid/курс?src=%D0%B0",
            "direction_ids": [2],
            "level_ids": [1],
        }
        payload.update(changes)
        return payload

    def create_draft(self, session=None):
        status, body, cookie = self.http(
            "POST", ORGANIZER, session=session or self.organizer
        )
        self.assertEqual(status, 201, body)
        self.assertEqual(set(body), DRAFT_FIELDS)
        self.assertEqual(set(body["status"]), STATUS_FIELDS)
        self.assertEqual(set(body["data"]), DATA_FIELDS)
        self.assertIsNone(cookie)
        return body

    def read_draft(self, course_id, session=None):
        status, body, cookie = self.http(
            "GET", f"{ORGANIZER}/{course_id}", session=session or self.organizer
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), DRAFT_FIELDS)
        self.assertEqual(set(body["status"]), STATUS_FIELDS)
        self.assertEqual(set(body["data"]), DATA_FIELDS)
        self.assertIsNone(cookie)
        return body

    def save_draft(self, course_id, payload, session=None, expected=200):
        status, body, cookie = self.http(
            "PATCH",
            f"{ORGANIZER}/{course_id}",
            session=session or self.organizer,
            body=payload,
        )
        self.assertEqual(status, expected, body)
        self.assertIsNone(cookie)
        if expected == 200:
            self.assertEqual(set(body), DRAFT_FIELDS)
            self.assertEqual(set(body["status"]), STATUS_FIELDS)
            self.assertEqual(set(body["data"]), DATA_FIELDS)
        return body

    def draft_state(self, course_id):
        with self.engine.connect() as connection:
            course = connection.execute(
                sa.select(Course.__table__).where(Course.__table__.c.id == course_id)
            ).one()
            versions = connection.execute(
                sa.select(CourseVersion.__table__)
                .where(CourseVersion.__table__.c.course_id == course_id)
                .order_by(CourseVersion.__table__.c.kind)
            ).all()
        return (
            dict(course._mapping),
            tuple(dict(version._mapping) for version in versions),
        )

    def snapshot_state(self, course_id):
        row = self.draft_state(course_id)[1]
        return next(version for version in row if version["kind"] == "snapshot")

    def catalog_contains(self, course_id):
        status, page, _ = self.http("GET", f"{CATALOG}?direction_ids=2&limit=100")
        self.assertEqual(status, 200, page)
        return course_id in {item["course_id"] for item in page["items"]}

    def test_cabinet_isolation_roles_and_browser_protection_preserve_state(self):
        created = self.create_draft()
        course_id = created["status"]["course_id"]
        self.assertEqual(
            created,
            {
                "status": {
                    "course_id": course_id,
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
            },
        )
        self.assertEqual(self.read_draft(course_id), created)
        status, listing, cookie = self.http("GET", ORGANIZER, session=self.organizer)
        self.assertEqual(status, 200)
        self.assertIsNone(cookie)
        self.assertEqual(listing, {"items": [{**created["status"], "title": None}]})
        self.assertEqual(set(listing["items"][0]), SUMMARY_FIELDS)

        status, other_listing, _ = self.http(
            "GET", ORGANIZER, session=self.other_organizer
        )
        self.assertEqual((status, other_listing), (200, {"items": []}))

        before = self.draft_state(course_id)
        target = f"{ORGANIZER}/{course_id}"
        valid_patch = self.patch_payload(1, title=f"Чужая правка {self.marker}")

        for method, path, payload in (
            ("GET", target, None),
            ("PATCH", target, valid_patch),
            ("POST", f"{target}/publish", {"expected_revision": 1}),
            ("POST", f"{target}/unpublish", {"expected_revision": 1}),
        ):
            with self.subTest(role="other", method=method):
                self.assert_error(
                    404,
                    "not_found",
                    method,
                    path,
                    body=payload,
                    session=self.other_organizer,
                )
        for method, path, payload in (
            ("GET", ORGANIZER, None),
            ("POST", ORGANIZER, None),
            ("GET", target, None),
            ("PATCH", target, valid_patch),
            ("POST", f"{target}/publish", {"expected_revision": 1}),
            ("POST", f"{target}/unpublish", {"expected_revision": 1}),
        ):
            with self.subTest(role="admin", method=method, path=path):
                self.assert_error(
                    403,
                    "forbidden",
                    method,
                    path,
                    body=payload,
                    session=self.admin,
                )
        for method, path, payload in (
            ("GET", ORGANIZER, None),
            ("GET", target, None),
            ("POST", ORGANIZER, None),
            ("PATCH", target, valid_patch),
            ("POST", f"{target}/publish", {"expected_revision": 1}),
            ("POST", f"{target}/unpublish", {"expected_revision": 1}),
        ):
            with self.subTest(role="anonymous", method=method, path=path):
                headers = {"Origin": ORIGIN} if method in {"POST", "PATCH"} else None
                self.assert_error(
                    401,
                    "authentication_required",
                    method,
                    path,
                    body=payload,
                    headers=headers,
                )

        missing = f"{ORGANIZER}/{MAX_HTTP_ID}"
        for method, path, payload in (
            ("GET", missing, None),
            ("PATCH", missing, valid_patch),
            ("POST", f"{missing}/publish", {"expected_revision": 1}),
            ("POST", f"{missing}/unpublish", {"expected_revision": 1}),
        ):
            with self.subTest(missing=method, path=path):
                self.assert_error(
                    404,
                    "not_found",
                    method,
                    path,
                    body=payload,
                    session=self.organizer,
                )
        for invalid_path in (
            f"{ORGANIZER}/0",
            f"{ORGANIZER}/{MAX_HTTP_ID + 1}",
            f"{ORGANIZER}/not-an-id",
        ):
            self.assert_error(
                422, "validation_error", "GET", invalid_path, session=self.organizer
            )

        other_csrf = self.other_organizer[1]
        for method, path, payload in (
            ("POST", ORGANIZER, None),
            ("PATCH", target, valid_patch),
            ("POST", f"{target}/publish", {"expected_revision": 1}),
            ("POST", f"{target}/unpublish", {"expected_revision": 1}),
        ):
            with self.subTest(protection=method, path=path):
                self.assert_error(
                    403,
                    "origin_forbidden",
                    method,
                    path,
                    body=payload,
                    session=self.organizer,
                    headers={"Origin": "https://other.example.invalid"},
                )
                self.assert_error(
                    403,
                    "origin_forbidden",
                    method,
                    path,
                    body=payload,
                    session=self.organizer,
                    with_csrf=False,
                    headers={CSRF_HEADER: self.organizer[1]},
                )
                self.assert_error(
                    403,
                    "csrf_invalid",
                    method,
                    path,
                    body=payload,
                    session=self.organizer,
                    headers={CSRF_HEADER: other_csrf},
                )
                self.assert_error(
                    403,
                    "csrf_invalid",
                    method,
                    path,
                    body=payload,
                    session=self.organizer,
                    with_csrf=False,
                    headers={"Origin": ORIGIN},
                )
        for path, payload in (
            (target, valid_patch),
            (f"{target}/publish", {"expected_revision": 1}),
            (f"{target}/unpublish", {"expected_revision": 1}),
        ):
            self.assert_error(
                415,
                "unsupported_media_type",
                "PATCH" if path == target else "POST",
                path,
                session=self.organizer,
                raw=self.password,
                headers={"Content-Type": "text/plain"},
            )
            self.assert_error(
                413,
                "request_too_large",
                "PATCH" if path == target else "POST",
                path,
                session=self.organizer,
                raw=b" " * (64 * 1024 + 1),
                headers={"Content-Type": "application/json"},
            )
        self.assert_error(
            422,
            "validation_error",
            "PATCH",
            target,
            session=self.organizer,
            raw=b"{",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(self.draft_state(course_id), before)
        self.assertEqual(self.read_draft(course_id), created)

        extra = self.login(self.owner_login)
        status, body, cookie = self.http("POST", f"{AUTH}/logout", session=extra)
        self.assertEqual((status, body), (204, None))
        self.assertIn("Max-Age=0", cookie)
        self.assert_error(
            401,
            "authentication_required",
            "GET",
            ORGANIZER,
            session=extra,
        )

    def test_full_patch_incomplete_draft_and_strict_validation(self):
        created = self.create_draft()
        course_id = created["status"]["course_id"]
        target = f"{ORGANIZER}/{course_id}"

        incomplete = self.patch_payload(
            1,
            title=f"Вымышленный очный курс {self.marker}",
            theory_program=None,
            practice_program=None,
            lecturer=None,
            requirements=None,
            format="offline",
            city_id=None,
            tzid=None,
            starts_at=self.start_utc,
            ends_at=self.end_utc,
            price_rub=None,
            external_url=None,
            direction_ids=[],
            level_ids=[],
        )
        saved = self.save_draft(course_id, incomplete)
        self.assertEqual(
            saved,
            {
                "status": {
                    "course_id": course_id,
                    "revision": 2,
                    "publication_state": "unpublished",
                    "published_at": None,
                },
                "data": {
                    "title": incomplete["title"],
                    "theory_program": None,
                    "practice_program": None,
                    "lecturer": None,
                    "requirements": None,
                    "format": "offline",
                    "city_id": None,
                    "tzid": None,
                    "starts_at": self.start_utc,
                    "ends_at": self.end_utc,
                    "price_rub": None,
                    "external_url": None,
                    "direction_ids": [],
                    "level_ids": [],
                },
            },
        )
        roundtrip_payload = {
            "expected_revision": saved["status"]["revision"],
            **saved["data"],
        }
        roundtripped = self.save_draft(course_id, roundtrip_payload)
        self.assertEqual(roundtripped["status"]["revision"], 3)
        self.assertEqual(roundtripped["data"], saved["data"])

        complete = self.patch_payload(
            roundtripped["status"]["revision"],
            practice_program="Вымышленная практика",
            price_rub="6500.5",
        )
        complete_body = self.save_draft(course_id, complete)
        self.assertEqual(
            complete_body["data"],
            {
                "title": complete["title"],
                "theory_program": complete["theory_program"],
                "practice_program": "Вымышленная практика",
                "lecturer": "Вымышленный лектор",
                "requirements": "Базовая подготовка",
                "format": "online",
                "city_id": None,
                "tzid": ZONE,
                "starts_at": self.local_start,
                "ends_at": self.local_end,
                "price_rub": "6500.50",
                "external_url": "https://пример.invalid/курс?src=%D0%B0",
                "direction_ids": [2],
                "level_ids": [1],
            },
        )
        self.assertEqual(complete_body["status"]["revision"], 4)

        cleared = self.patch_payload(
            complete_body["status"]["revision"],
            practice_program=None,
            price_rub=None,
            external_url=None,
            direction_ids=[],
            level_ids=[],
        )
        cleared_body = self.save_draft(course_id, cleared)
        self.assertEqual(cleared_body["status"]["revision"], 5)
        self.assertIsNone(cleared_body["data"]["practice_program"])
        self.assertIsNone(cleared_body["data"]["price_rub"])
        self.assertIsNone(cleared_body["data"]["external_url"])
        self.assertEqual(cleared_body["data"]["direction_ids"], [])
        self.assertEqual(cleared_body["data"]["level_ids"], [])

        offline = self.patch_payload(
            cleared_body["status"]["revision"],
            title=f"Вымышленный очный курс {self.marker}",
            theory_program=None,
            practice_program=None,
            lecturer=None,
            requirements=None,
            format="offline",
            city_id=8,
            tzid="Asia/Yekaterinburg",
            starts_at=self.start_utc,
            ends_at=self.end_utc,
            price_rub=None,
            external_url=None,
            direction_ids=[],
            level_ids=[],
        )
        offline_body = self.save_draft(course_id, offline)
        self.assertEqual(offline_body["status"]["revision"], 6)
        self.assertEqual(offline_body["data"]["city_id"], 8)
        self.assertEqual(offline_body["data"]["tzid"], ZONE)
        self.assertEqual(offline_body["data"]["starts_at"], self.local_start)
        self.assertEqual(offline_body["data"]["ends_at"], self.local_end)

        current = self.read_draft(course_id)
        revision = current["status"]["revision"]
        before = self.draft_state(course_id)

        missing_base = self.patch_payload(revision)
        for field in sorted(PATCH_FIELDS):
            with self.subTest(missing=field):
                payload = dict(missing_base)
                payload.pop(field)
                self.assert_error(
                    422,
                    "validation_error",
                    "PATCH",
                    target,
                    session=self.organizer,
                    body=payload,
                )
        self.assert_error(
            422,
            "validation_error",
            "PATCH",
            target,
            session=self.organizer,
            body={**missing_base, "unexpected": "value"},
        )

        invalid_changes = (
            {"expected_revision": True},
            {"expected_revision": "1"},
            {"expected_revision": 0},
            {"expected_revision": MAX_HTTP_ID + 1},
            {"expected_revision": 1.0},
            {"title": 123},
            {"title": True},
            {"title": ["text"]},
            {"format": "hybrid"},
            {"format": 1},
            {"price_rub": 6500},
            {"price_rub": "-1"},
            {"price_rub": "6500."},
            {"price_rub": "6500.555"},
            {"price_rub": "10000000000"},
            {"price_rub": "abc"},
            {"starts_at": "2030-01-01T10:00:00"},
            {"starts_at": "2030-01-01T10:00:00+03:00:30"},
            {"starts_at": "2030-01-01 10:00:00+03:00"},
            {"starts_at": "not-a-date"},
            {"ends_at": "2030-01-01T10:00:00"},
            {"tzid": "Mars/Olympus"},
            {"tzid": 1},
            {"city_id": 0},
            {"city_id": True},
            {"direction_ids": None},
            {"level_ids": None},
            {"direction_ids": [2, 2]},
            {"level_ids": [1, 1]},
            {"direction_ids": ["2"]},
            {"level_ids": 1},
            {"external_url": "javascript:alert(1)"},
            {"external_url": "https://user@example.invalid/"},
            {"external_url": "https://invalid..example/"},
            {"external_url": 123},
        )
        for change in invalid_changes:
            with self.subTest(invalid=change):
                self.assert_error(
                    422,
                    "validation_error",
                    "PATCH",
                    target,
                    session=self.organizer,
                    body={**self.patch_payload(revision), **change},
                )
        for change in (
            {"city_id": 999999, "format": "offline"},
            {"city_id": 8, "format": "online"},
            {"direction_ids": [99999]},
            {"level_ids": [99999]},
            {"direction_ids": [32768]},
            {"starts_at": self.local_end, "ends_at": self.local_start},
            {"theory_program": "bad\x00text"},
        ):
            with self.subTest(service_invalid=change):
                self.assert_error(
                    422,
                    "validation_error",
                    "PATCH",
                    target,
                    session=self.organizer,
                    body={**self.patch_payload(revision), **change},
                )
        self.assertEqual(self.draft_state(course_id), before)
        self.assertEqual(self.read_draft(course_id), current)

    def test_publication_catalog_republish_unpublish_and_failed_snapshot(self):
        created = self.create_draft()
        course_id = created["status"]["course_id"]
        target = f"{ORGANIZER}/{course_id}"
        saved = self.save_draft(
            course_id,
            self.patch_payload(
                created["status"]["revision"],
                theory_program="Вымышленная теория без практики",
                practice_program=None,
            ),
        )
        self.assertIsNone(saved["data"]["practice_program"])

        self.assert_error(404, "not_found", "GET", f"{CATALOG}/{course_id}")
        self.assertFalse(self.catalog_contains(course_id))

        save_revision = saved["status"]["revision"]
        status, published, cookie = self.http(
            "POST",
            f"{target}/publish",
            session=self.organizer,
            body={"expected_revision": save_revision},
        )
        self.assertEqual(status, 200, published)
        self.assertIsNone(cookie)
        self.assertEqual(set(published), STATUS_FIELDS)
        self.assertEqual(published["course_id"], course_id)
        self.assertEqual(published["revision"], save_revision + 1)
        self.assertEqual(published["publication_state"], "published")
        self.assertTrue(published["published_at"].endswith("Z"))
        self.assertIsNotNone(
            datetime.fromisoformat(published["published_at"].replace("Z", "+00:00"))
        )
        status, card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200, card)
        self.assertEqual(card["title"], saved["data"]["title"])
        self.assertEqual(card["theory_program"], "Вымышленная теория без практики")
        self.assertIsNone(card["practice_program"])
        self.assertEqual(card["external_url"], saved["data"]["external_url"])
        self.assertEqual(card["price_rub"], "6500.00")
        self.assertEqual(card["directions"], ["Эндодонтия"])
        self.assertEqual(card["levels"], ["Базовый"])
        self.assertEqual(card["starts_at"], self.local_start)
        self.assertEqual(card["ends_at"], self.local_end)
        self.assertTrue(self.catalog_contains(course_id))

        edited = self.save_draft(
            course_id,
            self.patch_payload(
                published["revision"],
                title=f"Обновлённая эндодонтия {self.marker}",
                theory_program="Обновлённая вымышленная теория",
                practice_program="Вымышленная практика",
                price_rub="7000",
                external_url="https://example.invalid/updated",
            ),
        )
        self.assertEqual(edited["status"]["publication_state"], "published")
        status, old_card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200)
        self.assertEqual(old_card["title"], saved["data"]["title"])
        self.assertIsNone(old_card["practice_program"])
        self.assertEqual(old_card["price_rub"], "6500.00")
        self.assertEqual(old_card["external_url"], saved["data"]["external_url"])

        status, republished, _ = self.http(
            "POST",
            f"{target}/publish",
            session=self.organizer,
            body={"expected_revision": edited["status"]["revision"]},
        )
        self.assertEqual(status, 200, republished)
        self.assertEqual(republished["publication_state"], "published")
        self.assertEqual(republished["revision"], edited["status"]["revision"] + 1)
        status, new_card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200, new_card)
        self.assertEqual(new_card["title"], edited["data"]["title"])
        self.assertEqual(new_card["theory_program"], edited["data"]["theory_program"])
        self.assertEqual(new_card["practice_program"], "Вымышленная практика")
        self.assertEqual(new_card["price_rub"], "7000.00")
        self.assertEqual(new_card["external_url"], "https://example.invalid/updated")

        self.assert_error(
            409,
            "revision_conflict",
            "POST",
            f"{target}/unpublish",
            session=self.organizer,
            body={"expected_revision": republished["revision"] - 1},
        )
        status, unpublished, _ = self.http(
            "POST",
            f"{target}/unpublish",
            session=self.organizer,
            body={"expected_revision": republished["revision"]},
        )
        self.assertEqual(status, 200, unpublished)
        self.assertEqual(unpublished["publication_state"], "unpublished")
        self.assertEqual(unpublished["revision"], republished["revision"] + 1)
        self.assertEqual(unpublished["published_at"], republished["published_at"])
        self.assert_error(404, "not_found", "GET", f"{CATALOG}/{course_id}")
        self.assertFalse(self.catalog_contains(course_id))
        status, repeated, _ = self.http(
            "POST",
            f"{target}/unpublish",
            session=self.organizer,
            body={"expected_revision": unpublished["revision"]},
        )
        self.assertEqual(status, 200, repeated)
        self.assertEqual(repeated, unpublished)

        status, again, _ = self.http(
            "POST",
            f"{target}/publish",
            session=self.organizer,
            body={"expected_revision": unpublished["revision"]},
        )
        self.assertEqual(status, 200, again)
        self.assertEqual(again["publication_state"], "published")
        status, visible_card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200, visible_card)
        self.assertEqual(visible_card["title"], edited["data"]["title"])

        broken = self.save_draft(
            course_id,
            self.patch_payload(
                again["revision"],
                theory_program=None,
            ),
        )
        snapshot_before = self.snapshot_state(course_id)
        card_before = self.http("GET", f"{CATALOG}/{course_id}")[1]
        self.assert_error(
            422,
            "validation_error",
            "POST",
            f"{target}/publish",
            session=self.organizer,
            body={"expected_revision": broken["status"]["revision"]},
        )
        self.assertEqual(self.snapshot_state(course_id), snapshot_before)
        status, still_card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200)
        self.assertEqual(still_card, card_before)
        current = self.read_draft(course_id)
        self.assertEqual(current["status"]["publication_state"], "published")
        self.assertEqual(current["status"]["revision"], broken["status"]["revision"])
        self.assertEqual(current["status"]["published_at"], again["published_at"])
        self.assertEqual(current["data"]["theory_program"], None)

        status, blocked, cookie = self.http(
            "POST",
            f"{ADMIN_COURSES}/{course_id}/block",
            session=self.admin,
            body={"expected_revision": current["status"]["revision"]},
        )
        self.assertEqual(status, 200, blocked)
        self.assertIsNone(cookie)
        self.assertEqual(blocked["publication_state"], "blocked")
        self.assert_error(404, "not_found", "GET", f"{CATALOG}/{course_id}")
        blocked_draft = self.read_draft(course_id)
        self.assertEqual(blocked_draft["status"]["publication_state"], "blocked")
        self.assert_error(
            409,
            "publication_blocked",
            "POST",
            f"{target}/publish",
            session=self.organizer,
            body={"expected_revision": blocked_draft["status"]["revision"]},
        )
        self.assertEqual(self.snapshot_state(course_id), snapshot_before)
        self.assertEqual(self.read_draft(course_id)["status"], blocked_draft["status"])

    def test_concurrent_saves_and_publish_one_success_one_conflict(self):
        created = self.create_draft()
        course_id = created["status"]["course_id"]
        target = f"{ORGANIZER}/{course_id}"
        saved = self.save_draft(
            course_id, self.patch_payload(created["status"]["revision"])
        )
        revision = saved["status"]["revision"]

        def save_concurrently(title):
            return self.http(
                "PATCH",
                target,
                session=self.organizer,
                body=self.patch_payload(revision, title=title),
            )

        titles = (
            f"Параллельная правка A {self.marker}",
            f"Параллельная правка B {self.marker}",
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(save_concurrently, titles))
        self.assertEqual({outcome[0] for outcome in outcomes}, {200, 409})
        success = next(body for status, body, _ in outcomes if status == 200)
        conflict = next(body for status, body, _ in outcomes if status == 409)
        self.assertEqual(set(conflict), {"error"})
        self.assertEqual(conflict["error"]["code"], "revision_conflict")
        self.assertEqual(success["status"]["revision"], revision + 1)
        self.assertIn(success["data"]["title"], titles)
        current = self.read_draft(course_id)
        self.assertEqual(current["status"]["revision"], revision + 1)
        self.assertEqual(current["data"]["title"], success["data"]["title"])
        loser = next(title for title in titles if title != success["data"]["title"])
        resolved = self.save_draft(
            course_id,
            self.patch_payload(current["status"]["revision"], title=loser),
        )
        self.assertEqual(resolved["status"]["revision"], revision + 2)
        self.assertEqual(resolved["data"]["title"], loser)

        publish_revision = resolved["status"]["revision"]

        def publish_concurrently(_):
            return self.http(
                "POST",
                f"{target}/publish",
                session=self.organizer,
                body={"expected_revision": publish_revision},
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            published_outcomes = list(executor.map(publish_concurrently, (1, 2)))
        self.assertEqual({outcome[0] for outcome in published_outcomes}, {200, 409})
        published = next(
            body for status, body, _ in published_outcomes if status == 200
        )
        conflict = next(body for status, body, _ in published_outcomes if status == 409)
        self.assertEqual(conflict["error"]["code"], "revision_conflict")
        self.assertEqual(published["revision"], publish_revision + 1)
        self.assertEqual(published["publication_state"], "published")
        reread = self.read_draft(course_id)
        self.assertEqual(reread["status"], published)
        self.assertTrue(self.catalog_contains(course_id))

    def test_database_failures_roll_back_and_logs_do_not_expose_secrets(self):
        created = self.create_draft()
        course_id = created["status"]["course_id"]
        target = f"{ORGANIZER}/{course_id}"
        saved = self.save_draft(
            course_id, self.patch_payload(created["status"]["revision"])
        )
        state_before = self.draft_state(course_id)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE FUNCTION reject_test_organizer_draft() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'synthetic organizer failure'; END; $$
            """)
            connection.exec_driver_sql("""
                CREATE TRIGGER reject_test_organizer_draft
                BEFORE UPDATE ON course_versions
                FOR EACH ROW EXECUTE FUNCTION reject_test_organizer_draft()
            """)
        try:
            status, body, cookie = self.http(
                "PATCH",
                target,
                session=self.organizer,
                body=self.patch_payload(
                    saved["status"]["revision"],
                    title=f"Не должна сохраниться {self.marker}",
                ),
            )
            self.assertEqual(status, 500, body)
            self.assertIsNone(cookie)
            self.assertEqual(set(body), {"error"})
            self.assertEqual(set(body["error"]), {"code", "message"})
            self.assertEqual(body["error"]["code"], "database_error")
            self.assertNotIn("synthetic", json.dumps(body))
            self.assertNotIn("reject_test", json.dumps(body))
            self.assertNotIn("course_versions", json.dumps(body))
            self.assertEqual(self.draft_state(course_id), state_before)
        finally:
            with self.engine.begin() as connection:
                connection.exec_driver_sql(
                    "DROP TRIGGER reject_test_organizer_draft ON course_versions"
                )
                connection.exec_driver_sql(
                    "DROP FUNCTION reject_test_organizer_draft()"
                )

        status, published, _ = self.http(
            "POST",
            f"{target}/publish",
            session=self.organizer,
            body={"expected_revision": saved["status"]["revision"]},
        )
        self.assertEqual(status, 200, published)
        edited = self.save_draft(
            course_id,
            self.patch_payload(
                published["revision"], title=f"Новый черновик {self.marker}"
            ),
        )
        snapshot_before = self.snapshot_state(course_id)
        card_before = self.http("GET", f"{CATALOG}/{course_id}")[1]
        status_before = self.read_draft(course_id)["status"]
        with self.engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE FUNCTION reject_test_organizer_publish() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'synthetic publish failure'; END; $$
            """)
            connection.exec_driver_sql("""
                CREATE TRIGGER reject_test_organizer_publish
                BEFORE UPDATE ON courses
                FOR EACH ROW EXECUTE FUNCTION reject_test_organizer_publish()
            """)
        try:
            status, body, cookie = self.http(
                "POST",
                f"{target}/publish",
                session=self.organizer,
                body={"expected_revision": edited["status"]["revision"]},
            )
            self.assertEqual(status, 500, body)
            self.assertIsNone(cookie)
            self.assertEqual(body["error"]["code"], "database_error")
            self.assertNotIn("synthetic", json.dumps(body))
            self.assertNotIn("reject_test", json.dumps(body))
            self.assertEqual(self.snapshot_state(course_id), snapshot_before)
            self.assertEqual(self.http("GET", f"{CATALOG}/{course_id}")[1], card_before)
            self.assertEqual(self.read_draft(course_id)["status"], status_before)
        finally:
            with self.engine.begin() as connection:
                connection.exec_driver_sql(
                    "DROP TRIGGER reject_test_organizer_publish ON courses"
                )
                connection.exec_driver_sql(
                    "DROP FUNCTION reject_test_organizer_publish()"
                )

        self.stop_database()
        try:
            self.assert_error(
                503,
                "database_unavailable",
                "GET",
                ORGANIZER,
                session=self.organizer,
            )
            self.assert_error(
                503,
                "database_unavailable",
                "PATCH",
                target,
                session=self.organizer,
                body=self.patch_payload(edited["status"]["revision"]),
            )
        finally:
            self.start_database()
        status, recovered, _ = self.http("GET", ORGANIZER, session=self.organizer)
        self.assertEqual(status, 200, recovered)
        self.assertIn(course_id, {item["course_id"] for item in recovered["items"]})

        logs = "\n".join(
            (self.directory / name).read_text()
            for name in ("organizer.log", "postgres.log")
        )
        for value in (
            self.marker,
            *self.admin,
            *self.organizer,
            *self.other_organizer,
            self.password,
            "$argon2id$",
        ):
            self.assertTrue(
                value not in logs, "Organizer request data appeared in logs"
            )
