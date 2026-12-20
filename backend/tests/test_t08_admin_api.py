"""Administrative HTTP operations against isolated PostgreSQL with synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.cookies import SimpleCookie
import json
from uuid import uuid4
from unittest.mock import patch
from urllib.parse import urlencode

import sqlalchemy as sa

from dentcourse import access, courses
from dentcourse.auth_http import CSRF_HEADER, SESSION_COOKIE
from dentcourse.course_data import CourseData
from dentcourse.db import create_db_engine
from dentcourse.http_models import MAX_HTTP_ID
from test_t05_api import PostgreSQLHttpTests, UnixHTTPConnection


ORIGIN = "https://courses.example.invalid"
AUTH = "/api/v1/auth"
ORGANIZERS = "/api/v1/admin/organizers"
MODERATION = "/api/v1/admin/courses"
CATALOG = "/api/v1/courses"
ACCOUNT_FIELDS = {"organizer_id", "name", "kind", "login", "enabled"}
MODERATION_FIELDS = {"course_id", "organizer_id", "revision", "publication_state"}


class AdminHttpTests(PostgreSQLHttpTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with patch.dict("os.environ", {"DATABASE_URL": cls.dsn}):
            cls.engine = create_db_engine(check_pool_connections=True)
        cls.addClassCleanup(cls.engine.dispose)
        cls.env["DENTCOURSE_AUTH_ORIGIN"] = ORIGIN
        cls.production_socket = cls.directory / "admin.sock"
        cls.start_http("dentcourse.api:app", cls.production_socket)

    def setUp(self):
        self.marker = f"t08{uuid4().hex}"
        self.password = f"fixture-pass-{self.marker}"
        self.new_password = f"changed-pass-{self.marker}"
        self.admin_logins = [f"{self.marker}-admin-{index}" for index in (1, 2)]
        with self.engine.begin() as connection:
            for login in self.admin_logins:
                access.create_admin(connection, login, self.password)
        self.admin, self.other_admin = [
            self.login(login) for login in self.admin_logins
        ]
        self.owner = self.create_organizer("owner", self.admin)
        self.other_owner = self.create_organizer("other", self.other_admin)
        self.owner_id = self.owner["organizer_id"]
        self.organizer = self.login(self.owner["login"])
        self.other_organizer = self.login(self.other_owner["login"])

    def http(self, method, path, *, session=None, body=None, headers=None, raw=None):
        request_headers = {}
        if session is not None:
            token, csrf = session
            request_headers["Cookie"] = f"{SESSION_COOKIE}={token}"
            if method in {"POST", "PATCH"}:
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
        self.assertEqual(status, expected)
        if expected != 200:
            self.assertEqual(body["error"]["code"], "invalid_credentials")
            return
        return SimpleCookie(cookie)[SESSION_COOKIE].value, body["csrf_token"]

    def organizer_payload(self, suffix):
        return {
            "name": f"Вымышленный организатор {suffix}",
            "kind": "training_center",
            "login": f" {self.marker.upper()}-{suffix} ",
            "password": self.password,
        }

    def create_organizer(self, suffix, session):
        status, body, cookie = self.http(
            "POST", ORGANIZERS, session=session, body=self.organizer_payload(suffix)
        )
        self.assertEqual(status, 201)
        self.assertEqual(set(body), ACCOUNT_FIELDS)
        self.assertEqual(body["login"], f"{self.marker}-{suffix}")
        self.assertTrue(body["enabled"])
        self.assertIsNone(cookie)
        return body

    def assert_error(self, expected_status, code, method, path, **kwargs):
        status, body, cookie = self.http(method, path, **kwargs)
        self.assertEqual(status, expected_status, (method, path, body))
        self.assertEqual(set(body), {"error"})
        self.assertEqual(set(body["error"]), {"code", "message"})
        self.assertEqual(body["error"]["code"], code)
        self.assertIsNone(cookie)

    def make_course(self, *, session=None):
        token = (session or self.organizer)[0]
        starts = datetime.now(timezone.utc) + timedelta(days=3)
        data = CourseData(
            title=f"Вымышленная эндодонтия {self.marker}",
            direction_ids=(2,),
            level_ids=(1,),
            theory_program="Вымышленная теория",
            lecturer="Вымышленный лектор",
            requirements="Базовая подготовка",
            format="online",
            starts_at=starts,
            ends_at=starts + timedelta(hours=2),
            price_rub=Decimal("6500.00"),
            external_url="https://example.invalid/synthetic",
        )
        with self.engine.begin() as connection:
            draft = courses.create_course(connection, token)
            saved = courses.save_draft(
                connection,
                token,
                course_id=draft.status.course_id,
                expected_revision=draft.status.revision,
                data=data,
            )
            state = courses.publish_course(
                connection,
                token,
                course_id=saved.status.course_id,
                expected_revision=saved.status.revision,
            )
            return courses.save_draft(
                connection,
                token,
                course_id=state.course_id,
                expected_revision=state.revision,
                data=replace(
                    data,
                    title=f"Закрытый черновик {self.marker}",
                    theory_program="Закрытая теория",
                ),
            ).status

    def assert_visible(self, course_id, visible):
        status, card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200 if visible else 404)
        if visible:
            self.assertEqual(card["external_url"], "https://example.invalid/synthetic")
        status, page, _ = self.http("GET", CATALOG)
        self.assertEqual(status, 200)
        self.assertEqual(
            course_id in {item["course_id"] for item in page["items"]}, visible
        )
        return card

    def moderation(self, course, action, session):
        status, body, _ = self.http(
            "POST",
            f"{MODERATION}/{course.course_id}/{action}",
            session=session,
            body={"expected_revision": course.revision},
        )
        self.assertEqual(status, 200)
        self.assertEqual(set(body), MODERATION_FIELDS)
        self.assertEqual(body["course_id"], course.course_id)
        return body

    def lookup(self, path, **parameters):
        query = urlencode(parameters)
        status, body, _ = self.http("GET", f"{path}?{query}", session=self.admin)
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"items", "next_cursor"})
        return body

    def test_creation_search_and_duplicate_preserve_existing_credentials(self):
        self.assertEqual(
            self.lookup(ORGANIZERS, login=f" {self.owner['login'].upper()} ")["items"],
            [self.owner],
        )
        self.assertEqual(
            self.lookup(ORGANIZERS, organizer_id=self.owner_id)["items"], [self.owner]
        )
        self.assertEqual(
            self.lookup(
                ORGANIZERS, organizer_id=self.owner_id, login=self.other_owner["login"]
            ),
            {"items": [], "next_cursor": None},
        )
        self.assertEqual(
            self.lookup(ORGANIZERS, login=self.admin_logins[0]),
            {"items": [], "next_cursor": None},
        )
        self.assertEqual(
            self.lookup(ORGANIZERS, login=f"{self.marker}-ow"),
            {"items": [], "next_cursor": None},
        )
        with self.engine.connect() as connection:
            before_count = connection.scalar(
                sa.select(sa.func.count()).select_from(access.organizers)
            )
        for duplicate in (self.owner["login"], self.admin_logins[0]):
            payload = self.organizer_payload("duplicate")
            payload.update(login=f" {duplicate.upper()} ", password=self.new_password)
            self.assert_error(
                409,
                "duplicate_login",
                "POST",
                ORGANIZERS,
                session=self.admin,
                body=payload,
            )
            self.login(duplicate, self.new_password, expected=401)
            self.login(duplicate)
        with self.engine.connect() as connection:
            self.assertEqual(
                connection.scalar(
                    sa.select(sa.func.count()).select_from(access.organizers)
                ),
                before_count,
            )
        self.assertEqual(
            self.lookup(ORGANIZERS, organizer_id=self.owner_id)["items"], [self.owner]
        )

    def test_exact_login_search_supports_saved_logins_beyond_new_input_limit(self):
        long_login = self.marker.ljust(300, "a")
        payload = self.organizer_payload("legacy")
        with self.engine.begin() as connection:
            legacy = access.create_organizer(
                connection,
                admin_token=self.admin[0],
                **{**payload, "login": long_login},
            )
        self.assert_error(
            422,
            "validation_error",
            "POST",
            ORGANIZERS,
            session=self.admin,
            body={**payload, "login": long_login[:257]},
        )
        status, boundary, _ = self.http(
            "POST",
            ORGANIZERS,
            session=self.admin,
            body={**payload, "login": long_login[:256]},
        )
        self.assertEqual(status, 201)
        expected = {
            "organizer_id": legacy.organizer_id,
            "name": payload["name"],
            "kind": payload["kind"],
            "login": long_login,
            "enabled": True,
        }
        for login, account in (
            (long_login, expected),
            (f"  {long_login.upper()}  ", expected),
            (f"  {long_login[:256].upper()}  ", boundary),
        ):
            with self.subTest(length=len(login)):
                self.assertEqual(
                    self.lookup(ORGANIZERS, login=login),
                    {"items": [account], "next_cursor": None},
                )
        self.assertEqual(
            self.lookup(ORGANIZERS, login=long_login[:-1]),
            {"items": [], "next_cursor": None},
        )

    def test_roles_and_browser_protection_preserve_state(self):
        course = self.make_course()
        password = f"{ORGANIZERS}/{self.owner_id}/password"
        access_path = f"{ORGANIZERS}/{self.owner_id}/access"
        block = f"{MODERATION}/{course.course_id}/block"
        permit = f"{MODERATION}/{course.course_id}/permit-publication"
        writes = (
            ("POST", ORGANIZERS, self.organizer_payload("unauthorized")),
            ("PATCH", password, {"password": self.new_password}),
            ("PATCH", access_path, {"enabled": False}),
            ("POST", block, {"expected_revision": course.revision}),
            ("POST", permit, {"expected_revision": course.revision}),
        )
        for method, path, payload in writes:
            with self.subTest(path=path):
                self.assert_error(
                    401,
                    "authentication_required",
                    method,
                    path,
                    body=payload,
                    headers={"Origin": ORIGIN},
                )
                for session in (self.organizer, self.other_organizer):
                    self.assert_error(
                        403, "forbidden", method, path, body=payload, session=session
                    )
                self.assert_error(
                    403,
                    "origin_forbidden",
                    method,
                    path,
                    body=payload,
                    session=self.admin,
                    headers={"Origin": "https://different.example.invalid"},
                )
                self.assert_error(
                    403,
                    "csrf_invalid",
                    method,
                    path,
                    body=payload,
                    session=self.admin,
                    headers={CSRF_HEADER: self.other_admin[1]},
                )
        for path in (
            f"{ORGANIZERS}?organizer_id={self.owner_id}",
            f"{MODERATION}?course_id={course.course_id}",
        ):
            self.assert_error(401, "authentication_required", "GET", path)
            for session in (self.organizer, self.other_organizer):
                self.assert_error(403, "forbidden", "GET", path, session=session)
        for missing_path, method, payload in (
            (
                f"{ORGANIZERS}/{MAX_HTTP_ID}/password",
                "PATCH",
                {"password": self.new_password},
            ),
            (f"{ORGANIZERS}/{MAX_HTTP_ID}/access", "PATCH", {"enabled": False}),
            (f"{MODERATION}/{MAX_HTTP_ID}/block", "POST", {"expected_revision": 1}),
            (
                f"{MODERATION}/{MAX_HTTP_ID}/permit-publication",
                "POST",
                {"expected_revision": 1},
            ),
        ):
            self.assert_error(
                404, "not_found", method, missing_path, body=payload, session=self.admin
            )
            self.assert_error(
                403,
                "forbidden",
                method,
                missing_path,
                body=payload,
                session=self.organizer,
            )
        self.assertEqual(
            self.lookup(ORGANIZERS, organizer_id=self.owner_id)["items"], [self.owner]
        )
        self.assertEqual(
            self.lookup(ORGANIZERS, login=f"{self.marker}-unauthorized")["items"], []
        )
        self.assertEqual(
            self.http("GET", f"{AUTH}/session", session=self.organizer)[0], 200
        )
        self.login(self.owner["login"])
        self.assert_visible(course.course_id, True)
        self.assertEqual(
            self.lookup(MODERATION, course_id=course.course_id)["items"][0]["revision"],
            course.revision,
        )

        target = f"/api/v1/organizer/courses/{course.course_id}"
        draft_payload = {
            "expected_revision": course.revision,
            "title": f"Чужая правка {self.marker}",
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
        }
        self.assert_error(403, "forbidden", "GET", target, session=self.admin)
        for method, path, payload in (
            ("PATCH", target, draft_payload),
            ("POST", f"{target}/publish", {"expected_revision": course.revision}),
            ("POST", f"{target}/unpublish", {"expected_revision": course.revision}),
        ):
            self.assert_error(
                403, "forbidden", method, path, body=payload, session=self.admin
            )
        with self.engine.begin() as connection:
            for operation, kwargs in (
                (courses.get_draft, {}),
                (
                    courses.save_draft,
                    {"data": CourseData(), "expected_revision": course.revision},
                ),
                (courses.publish_course, {"expected_revision": course.revision}),
            ):
                with self.assertRaises(access.RoleDenied):
                    operation(
                        connection, self.admin[0], course_id=course.course_id, **kwargs
                    )
            with self.assertRaises(access.AccessDenied):
                courses.get_draft(
                    connection, self.other_organizer[0], course_id=course.course_id
                )
            own = courses.get_draft(
                connection, self.organizer[0], course_id=course.course_id
            )
            self.assertEqual(own.status, course)

    def test_password_change_revokes_every_session_and_leaves_other_cabinet(self):
        second = self.login(self.owner["login"])
        course = self.make_course()
        status, body, cookie = self.http(
            "PATCH",
            f"{ORGANIZERS}/{self.owner_id}/password",
            session=self.other_admin,
            body={"password": self.new_password},
        )
        self.assertEqual((status, body, cookie), (204, None, None))
        for old in (self.organizer, second):
            self.assert_error(
                401, "authentication_required", "GET", f"{AUTH}/session", session=old
            )
        self.login(self.owner["login"], expected=401)
        self.login(self.owner["login"], self.new_password)
        self.assertEqual(
            self.http("GET", f"{AUTH}/session", session=self.other_organizer)[0], 200
        )
        self.assert_visible(course.course_id, True)

    def test_moderation_and_access_require_explicit_republication(self):
        course = self.make_course()
        other_course = self.make_course()
        unaffected = self.make_course(session=self.other_organizer)
        original = self.assert_visible(course.course_id, True)
        self.assertIn("Вымышленная эндодонтия", original["title"])
        page = self.lookup(MODERATION, organizer_id=self.owner_id, limit=1)
        self.assertEqual(set(page["items"][0]), MODERATION_FIELDS | {"title", "organizer_name"})
        self.assertEqual(page["items"][0]["course_id"], course.course_id)
        self.assertEqual(
            self.lookup(
                MODERATION,
                organizer_id=self.owner_id,
                limit=1,
                cursor=page["next_cursor"],
            ),
            {
                "items": [
                    {
                        "course_id": other_course.course_id,
                        "organizer_id": self.owner_id,
                        "revision": other_course.revision,
                        "publication_state": "published",
                        "title": f"Закрытый черновик {self.marker}",
                        "organizer_name": self.owner["name"],
                    }
                ],
                "next_cursor": None,
            },
        )
        self.assertEqual(
            self.lookup(
                MODERATION,
                course_id=course.course_id,
                organizer_id=self.other_owner["organizer_id"],
            ),
            {"items": [], "next_cursor": None},
        )

        def block_concurrently(session):
            return self.http(
                "POST",
                f"{MODERATION}/{course.course_id}/block",
                session=session,
                body={"expected_revision": course.revision},
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = dict(
                (status, body)
                for status, body, _ in executor.map(
                    block_concurrently, (self.admin, self.other_admin)
                )
            )
        self.assertEqual(set(outcomes), {200, 409})
        self.assertEqual(outcomes[409]["error"]["code"], "revision_conflict")
        blocked = outcomes[200]
        self.assertEqual(blocked["publication_state"], "blocked")
        self.assertEqual(blocked["revision"], course.revision + 1)
        self.assert_visible(course.course_id, False)
        with (
            self.engine.begin() as connection,
            self.assertRaises(courses.PublicationBlocked),
        ):
            courses.publish_course(
                connection,
                self.organizer[0],
                course_id=course.course_id,
                expected_revision=blocked["revision"],
            )
        path = f"{ORGANIZERS}/{self.owner_id}/access"
        other_session = self.login(self.owner["login"])
        status, account, _ = self.http(
            "PATCH", path, body={"enabled": False}, session=self.other_admin
        )
        self.assertEqual((status, account), (200, {**self.owner, "enabled": False}))
        for session in (self.organizer, other_session):
            self.assert_error(
                401,
                "authentication_required",
                "GET",
                f"{AUTH}/session",
                session=session,
            )
        self.login(self.owner["login"], expected=401)
        self.assert_visible(other_course.course_id, False)
        self.assert_visible(unaffected.course_id, True)
        self.assertEqual(
            [{key: value for key, value in item.items() if key in MODERATION_FIELDS}
             for item in self.lookup(MODERATION, course_id=course.course_id)["items"]], [blocked]
        )
        self.assertEqual(
            self.lookup(MODERATION, course_id=other_course.course_id)["items"][0][
                "revision"
            ],
            other_course.revision + 1,
        )
        status, account, _ = self.http(
            "PATCH", path, body={"enabled": True}, session=self.admin
        )
        self.assertEqual((status, account), (200, self.owner))
        new_session = self.login(self.owner["login"])
        self.assert_visible(course.course_id, False)
        self.assert_visible(other_course.course_id, False)
        self.assert_error(
            409,
            "revision_conflict",
            "POST",
            f"{MODERATION}/{course.course_id}/permit-publication",
            body={"expected_revision": course.revision},
            session=self.admin,
        )
        allowed = self.moderation(
            replace(course, revision=blocked["revision"]),
            "permit-publication",
            self.admin,
        )
        self.assertEqual(allowed["publication_state"], "unpublished")
        self.assertEqual(allowed["revision"], blocked["revision"] + 1)
        self.assert_visible(course.course_id, False)
        with self.engine.begin() as connection:
            courses.publish_course(
                connection,
                new_session[0],
                course_id=course.course_id,
                expected_revision=allowed["revision"],
            )
            courses.publish_course(
                connection,
                new_session[0],
                course_id=other_course.course_id,
                expected_revision=other_course.revision + 1,
            )
        self.assertIn(
            "Закрытый черновик", self.assert_visible(course.course_id, True)["title"]
        )
        self.assert_visible(other_course.course_id, True)

    def test_invalid_inputs_and_safe_error_envelopes(self):
        for method, path, payload in (
            ("GET", ORGANIZERS, None),
            ("GET", f"{ORGANIZERS}?login=%00", None),
            ("GET", f"{ORGANIZERS}?organizer_id={MAX_HTTP_ID + 1}", None),
            ("GET", f"{MODERATION}?organizer_id={self.owner_id}&limit=1.0", None),
            ("GET", f"{MODERATION}?organizer_id={self.owner_id}&limit=101", None),
            ("GET", f"{MODERATION}?organizer_id={self.owner_id}&cursor=invalid", None),
            (
                "GET",
                f"{MODERATION}?organizer_id={self.owner_id}&cursor=AAAAAAAAAAAA",
                None,
            ),
            (
                "GET",
                f"{MODERATION}?organizer_id={self.owner_id}&unrecognized=yes",
                None,
            ),
            (
                "POST",
                ORGANIZERS,
                {**self.organizer_payload("rejected"), "role": "admin"},
            ),
            ("POST", ORGANIZERS, {**self.organizer_payload("rejected"), "name": " "}),
            ("PATCH", f"{ORGANIZERS}/{self.owner_id}/access", {"enabled": "false"}),
            ("PATCH", f"{ORGANIZERS}/{self.owner_id}/password", {"password": ""}),
            (
                "PATCH",
                f"{ORGANIZERS}/{self.owner_id}/password",
                {"password": "x" * 1025},
            ),
            ("POST", f"{MODERATION}/1/block", {"expected_revision": True}),
            ("POST", f"{MODERATION}/1/block", {"expected_revision": MAX_HTTP_ID + 1}),
        ):
            self.assert_error(
                422, "validation_error", method, path, body=payload, session=self.admin
            )
        self.assert_error(
            415,
            "unsupported_media_type",
            "POST",
            ORGANIZERS,
            session=self.admin,
            raw=self.password,
            headers={"Content-Type": "text/plain"},
        )
        self.assert_error(
            413,
            "request_too_large",
            "POST",
            ORGANIZERS,
            session=self.admin,
            raw=b" " * (64 * 1024 + 1),
            headers={"Content-Type": "application/json"},
        )
        self.login(self.owner["login"])
        self.assertEqual(
            self.lookup(ORGANIZERS, login=f"{self.marker}-rejected")["items"], []
        )
        logs = "\n".join(
            (self.directory / name).read_text()
            for name in ("admin.log", "postgres.log")
        )
        for value in (
            self.marker,
            *self.admin,
            *self.organizer,
            self.password,
            self.new_password,
            "$argon2id$",
        ):
            self.assertTrue(
                value not in logs, "Administrative request data appeared in logs"
            )

    def test_disable_rolls_back_access_and_sessions_if_withdrawal_fails(self):
        course = self.make_course()
        account_path = f"{ORGANIZERS}/{self.owner_id}/access"
        with self.engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE FUNCTION reject_test_withdrawal() RETURNS trigger LANGUAGE plpgsql
                AS $$ BEGIN RAISE EXCEPTION 'synthetic withdrawal failure'; END; $$
            """)
            connection.exec_driver_sql("""
                CREATE TRIGGER reject_test_withdrawal BEFORE UPDATE OF publication_state
                ON courses FOR EACH ROW EXECUTE FUNCTION reject_test_withdrawal()
            """)
        try:
            self.assert_error(
                500,
                "database_error",
                "PATCH",
                account_path,
                body={"enabled": False},
                session=self.admin,
            )
            self.assertEqual(
                self.lookup(ORGANIZERS, organizer_id=self.owner_id)["items"],
                [self.owner],
            )
            self.assert_visible(course.course_id, True)
            self.assertEqual(
                self.http("GET", f"{AUTH}/session", session=self.organizer)[0], 200
            )
        finally:
            with self.engine.begin() as connection:
                connection.exec_driver_sql(
                    "DROP TRIGGER reject_test_withdrawal ON courses"
                )
                connection.exec_driver_sql("DROP FUNCTION reject_test_withdrawal()")

    def test_unavailable_database_is_distinct_from_an_empty_search(self):
        unknown = f"{ORGANIZERS}?login={self.marker}-unknown"
        self.assertEqual(
            self.lookup(ORGANIZERS, login=f"{self.marker}-unknown")["items"], []
        )
        self.stop_database()
        try:
            self.assert_error(
                503, "database_unavailable", "GET", unknown, session=self.admin
            )
        finally:
            self.start_database()
        self.assertEqual(self.http("GET", unknown, session=self.admin)[0], 200)
