"""Browser authentication via real HTTP against a private PostgreSQL database."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import re
import subprocess
import sys
from threading import Barrier
import time
from unittest.mock import patch

import sqlalchemy as sa
from fastapi import Request

from dentcourse import access
from dentcourse.api import BrowserCookie, app, transaction
from dentcourse.auth_http import SESSION_COOKIE, require_cookie, require_session
from dentcourse.db import create_db_engine
from dentcourse.login_limits import failures
from dentcourse.models import Session
from test_t05_api import PostgreSQLHttpTests


ORIGIN = "https://courses.example.invalid"
PASSWORD = "synthetic-fixture-password"
AUTH = "/api/v1/auth"


def fixture_app():
    @app.get("/test/admin")
    def check_admin(request: Request, cookie: BrowserCookie):
        token = require_cookie(cookie)
        with transaction(request) as connection:
            principal = require_session(connection, token, role="admin")
        return {"role": principal.role}

    return app


class AuthHttpTests(PostgreSQLHttpTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.update(
            DENTCOURSE_AUTH_ORIGIN=ORIGIN,
            DENTCOURSE_AUTH_LOGIN_FAILURES="2",
            DENTCOURSE_AUTH_IP_FAILURES="3",
            DENTCOURSE_AUTH_LOGIN_WINDOW_SECONDS="900",
            DENTCOURSE_AUTH_IP_WINDOW_SECONDS="900",
        )
        cls.servers = [
            cls.start_tcp("dentcourse.api:app", "production"),
            cls.start_tcp("test_t06_auth_api:fixture_app", "role", "--factory"),
        ]

    @classmethod
    def start_tcp(cls, target, name, *extra):
        log = cls.directory / f"{name}.log"
        with log.open("w") as handle:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    target,
                    "--app-dir",
                    "tests",
                    "--port",
                    "0",
                    "--no-proxy-headers",
                    "--no-access-log",
                    *extra,
                ],
                env=cls.env,
                stdout=handle,
                stderr=subprocess.STDOUT,
            )
        cls.addClassCleanup(cls.stop_http, process)
        for _ in range(100):
            output = log.read_text()
            match = re.search(r"http://127\.0\.0\.1:(\d+)", output)
            if match is not None:
                return int(match[1])
            if process.poll() is not None:
                break
            time.sleep(0.05)
        raise RuntimeError(log.read_text())

    def setUp(self):
        with patch.dict("os.environ", {"DATABASE_URL": self.dsn}):
            self.engine = create_db_engine()
        self.addCleanup(self.engine.dispose)
        admin_name = f"admin-{self._testMethodName}"
        self.organizer = f"organizer-{self._testMethodName}"
        self.admin = admin_name
        with self.engine.begin() as connection:
            connection.execute(failures.delete())
            self.admin_account = access.create_admin(connection, admin_name, PASSWORD)
            self.admin_token = access.sign_in(connection, admin_name, PASSWORD)
            self.organizer_account = access.create_organizer(
                connection,
                admin_token=self.admin_token,
                name="Вымышленный организатор",
                kind="lecturer",
                login=self.organizer,
                password=PASSWORD,
            )

    def http(
        self, method, path, *, body=None, headers=None, peer="127.0.0.1", worker=0
    ):
        connection = HTTPConnection(
            "127.0.0.1", self.servers[worker], timeout=8, source_address=(peer, 0)
        )
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            raw = response.read()
            return (
                response.status,
                json.loads(raw) if raw else None,
                dict(response.getheaders()),
            )
        finally:
            connection.close()

    def login(self, login=None, password=PASSWORD, *, headers=None, **options):
        return self.http(
            "POST",
            f"{AUTH}/login",
            body=json.dumps({"login": login or self.organizer, "password": password}),
            headers={
                "Content-Type": "application/json",
                "Origin": ORIGIN,
                **(headers or {}),
            },
            **options,
        )

    def sign_in(self, login=None, **options):
        status, body, headers = self.login(login, **options)
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        cookie = SimpleCookie(headers["set-cookie"])[SESSION_COOKIE]
        self.assertTrue(cookie["secure"])
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"].lower(), "lax")
        self.assertEqual(cookie["path"], "/")
        self.assertEqual(cookie["max-age"], "28800")
        self.assertFalse(cookie["domain"])
        self.assertNotIn(cookie.value, json.dumps(body))
        self.assertEqual(set(body), {"role", "organizer_id", "csrf_token"})
        return cookie.value, body

    def session(self, token=None, **options):
        headers = {} if token is None else {"Cookie": f"{SESSION_COOKIE}={token}"}
        return self.http("GET", f"{AUTH}/session", headers=headers, **options)

    def logout(self, token, *, csrf=None, origin=ORIGIN):
        headers = {"Cookie": f"{SESSION_COOKIE}={token}"}
        if csrf is not None:
            headers["X-CSRF-Token"] = csrf
        if origin is not None:
            headers["Origin"] = origin
        return self.http("POST", f"{AUTH}/logout", headers=headers)

    def session_row(self, token):
        with self.engine.connect() as connection:
            return connection.execute(
                sa.select(Session.last_seen_at, Session.revoked_at).where(
                    Session.token_digest == sha256(token.encode("ascii")).digest()
                )
            ).one()

    def assert_error(self, result, status, code):
        actual, body, headers = result
        self.assertEqual(actual, status)
        self.assertEqual(body["error"]["code"], code)
        self.assertEqual(set(body), {"error"})
        self.assertEqual(set(body["error"]), {"code", "message"})
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertNotIn("set-cookie", headers)
        return headers

    def test_self_registration_is_closed_and_existing_buyer_can_sign_in(self):
        buyer = "existing-buyer"
        with self.engine.begin() as connection:
            password_hash = connection.scalar(
                sa.select(access.accounts.c.password_hash).where(
                    access.accounts.c.id == self.admin_account.account_id
                )
            )
            connection.execute(
                sa.insert(access.accounts).values(
                    login=buyer, password_hash=password_hash, role="buyer"
                )
            )
            account_count = sa.select(sa.func.count()).select_from(access.accounts)
            before = connection.scalar(account_count)

        result = self.http(
            "POST",
            f"{AUTH}/register",
            body=json.dumps({"password": PASSWORD}),
            headers={"Content-Type": "application/json", "Origin": ORIGIN},
        )
        self.assert_error(result, 404, "not_found")
        with self.engine.connect() as connection:
            self.assertEqual(connection.scalar(account_count), before)

        token, session = self.sign_in(buyer)
        self.assertEqual(session["role"], "buyer")
        self.assertIsNone(session["organizer_id"])
        self.assertEqual(self.session(token)[0], 200)
        for path in ("/api/v1/admin/analytics", "/api/v1/organizer/courses"):
            self.assert_error(
                self.http("GET", path, headers={"Cookie": f"{SESSION_COOKIE}={token}"}),
                403,
                "forbidden",
            )

    def test_login_formats_origin_private_session_and_roles(self):
        self.assert_error(self.session(), 401, "authentication_required")
        self.assert_error(
            self.login(headers={"Origin": "https://other.example.invalid"}),
            403,
            "origin_forbidden",
        )
        self.assert_error(
            self.http(
                "POST",
                f"{AUTH}/login",
                headers={"Content-Type": "application/json"},
                body="{}",
            ),
            403,
            "origin_forbidden",
        )
        self.assert_error(
            self.login(headers={"Content-Type": "text/plain"}),
            415,
            "unsupported_media_type",
        )
        self.assert_error(
            self.http(
                "POST",
                f"{AUTH}/login",
                headers={"Content-Type": "application/json", "Origin": ORIGIN},
                body=" " * (64 * 1024 + 1),
            ),
            413,
            "request_too_large",
        )
        self.assert_error(
            self.http(
                "POST",
                f"{AUTH}/login",
                headers={"Content-Type": "application/json", "Origin": ORIGIN},
                body='{"login": 123, "password": "synthetic-invalid-body"}',
            ),
            422,
            "validation_error",
        )
        with self.engine.connect() as connection:
            self.assertEqual(
                connection.scalar(sa.select(sa.func.count()).select_from(failures)), 0
            )

        organizer, org_view = self.sign_in()
        admin, admin_view = self.sign_in(self.admin)
        self.assertEqual(
            (org_view["role"], org_view["organizer_id"]),
            ("organizer", self.organizer_account.organizer_id),
        )
        self.assertEqual(
            (admin_view["role"], admin_view["organizer_id"]), ("admin", None)
        )
        self.assertNotEqual(org_view["csrf_token"], admin_view["csrf_token"])
        status, restored, headers = self.session(organizer, worker=1)
        self.assertEqual(
            (status, restored, headers["cache-control"]), (200, org_view, "no-store")
        )
        prior = self.session_row(organizer)
        self.assert_error(
            self.http(
                "GET",
                "/test/admin",
                worker=1,
                headers={"Cookie": f"{SESSION_COOKIE}={organizer}"},
            ),
            403,
            "forbidden",
        )
        self.assertEqual(self.session_row(organizer), prior)
        self.assertEqual(
            self.http(
                "GET",
                "/test/admin",
                worker=1,
                headers={"Cookie": f"{SESSION_COOKIE}={admin}"},
            )[:2],
            (200, {"role": "admin"}),
        )
        for name in ("production", "role"):
            log = (self.directory / f"{name}.log").read_text()
            for value in (
                organizer,
                admin,
                org_view["csrf_token"],
                PASSWORD,
                self.organizer,
                "synthetic-invalid-body",
            ):
                self.assertNotIn(value, log)

    def test_csrf_denials_do_not_touch_session_and_logout_revokes_only_current(self):
        first, first_view = self.sign_in()
        second, second_view = self.sign_in(worker=1)
        self.assertNotEqual(first, second)
        prior = self.session_row(first)
        for csrf, origin, error in (
            (first_view["csrf_token"], None, "origin_forbidden"),
            (
                first_view["csrf_token"],
                "https://other.example.invalid",
                "origin_forbidden",
            ),
            (None, ORIGIN, "csrf_invalid"),
            (second_view["csrf_token"], ORIGIN, "csrf_invalid"),
        ):
            self.assert_error(self.logout(first, csrf=csrf, origin=origin), 403, error)
            self.assertEqual(self.session_row(first), prior)

        status, body, headers = self.logout(first, csrf=first_view["csrf_token"])
        self.assertEqual(
            (status, body, headers["cache-control"]), (204, None, "no-store")
        )
        cleared = SimpleCookie(headers["set-cookie"])[SESSION_COOKIE]
        self.assertEqual((cleared.value, cleared["max-age"]), ("", "0"))
        self.assertTrue(cleared["secure"] and cleared["httponly"])
        self.assertEqual((cleared["samesite"].lower(), cleared["path"]), ("lax", "/"))
        self.assertIsNotNone(self.session_row(first).revoked_at)
        self.assert_error(self.session(first), 401, "authentication_required")
        self.assert_error(
            self.logout(first, csrf=first_view["csrf_token"]),
            401,
            "authentication_required",
        )
        self.assertEqual(self.session(second)[:2], (200, second_view))

    def test_idle_and_absolute_boundaries_for_each_role(self):
        def place(token, *, created, seen):
            with self.engine.begin() as connection:
                connection.execute(
                    sa.update(Session)
                    .where(
                        Session.token_digest == sha256(token.encode("ascii")).digest()
                    )
                    .values(created_at=created, last_seen_at=seen)
                )

        for login, idle in ((self.organizer, 60), (self.admin, 30)):
            token, _ = self.sign_in(login)
            now = datetime.now(timezone.utc)
            idle_limit = timedelta(minutes=idle)
            place(
                token,
                created=now - timedelta(hours=2),
                seen=now - idle_limit + timedelta(seconds=5),
            )
            before = self.session_row(token)
            self.assertEqual(self.session(token)[0], 200)
            self.assertGreater(
                self.session_row(token).last_seen_at, before.last_seen_at
            )
            now = datetime.now(timezone.utc)
            place(token, created=now - timedelta(hours=2), seen=now - idle_limit)
            self.assert_error(self.session(token), 401, "authentication_required")
            now = datetime.now(timezone.utc)
            place(
                token, created=now - timedelta(hours=8) + timedelta(seconds=5), seen=now
            )
            self.assertEqual(self.session(token)[0], 200)
            now = datetime.now(timezone.utc)
            place(token, created=now - timedelta(hours=8), seen=now)
            self.assert_error(self.session(token), 401, "authentication_required")

    def test_password_change_disabling_and_same_login_failure(self):
        first, _ = self.sign_in()
        second, _ = self.sign_in()
        with self.engine.begin() as connection:
            access.change_organizer_password(
                connection,
                admin_token=self.admin_token,
                account_id=self.organizer_account.account_id,
                password="synthetic-replacement-password",
            )
        for token in (first, second):
            self.assert_error(self.session(token), 401, "authentication_required")
        wrong = self.login()
        unknown = self.login("synthetic-unknown-account")
        self.assert_error(wrong, 401, "invalid_credentials")
        self.assert_error(unknown, 401, "invalid_credentials")
        self.assertEqual(wrong[1], unknown[1])
        third, _ = self.sign_in_new_password("127.0.0.2")
        fourth, _ = self.sign_in_new_password("127.0.0.3")
        with self.engine.begin() as connection:
            access.set_organizer_enabled(
                connection,
                admin_token=self.admin_token,
                account_id=self.organizer_account.account_id,
                enabled=False,
            )
        for token in (third, fourth):
            self.assert_error(self.session(token), 401, "authentication_required")
        denied = self.login(password="synthetic-replacement-password", peer="127.0.0.4")
        self.assert_error(denied, 401, "invalid_credentials")
        self.assertEqual(denied[1], unknown[1])

    def sign_in_new_password(self, peer):
        status, body, headers = self.login(
            password="synthetic-replacement-password", peer=peer
        )
        self.assertEqual(status, 200)
        return SimpleCookie(headers["set-cookie"])[SESSION_COOKIE].value, body

    def test_concurrent_limits_across_processes_and_independent_keys(self):
        barrier = Barrier(4)

        def fail(index):
            barrier.wait(timeout=5)
            return self.login(
                self.organizer.upper() if index % 2 else f" {self.organizer} ",
                password="synthetic-wrong-password",
                peer=f"127.0.0.{index + 2}",
                worker=index % 2,
            )

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(fail, range(4)))
        self.assertEqual(sorted(result[0] for result in results), [401, 401, 429, 429])
        for result in results:
            if result[0] == 429:
                headers = self.assert_error(result, 429, "rate_limited")
                self.assertTrue(1 <= int(headers["retry-after"]) <= 900)
        self.assertEqual(self.login(self.admin, peer="127.0.0.3")[0], 200)

        barrier = Barrier(5)

        def fail_same_ip(index):
            barrier.wait(timeout=5)
            return self.login(
                f"synthetic-unknown-{index}",
                peer="127.0.0.20",
                worker=index % 2,
                headers={
                    "X-Forwarded-For": f"192.0.2.{index + 1}",
                    "Forwarded": "for=192.0.2.1",
                },
            )

        with ThreadPoolExecutor(max_workers=5) as executor:
            results = list(executor.map(fail_same_ip, range(5)))
        self.assertEqual(
            sorted(result[0] for result in results), [401, 401, 401, 429, 429]
        )
        self.assertEqual(self.login(self.admin, peer="127.0.0.21")[0], 200)
        self.assert_error(
            self.login(self.admin, peer="127.0.0.20"), 429, "rate_limited"
        )
        with self.engine.begin() as connection:
            self.assertEqual(
                connection.scalar(sa.select(sa.func.count()).select_from(failures)), 5
            )
            connection.execute(
                failures.update().values(
                    failed_at=sa.func.clock_timestamp()
                    - sa.text("interval '15 minutes'")
                )
            )
        self.assertEqual(self.login(self.organizer, peer="127.0.0.20")[0], 200)
        with self.engine.connect() as connection:
            self.assertEqual(
                connection.scalar(sa.select(sa.func.count()).select_from(failures)), 0
            )

    def test_database_failure_is_not_an_invalid_login_and_recovers(self):
        self.stop_database()
        try:
            self.assert_error(self.login(), 503, "database_unavailable")
        finally:
            self.start_database()
        self.sign_in()

    def test_failed_login_write_rolls_back_and_releases_both_limits(self):
        with self.engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE login_failures ADD CONSTRAINT test_reject_write CHECK (false) NOT VALID"
            )
        try:
            self.assert_error(
                self.login(password="synthetic-invalid"), 500, "database_error"
            )
            with self.engine.connect() as connection:
                self.assertEqual(
                    connection.scalar(sa.select(sa.func.count()).select_from(failures)),
                    0,
                )
        finally:
            with self.engine.begin() as connection:
                connection.exec_driver_sql(
                    "ALTER TABLE login_failures DROP CONSTRAINT test_reject_write"
                )
        self.assert_error(
            self.login(password="synthetic-invalid", worker=1),
            401,
            "invalid_credentials",
        )
        self.sign_in()
