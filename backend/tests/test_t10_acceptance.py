"""End-to-end HTTP acceptance of the pilot on fresh isolated PostgreSQL."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
import json
import re
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from dentcourse.auth_http import CSRF_HEADER, SESSION_COOKIE
from dentcourse.db import create_db_engine
from dentcourse.models import Account, City
from pilot_contract import (
    ContractViolation,
    SchemaValidator,
    content_examples,
    load_contract,
    resolve_ref,
)
from test_t02_access import run_cli
from test_t05_api import PostgreSQLHttpTests, UnixHTTPConnection


ORIGIN = "https://courses.example.invalid"
BASE = "/api/v1"
AUTH = f"{BASE}/auth"
CATALOG = f"{BASE}/courses"
ADMIN_ORGANIZERS = f"{BASE}/admin/organizers"
ADMIN_COURSES = f"{BASE}/admin/courses"
ORGANIZER = f"{BASE}/organizer/courses"
MOSCOW = ZoneInfo("Europe/Moscow")
YEKATERINBURG = ZoneInfo("Asia/Yekaterinburg")
STATUS_FIELDS = {"course_id", "revision", "publication_state", "published_at"}
DRAFT_FIELDS = {"status", "data"}
DETAIL_FIELDS = {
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
    "directions",
    "theory_program",
    "practice_program",
    "lecturer",
    "requirements",
    "external_url",
}
SUMMARY_FIELDS = DETAIL_FIELDS - {
    "directions",
    "theory_program",
    "practice_program",
    "lecturer",
    "requirements",
    "external_url",
}
MODERATION_FIELDS = {
    "course_id",
    "organizer_id",
    "revision",
    "publication_state",
}


class PilotAcceptanceHttpTests(PostgreSQLHttpTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with patch.dict("os.environ", {"DATABASE_URL": cls.dsn}):
            cls.engine = create_db_engine(check_pool_connections=True)
        cls.addClassCleanup(cls.engine.dispose)
        with cls.engine.begin() as connection:
            cls.revision = connection.scalar(
                sa.text("SELECT version_num FROM alembic_version")
            )
            for identifier, name, tzid in (
                (8, "Вымышленный город", "Europe/Moscow"),
                (9, "Другой вымышленный город", "Asia/Yekaterinburg"),
            ):
                connection.execute(
                    sa.insert(City).values(
                        id=identifier,
                        name=name,
                        region="Вымышленная область",
                        tzid=tzid,
                    )
                )
            connection.exec_driver_sql(
                "CREATE TABLE test_catalog_clock (instant timestamptz NOT NULL)"
            )
            connection.exec_driver_sql("INSERT INTO test_catalog_clock VALUES (now())")
            connection.exec_driver_sql(
                """
                CREATE OR REPLACE FUNCTION catalog_statement_time()
                RETURNS timestamptz LANGUAGE sql STABLE PARALLEL SAFE
                RETURN (SELECT instant FROM test_catalog_clock)
                """
            )
        cls.contract = load_contract()
        cls.contract_validator = SchemaValidator(cls.contract)
        cls.env["DENTCOURSE_AUTH_ORIGIN"] = ORIGIN
        cls.production_socket = cls.directory / "acceptance.sock"
        cls.start_http("dentcourse.api:app", cls.production_socket)

    def setUp(self):
        self.assertEqual(self.revision, "0005")
        self.clock(datetime.now(timezone.utc))
        self.marker = f"t10{uuid4().hex}"
        self.password = f"fixture-admin-pass-{self.marker}"
        self.organizer_password = f"fixture-organizer-pass-{self.marker}"
        self.new_password = f"fixture-replacement-pass-{self.marker}"
        self.passwords = {self.password, self.organizer_password}
        self.secrets = set(self.passwords)
        self.admin_login = f"{self.marker}-admin"
        code, output = run_cli(self.admin_login, self.password, environment=self.env)
        self.assertEqual(code, 0)
        text = output.decode("utf-8", "replace")
        self.assertIn("администратора создана", text)
        for secret in (self.password, "$argon2", self.dsn):
            self.assertNotIn(secret, text, "CLI output revealed a secret")
        with self.engine.connect() as connection:
            account = connection.execute(
                sa.select(Account).where(Account.login == self.admin_login)
            ).one()
            self.assertEqual(account.role, "admin")
            self.assertTrue(account.enabled)
            self.assertIsNone(account.organizer_id)
            self.assertTrue(account.password_hash.startswith("$argon2id$"))
        self.admin_session = self.login(self.admin_login, self.password)
        self.admin_body = self.current_session_body(self.admin_session)
        self.assertEqual(self.admin_body["role"], "admin")
        self.assertIsNone(self.admin_body["organizer_id"])
        self.start = (datetime.now(timezone.utc) + timedelta(days=30)).replace(
            microsecond=0
        )
        self.end = self.start + timedelta(hours=7)
        self.local_start = self.start.astimezone(MOSCOW).isoformat()
        self.local_end = self.end.astimezone(MOSCOW).isoformat()
        self.external_url = (
            f"https://пример.invalid/Курс-{self.marker}?src=%D0%B0&Ref=AbC#Часть"
        )

    def clock(self, instant):
        with self.engine.begin() as connection:
            connection.execute(
                sa.text("UPDATE test_catalog_clock SET instant = :instant"),
                {"instant": instant},
            )

    def assert_contract(self, method, path, status, body):
        clean_path = path.split("?", 1)[0]
        template = re.sub(r"/[0-9]+(?=/|$)", "/{id}", clean_path)
        operation = self.contract["paths"].get(template, {}).get(method.lower())
        if operation is None:
            raise ContractViolation(f"{method} {template}: undocumented operation")
        response = operation["responses"].get(str(status))
        if response is None:
            raise ContractViolation(
                f"{method} {template}: undocumented status {status}"
            )
        if "$ref" in response:
            response = resolve_ref(self.contract, response["$ref"])
        content = response.get("content", {})
        media = content.get("application/json")
        if media is None:
            if body is not None:
                raise ContractViolation(
                    f"{method} {template} {status}: unexpected response body"
                )
            return
        if body is None:
            raise ContractViolation(
                f"{method} {template} {status}: expected a JSON body"
            )
        schema = media.get("schema")
        if schema is not None:
            try:
                self.contract_validator.validate(
                    body, schema, f"{method} {template} {status}"
                )
            except ContractViolation:
                raise
        if isinstance(body, dict) and "error" in body:
            documented = {
                value["error"]["code"]
                for _name, value, _schema in content_examples(
                    {"application/json": media}
                )
                if isinstance(value, dict) and isinstance(value.get("error"), dict)
            }
            code = body["error"].get("code")
            if code not in documented:
                raise ContractViolation(
                    f"{method} {template} {status}: undocumented error code"
                )

    def http(
        self,
        method,
        path,
        *,
        session=None,
        body=None,
        headers=None,
        with_csrf=True,
    ):
        request_headers = {}
        if session is not None:
            token, csrf_token = session
            request_headers["Cookie"] = f"{SESSION_COOKIE}={token}"
            if method in {"POST", "PATCH"} and with_csrf:
                request_headers.update({"Origin": ORIGIN, CSRF_HEADER: csrf_token})
        raw = None
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        with closing(UnixHTTPConnection(self.production_socket)) as connection:
            connection.request(method, path, body=raw, headers=request_headers)
            response = connection.getresponse()
            data = response.read()
            cache = response.getheader("Cache-Control")
            set_cookie = response.getheader("Set-Cookie")
        self.assertEqual(cache, "no-store", (method, path))
        parsed = json.loads(data) if data else None
        self.assert_contract(method, path, response.status, parsed)
        if parsed is not None:
            wire = json.dumps(parsed, ensure_ascii=False)
            self.assertNotIn("$argon2", wire)
            self.assertNotIn(self.dsn, wire)
            for password in self.passwords:
                self.assertNotIn(password, wire)
        return response.status, parsed, set_cookie

    def login(self, login, password=None, expected=200):
        password = self.password if password is None else password
        status, body, cookie = self.http(
            "POST",
            f"{AUTH}/login",
            body={"login": login, "password": password},
            headers={"Origin": ORIGIN},
        )
        self.assertEqual(status, expected, body)
        if expected != 200:
            self.assertEqual(set(body), {"error"})
            self.assertEqual(body["error"]["code"], "invalid_credentials")
            self.assertIsNone(cookie)
            return None
        self.assertIsNotNone(cookie)
        token = SimpleCookie(cookie)[SESSION_COOKIE].value
        attributes = cookie.lower()
        for attribute in ("httponly", "secure", "samesite=lax", "path=/"):
            self.assertIn(attribute, attributes)
        wire = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(token, wire)
        self.assertNotIn(password, wire)
        self.secrets.update({token, body["csrf_token"]})
        return token, body["csrf_token"]

    def current_session_body(self, session):
        status, body, cookie = self.http("GET", f"{AUTH}/session", session=session)
        self.assertEqual(status, 200, body)
        self.assertIsNone(cookie)
        return body

    def create_organizer(self, login, name=None, kind="training_center"):
        status, body, cookie = self.http(
            "POST",
            ADMIN_ORGANIZERS,
            session=self.admin_session,
            body={
                "name": name or f"Вымышленный кабинет {login}",
                "kind": kind,
                "login": login,
                "password": self.organizer_password,
            },
        )
        self.assertEqual(status, 201, body)
        self.assertIsNone(cookie)
        self.assertEqual(body["login"], login)
        self.assertEqual(body["kind"], kind)
        self.assertTrue(body["enabled"])
        self.assertNotIn("password", body)
        return body

    def default_fields(self, **overrides):
        fields = {
            "title": f"Вымышленный курс {self.marker}",
            "theory_program": "Вымышленная теория эндодонтии",
            "practice_program": None,
            "lecturer": "Вымышленный лектор",
            "requirements": "Вымышленная базовая подготовка",
            "format": "online",
            "city_id": None,
            "tzid": None,
            "starts_at": self.local_start,
            "ends_at": self.local_end,
            "price_rub": "6500.00",
            "external_url": self.external_url,
            "direction_ids": [2],
            "level_ids": [1],
        }
        fields.update(overrides)
        return fields

    def create_and_publish(self, session, *, fields=None, publish=True):
        status, created, cookie = self.http("POST", ORGANIZER, session=session)
        self.assertEqual(status, 201, created)
        self.assertIsNone(cookie)
        self.assertEqual(set(created), DRAFT_FIELDS)
        self.assertEqual(set(created["status"]), STATUS_FIELDS)
        course_id = created["status"]["course_id"]
        self.assertEqual(
            created["status"],
            {
                "course_id": course_id,
                "revision": 1,
                "publication_state": "unpublished",
                "published_at": None,
            },
        )
        payload = {
            "expected_revision": created["status"]["revision"],
            **self.default_fields(**(fields or {})),
        }
        status, saved, cookie = self.http(
            "PATCH", f"{ORGANIZER}/{course_id}", session=session, body=payload
        )
        self.assertEqual(status, 200, saved)
        self.assertIsNone(cookie)
        self.assertEqual(saved["status"]["revision"], 2)
        result = {"course_id": course_id, "created": created, "saved": saved}
        if publish:
            status, published, cookie = self.http(
                "POST",
                f"{ORGANIZER}/{course_id}/publish",
                session=session,
                body={"expected_revision": saved["status"]["revision"]},
            )
            self.assertEqual(status, 200, published)
            self.assertIsNone(cookie)
            self.assertEqual(published["publication_state"], "published")
            self.assertTrue(published["published_at"].endswith("Z"))
            self.assertEqual(published["revision"], saved["status"]["revision"] + 1)
            result["published"] = published
        return result

    def search(self, **params):
        return self.http("GET", f"{CATALOG}?{urlencode(params, doseq=True)}")

    def assert_error(self, expected_status, code, method, path, **kwargs):
        status, body, cookie = self.http(method, path, **kwargs)
        self.assertEqual(status, expected_status, (method, path, body))
        self.assertEqual(set(body), {"error"})
        self.assertEqual(set(body["error"]), {"code", "message"})
        self.assertEqual(body["error"]["code"], code)
        self.assertTrue(body["error"]["message"])
        self.assertIsNone(cookie)
        return body

    def assert_log_is_safe(self):
        log = (self.directory / "acceptance.log").read_text(
            encoding="utf-8", errors="replace"
        )
        for secret in self.secrets:
            self.assertNotIn(secret, log, "application log revealed a secret")
        for detail in ("$argon2", self.dsn, "Traceback"):
            self.assertNotIn(detail, log, "application log revealed internals")

    def test_cli_admin_cabinet_publication_and_anonymous_card(self):
        organizer_account = self.create_organizer(
            f"{self.marker}-owner",
            name=f"Вымышленный учебный центр {self.marker}",
        )
        organizer = self.login(f"{self.marker}-owner", self.organizer_password)
        session_body = self.current_session_body(organizer)
        self.assertEqual(session_body["role"], "organizer")
        self.assertEqual(
            session_body["organizer_id"], organizer_account["organizer_id"]
        )

        lecturer_login = f"{self.marker}-lecturer"
        lecturer_account = self.create_organizer(lecturer_login, kind="lecturer")
        lecturer = self.login(lecturer_login, self.organizer_password)
        lecturer_session = self.current_session_body(lecturer)
        self.assertEqual(lecturer_session["role"], "organizer")
        self.assertEqual(
            lecturer_session["organizer_id"], lecturer_account["organizer_id"]
        )

        unpublished = self.create_and_publish(organizer, publish=False)
        course_id = unpublished["course_id"]
        saved = unpublished["saved"]
        self.assertEqual(saved["status"]["publication_state"], "unpublished")
        self.assertEqual(saved["data"]["external_url"], self.external_url)
        self.assertEqual(saved["data"]["tzid"], "Europe/Moscow")
        self.assertEqual(saved["data"]["price_rub"], "6500.00")
        self.assertIsNone(saved["data"]["practice_program"])
        self.assertEqual(set(saved["data"]["direction_ids"]), {2})
        self.assertEqual(set(saved["data"]["level_ids"]), {1})
        self.assertEqual(
            self.search(search=self.marker)[:2],
            (200, {"items": [], "next_cursor": None}),
        )
        self.assert_error(404, "not_found", "GET", f"{CATALOG}/{course_id}")

        status, published, cookie = self.http(
            "POST",
            f"{ORGANIZER}/{course_id}/publish",
            session=organizer,
            body={"expected_revision": saved["status"]["revision"]},
        )
        self.assertEqual(status, 200, published)
        self.assertIsNone(cookie)
        self.assertEqual(published["publication_state"], "published")

        status, options, _ = self.http("GET", f"{BASE}/filter-options")
        self.assertEqual(status, 200)
        self.assertIn({"id": 2, "name": "Эндодонтия"}, options["directions"])
        self.assertIn({"id": 1, "name": "Базовый"}, options["levels"])
        self.assertEqual(set(options["formats"]), {"offline", "online"})

        local_start = self.start.astimezone(MOSCOW)
        local_end = self.end.astimezone(MOSCOW)
        status, page, _ = self.search(
            search=self.marker,
            direction_ids=2,
            level_ids=1,
            format="online",
            date_from=local_start.date().isoformat(),
            date_to=local_end.date().isoformat(),
            min_price_rub="6500.00",
            max_price_rub="6500.00",
            tzid="Asia/Yekaterinburg",
            limit=100,
        )
        self.assertEqual(status, 200, page)
        self.assertEqual(len(page["items"]), 1)
        summary = page["items"][0]
        self.assertEqual(set(summary), SUMMARY_FIELDS)
        self.assertEqual(summary["course_id"], course_id)
        self.assertEqual(summary["title"], saved["data"]["title"])
        self.assertEqual(summary["levels"], ["Базовый"])
        self.assertEqual(summary["price_rub"], "6500.00")
        self.assertEqual(summary["source_tzid"], "Europe/Moscow")
        self.assertEqual(summary["display_tzid"], "Asia/Yekaterinburg")
        self.assertEqual(summary["format"], "online")
        self.assertIsNone(summary["city"])
        expected_start = self.start.astimezone(YEKATERINBURG).isoformat()
        expected_end = self.end.astimezone(YEKATERINBURG).isoformat()
        self.assertEqual(summary["starts_at"], expected_start)
        self.assertEqual(summary["ends_at"], expected_end)
        self.assertIsNone(page["next_cursor"])

        status, card, _ = self.http(
            "GET", f"{CATALOG}/{course_id}?tzid=Asia/Yekaterinburg"
        )
        self.assertEqual(status, 200, card)
        self.assertEqual(set(card), DETAIL_FIELDS)
        self.assertEqual(card["external_url"], self.external_url)
        self.assertEqual(card["directions"], ["Эндодонтия"])
        self.assertEqual(card["levels"], ["Базовый"])
        self.assertEqual(card["theory_program"], saved["data"]["theory_program"])
        self.assertIsNone(card["practice_program"])
        self.assertEqual(card["lecturer"], saved["data"]["lecturer"])
        self.assertEqual(card["requirements"], saved["data"]["requirements"])
        self.assertEqual(card["price_rub"], "6500.00")
        self.assertEqual(card["starts_at"], expected_start)
        self.assertEqual(card["ends_at"], expected_end)
        self.assertEqual(card["source_tzid"], "Europe/Moscow")
        self.assertEqual(card["display_tzid"], "Asia/Yekaterinburg")
        self.assert_log_is_safe()

    def test_moderation_block_permit_and_explicit_republish(self):
        account = self.create_organizer(f"{self.marker}-owner")
        organizer = self.login(f"{self.marker}-owner", self.organizer_password)
        published = self.create_and_publish(organizer)
        course_id = published["course_id"]
        revision = published["published"]["revision"]

        owner_id = self.organizer_id_for(organizer)
        status, moderation, _ = self.http(
            "GET",
            f"{ADMIN_COURSES}?organizer_id={owner_id}&limit=100",
            session=self.admin_session,
        )
        self.assertEqual(status, 200, moderation)
        items = {
            item["course_id"]: item
            for item in moderation["items"]
            if item["course_id"] == course_id
        }
        self.assertEqual(
            items[course_id],
            {
                "course_id": course_id,
                "organizer_id": owner_id,
                "revision": revision,
                "publication_state": "published",
                "title": f"Вымышленный курс {self.marker}",
                "organizer_name": account["name"],
            },
        )
        self.assertEqual(set(items[course_id]), MODERATION_FIELDS | {"title", "organizer_name"})

        status, blocked, cookie = self.http(
            "POST",
            f"{ADMIN_COURSES}/{course_id}/block",
            session=self.admin_session,
            body={"expected_revision": revision},
        )
        self.assertEqual(status, 200, blocked)
        self.assertIsNone(cookie)
        self.assertEqual(blocked["publication_state"], "blocked")
        self.assertEqual(blocked["revision"], revision + 1)
        self.assertEqual(
            self.search(search=self.marker)[:2],
            (200, {"items": [], "next_cursor": None}),
        )
        self.assert_error(404, "not_found", "GET", f"{CATALOG}/{course_id}")

        self.assert_error(
            409,
            "publication_blocked",
            "POST",
            f"{ORGANIZER}/{course_id}/publish",
            session=organizer,
            body={"expected_revision": blocked["revision"]},
        )
        status, refused, _ = self.http(
            "GET", f"{ORGANIZER}/{course_id}", session=organizer
        )
        self.assertEqual(status, 200)
        self.assertEqual(refused["status"]["publication_state"], "blocked")
        self.assertEqual(refused["status"]["revision"], blocked["revision"])
        self.assertEqual(
            self.search(search=self.marker)[:2],
            (200, {"items": [], "next_cursor": None}),
        )

        status, permitted, cookie = self.http(
            "POST",
            f"{ADMIN_COURSES}/{course_id}/permit-publication",
            session=self.admin_session,
            body={"expected_revision": blocked["revision"]},
        )
        self.assertEqual(status, 200, permitted)
        self.assertIsNone(cookie)
        self.assertEqual(permitted["publication_state"], "unpublished")
        self.assertEqual(permitted["revision"], blocked["revision"] + 1)
        self.assertEqual(
            self.search(search=self.marker)[:2],
            (200, {"items": [], "next_cursor": None}),
        )
        self.assert_error(404, "not_found", "GET", f"{CATALOG}/{course_id}")

        status, republished, cookie = self.http(
            "POST",
            f"{ORGANIZER}/{course_id}/publish",
            session=organizer,
            body={"expected_revision": permitted["revision"]},
        )
        self.assertEqual(status, 200, republished)
        self.assertIsNone(cookie)
        self.assertEqual(republished["publication_state"], "published")
        self.assertEqual(republished["revision"], permitted["revision"] + 1)
        status, page, _ = self.search(search=self.marker)
        self.assertEqual(status, 200)
        self.assertEqual([item["course_id"] for item in page["items"]], [course_id])
        status, card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200)
        self.assertEqual(card["external_url"], self.external_url)

        self.assert_error(
            403,
            "forbidden",
            "GET",
            f"{ADMIN_COURSES}?organizer_id={owner_id}",
            session=organizer,
        )
        self.assert_error(
            403, "forbidden", "POST", ORGANIZER, session=self.admin_session
        )
        self.assert_log_is_safe()

    def organizer_id_for(self, session):
        body = self.current_session_body(session)
        return body["organizer_id"]

    def test_access_revocation_and_password_change_end_sessions(self):
        account = self.create_organizer(f"{self.marker}-owner")
        organizer_id = account["organizer_id"]
        first = self.login(f"{self.marker}-owner", self.organizer_password)
        second = self.login(f"{self.marker}-owner", self.organizer_password)
        published = self.create_and_publish(first)
        course_id = published["course_id"]
        status, page, _ = self.search(search=self.marker)
        self.assertEqual(status, 200)
        self.assertEqual([item["course_id"] for item in page["items"]], [course_id])

        status, disabled, cookie = self.http(
            "PATCH",
            f"{ADMIN_ORGANIZERS}/{organizer_id}/access",
            session=self.admin_session,
            body={"enabled": False},
        )
        self.assertEqual(status, 200, disabled)
        self.assertIsNone(cookie)
        self.assertFalse(disabled["enabled"])
        self.assertEqual(disabled["organizer_id"], organizer_id)
        for session in (first, second):
            self.assert_error(
                401, "authentication_required", "GET", ORGANIZER, session=session
            )
        self.assertIsNone(
            self.login(f"{self.marker}-owner", self.organizer_password, expected=401)
        )
        self.assertEqual(
            self.search(search=self.marker)[:2],
            (200, {"items": [], "next_cursor": None}),
        )
        self.assert_error(404, "not_found", "GET", f"{CATALOG}/{course_id}")

        status, enabled, cookie = self.http(
            "PATCH",
            f"{ADMIN_ORGANIZERS}/{organizer_id}/access",
            session=self.admin_session,
            body={"enabled": True},
        )
        self.assertEqual(status, 200, enabled)
        self.assertIsNone(cookie)
        self.assertTrue(enabled["enabled"])
        for session in (first, second):
            self.assert_error(
                401, "authentication_required", "GET", ORGANIZER, session=session
            )
        self.assertEqual(
            self.search(search=self.marker)[:2],
            (200, {"items": [], "next_cursor": None}),
        )
        self.assert_error(404, "not_found", "GET", f"{CATALOG}/{course_id}")

        restored = self.login(f"{self.marker}-owner", self.organizer_password)
        status, draft, _ = self.http(
            "GET", f"{ORGANIZER}/{course_id}", session=restored
        )
        self.assertEqual(status, 200, draft)
        self.assertEqual(draft["status"]["publication_state"], "unpublished")
        self.assertEqual(draft["data"]["title"], published["saved"]["data"]["title"])
        self.assertEqual(
            self.search(search=self.marker)[:2],
            (200, {"items": [], "next_cursor": None}),
        )
        status, republished, _ = self.http(
            "POST",
            f"{ORGANIZER}/{course_id}/publish",
            session=restored,
            body={"expected_revision": draft["status"]["revision"]},
        )
        self.assertEqual(status, 200, republished)
        self.assertEqual(republished["publication_state"], "published")
        status, page, _ = self.search(search=self.marker)
        self.assertEqual([item["course_id"] for item in page["items"]], [course_id])

        extra = self.login(f"{self.marker}-owner", self.organizer_password)
        status, _, cookie = self.http(
            "PATCH",
            f"{ADMIN_ORGANIZERS}/{organizer_id}/password",
            session=self.admin_session,
            body={"password": self.new_password},
        )
        self.assertEqual(status, 204)
        self.assertIsNone(cookie)
        self.passwords.add(self.new_password)
        self.secrets.add(self.new_password)
        for session in (restored, extra):
            self.assert_error(
                401, "authentication_required", "GET", ORGANIZER, session=session
            )
        self.assertIsNone(
            self.login(f"{self.marker}-owner", self.organizer_password, expected=401)
        )
        changed = self.login(f"{self.marker}-owner", self.new_password)
        self.assertEqual(
            self.current_session_body(changed)["organizer_id"], organizer_id
        )
        status, page, _ = self.search(search=self.marker)
        self.assertEqual([item["course_id"] for item in page["items"]], [course_id])
        status, card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200)
        self.assertEqual(card["external_url"], self.external_url)
        self.assert_log_is_safe()

    def test_foreign_cabinet_and_admin_role_refusals_preserve_state(self):
        first = self.create_organizer(f"{self.marker}-first")
        self.create_organizer(f"{self.marker}-second")
        owner = self.login(f"{self.marker}-first", self.organizer_password)
        other = self.login(f"{self.marker}-second", self.organizer_password)
        published = self.create_and_publish(owner)
        course_id = published["course_id"]
        owner_id = first["organizer_id"]
        revision = published["published"]["revision"]

        for method, path in (
            ("GET", ORGANIZER),
            ("GET", f"{ADMIN_ORGANIZERS}?organizer_id={owner_id}"),
        ):
            with self.subTest(role="anonymous", path=path):
                self.assert_error(401, "authentication_required", method, path)
        status, other_list, _ = self.http("GET", ORGANIZER, session=other)
        self.assertEqual((status, other_list), (200, {"items": []}))
        status, before_owner, _ = self.http(
            "GET", f"{ORGANIZER}/{course_id}", session=owner
        )
        self.assertEqual(status, 200)
        status, before_card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200)
        status, before_page, _ = self.search(search=self.marker)
        self.assertEqual(status, 200)
        status, before_moderation, _ = self.http(
            "GET",
            f"{ADMIN_COURSES}?organizer_id={owner_id}&limit=100",
            session=self.admin_session,
        )
        self.assertEqual(status, 200)

        foreign_patch = {
            "expected_revision": revision,
            **self.default_fields(
                title=f"Чужая вымышленная правка {self.marker}",
                external_url="https://other.example.invalid/changed",
            ),
        }
        for method, path, body in (
            ("GET", f"{ORGANIZER}/{course_id}", None),
            ("PATCH", f"{ORGANIZER}/{course_id}", foreign_patch),
            (
                "POST",
                f"{ORGANIZER}/{course_id}/publish",
                {"expected_revision": revision},
            ),
            (
                "POST",
                f"{ORGANIZER}/{course_id}/unpublish",
                {"expected_revision": revision},
            ),
        ):
            with self.subTest(method=method, role="other organizer"):
                self.assert_error(
                    404, "not_found", method, path, session=other, body=body
                )
        with self.subTest(role="organizer in admin route"):
            self.assert_error(
                403,
                "forbidden",
                "GET",
                f"{ADMIN_ORGANIZERS}?organizer_id={owner_id}",
                session=owner,
            )
            self.assert_error(
                403,
                "forbidden",
                "POST",
                f"{ADMIN_COURSES}/{course_id}/block",
                session=owner,
                body={"expected_revision": revision},
            )
        for method, path, body in (
            ("GET", ORGANIZER, None),
            ("GET", f"{ORGANIZER}/{course_id}", None),
            ("PATCH", f"{ORGANIZER}/{course_id}", foreign_patch),
            (
                "POST",
                f"{ORGANIZER}/{course_id}/publish",
                {"expected_revision": revision},
            ),
        ):
            with self.subTest(method=method, role="admin in organizer route"):
                self.assert_error(
                    403,
                    "forbidden",
                    method,
                    path,
                    session=self.admin_session,
                    body=body,
                )

        status, after_owner, _ = self.http(
            "GET", f"{ORGANIZER}/{course_id}", session=owner
        )
        self.assertEqual(status, 200)
        self.assertEqual(after_owner, before_owner)
        status, after_card, _ = self.http("GET", f"{CATALOG}/{course_id}")
        self.assertEqual(status, 200)
        self.assertEqual(after_card, before_card)
        self.assertEqual(after_card["external_url"], self.external_url)
        status, after_page, _ = self.search(search=self.marker)
        self.assertEqual(status, 200)
        self.assertEqual(after_page, before_page)
        self.assertEqual(
            [item["course_id"] for item in after_page["items"]], [course_id]
        )
        status, after_moderation, _ = self.http(
            "GET",
            f"{ADMIN_COURSES}?organizer_id={owner_id}&limit=100",
            session=self.admin_session,
        )
        self.assertEqual(status, 200)
        self.assertEqual(after_moderation, before_moderation)
        self.assert_log_is_safe()

    def test_visibility_expiry_midnight_in_source_zone_for_list_and_card(self):
        self.create_organizer(f"{self.marker}-owner")
        owner = self.login(f"{self.marker}-owner", self.organizer_password)
        offline_url = (
            f"https://пример.invalid/Очный-Курс-{self.marker}?src=%D0%B0&Ref=Off#Часть"
        )
        online_url = (
            f"https://пример.invalid/Онлайн-Курс-{self.marker}?src=%D0%B0&Ref=On#Часть"
        )
        offline = self.create_and_publish(
            owner,
            fields={
                "title": f"Очный вымышленный курс {self.marker}",
                "format": "offline",
                "city_id": 8,
                "tzid": None,
                "starts_at": "2027-02-19T09:00:00+03:00",
                "ends_at": "2027-02-20T12:00:00+03:00",
                "price_rub": "7100.00",
                "external_url": offline_url,
            },
        )
        online = self.create_and_publish(
            owner,
            fields={
                "title": f"Онлайн-вымышленный курс {self.marker}",
                "format": "online",
                "city_id": None,
                "tzid": "Asia/Yekaterinburg",
                "starts_at": "2027-02-19T10:00:00+05:00",
                "ends_at": "2027-02-20T10:00:00+05:00",
                "price_rub": "7200.00",
                "external_url": online_url,
            },
        )
        offline_id = offline["course_id"]
        online_id = online["course_id"]
        self.assertEqual(offline["saved"]["data"]["tzid"], "Europe/Moscow")
        self.assertEqual(online["saved"]["data"]["tzid"], "Asia/Yekaterinburg")
        expected_instants = {
            offline_id: (
                datetime.fromisoformat("2027-02-19T09:00:00+03:00"),
                datetime.fromisoformat("2027-02-20T12:00:00+03:00"),
            ),
            online_id: (
                datetime.fromisoformat("2027-02-19T10:00:00+05:00"),
                datetime.fromisoformat("2027-02-20T10:00:00+05:00"),
            ),
        }
        source_zones = {
            offline_id: "Europe/Moscow",
            online_id: "Asia/Yekaterinburg",
        }
        urls = {offline_id: offline_url, online_id: online_url}

        def list_ids(tzid):
            status, page, _ = self.search(search=self.marker, tzid=tzid, limit=100)
            self.assertEqual(status, 200, page)
            for item in page["items"]:
                self.assertEqual(item["display_tzid"], tzid)
                start, end = expected_instants[item["course_id"]]
                self.assertEqual(
                    datetime.fromisoformat(item["starts_at"]).astimezone(timezone.utc),
                    start.astimezone(timezone.utc),
                )
                self.assertEqual(
                    datetime.fromisoformat(item["ends_at"]).astimezone(timezone.utc),
                    end.astimezone(timezone.utc),
                )
            return {item["course_id"] for item in page["items"]}

        def read_card(course_id, tzid):
            return self.http("GET", f"{CATALOG}/{course_id}?tzid={tzid}")

        # Past both course end times, but before midnight in either source zone.
        self.clock(datetime.fromisoformat("2027-02-20T18:59:59.999999+00:00"))
        for tzid in ("Europe/Moscow", "America/New_York", "Asia/Tokyo"):
            self.assertEqual(list_ids(tzid), {offline_id, online_id})
            for course_id in (offline_id, online_id):
                status, card, _ = read_card(course_id, tzid)
                self.assertEqual(status, 200, card)
                self.assertEqual(card["source_tzid"], source_zones[course_id])
                self.assertEqual(card["display_tzid"], tzid)
                self.assertEqual(card["external_url"], urls[course_id])

        # Midnight after 20.02.2027 in Asia/Yekaterinburg (UTC+5).
        self.clock(datetime.fromisoformat("2027-02-20T19:00:00+00:00"))
        for tzid in ("Europe/Moscow", "America/New_York", "Asia/Tokyo"):
            self.assertEqual(list_ids(tzid), {offline_id})
            self.assert_error(
                404, "not_found", "GET", f"{CATALOG}/{online_id}?tzid={tzid}"
            )
            status, card, _ = read_card(offline_id, tzid)
            self.assertEqual(status, 200, card)
            self.assertEqual(card["external_url"], offline_url)

        self.clock(datetime.fromisoformat("2027-02-20T20:59:59.999999+00:00"))
        for tzid in ("Europe/Moscow", "America/New_York", "Asia/Tokyo"):
            self.assertEqual(list_ids(tzid), {offline_id})
            status, card, _ = read_card(offline_id, tzid)
            self.assertEqual(status, 200, card)

        # Midnight after 20.02.2027 in Europe/Moscow (UTC+3).
        self.clock(datetime.fromisoformat("2027-02-20T21:00:00+00:00"))
        for tzid in ("Europe/Moscow", "America/New_York", "Asia/Tokyo"):
            self.assertEqual(list_ids(tzid), set())
            for course_id in (offline_id, online_id):
                self.assert_error(
                    404, "not_found", "GET", f"{CATALOG}/{course_id}?tzid={tzid}"
                )
        self.assert_log_is_safe()


if __name__ == "__main__":
    unittest.main()
