"""HTTP checks on Uvicorn and an isolated PostgreSQL instance."""

from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from dentcourse.api import app, transaction
from dentcourse.http_models import MAX_HTTP_ID, JsonId, UrlId


class ProbeBody(BaseModel):
    record_id: JsonId
    label: str


def fixture_app() -> FastAPI:
    """Mount HTTP probes only in the separate test process."""

    @app.post("/probe/{record_id}")
    def write_probe(record_id: UrlId, payload: ProbeBody, request: Request):
        with transaction(request) as connection:
            connection.execute(
                text("INSERT INTO http_probe VALUES (:id, :label)"),
                {"id": payload.record_id, "label": payload.label},
            )
            if payload.record_id != record_id:
                raise HTTPException(404, detail="synthetic private probe detail")
        return {"id": record_id}

    return app


class UnixHTTPConnection(HTTPConnection):
    def __init__(self, path: Path):
        super().__init__("localhost", timeout=5)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


@unittest.skipUnless(
    os.environ.get("DENTCOURSE_TEST_PG_BIN"),
    "Set DENTCOURSE_TEST_PG_BIN to run isolated PostgreSQL HTTP tests",
)
class PostgreSQLHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = TemporaryDirectory(prefix="dentcourse-http-", dir="/tmp")
        cls.addClassCleanup(scratch.cleanup)
        cls.directory = Path(scratch.name)
        cls.pg_bin = Path(os.environ["DENTCOURSE_TEST_PG_BIN"])
        cls.pg_socket_dir = cls.directory / "pg"
        cls.pg_socket_dir.mkdir()
        cls.pg_data = cls.directory / "data"
        cls.dsn = f"postgresql://dentcourse@/postgres?host={cls.pg_socket_dir}"
        cls.env = {**os.environ, "DATABASE_URL": cls.dsn}
        cls.pg(
            "initdb",
            "-D",
            str(cls.pg_data),
            "-U",
            "dentcourse",
            "-A",
            "trust",
            "--locale=C.UTF-8",
            "--encoding=UTF8",
        )
        cls.start_database()
        cls.addClassCleanup(cls.stop_database)
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=cls.env,
            check=True,
        )

    @classmethod
    def pg(cls, command, *args, check=True):
        result = subprocess.run(
            [str(cls.pg_bin / command), *args],
            env=cls.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=15,
        )
        if check and result.returncode:
            raise RuntimeError(
                result.stdout + (cls.directory / "postgres.log").read_text()
            )
        return result

    @classmethod
    def start_database(cls):
        cls.pg(
            "pg_ctl",
            "-D",
            str(cls.pg_data),
            "-l",
            str(cls.directory / "postgres.log"),
            "-o",
            f"-c listen_addresses='' -k {cls.pg_socket_dir} "
            "-c log_parameter_max_length=0 -c log_error_verbosity=terse",
            "-w",
            "start",
        )

    @classmethod
    def stop_database(cls):
        cls.pg(
            "pg_ctl", "-D", str(cls.pg_data), "-m", "fast", "-w", "stop", check=False
        )

    @classmethod
    def start_http(cls, target, sock, *extra):
        log = sock.with_suffix(".log")
        with log.open("w") as handle:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    target,
                    "--app-dir",
                    "tests",
                    "--uds",
                    str(sock),
                    "--no-access-log",
                    *extra,
                ],
                env=cls.env,
                stdout=handle,
                stderr=subprocess.STDOUT,
            )
        cls.addClassCleanup(cls.stop_http, process)
        for _ in range(100):
            if process.poll() is not None:
                break
            try:
                cls.request("GET", "/api/v1/health/live", sock=sock)
            except OSError:
                time.sleep(0.05)
            else:
                return
        raise RuntimeError(log.read_text())

    @staticmethod
    def stop_http(process):
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    @classmethod
    def request(cls, method, url, *, body=None, sock=None):
        sock = cls.production_socket if sock is None else sock
        with closing(UnixHTTPConnection(sock)) as conn:
            if body is None:
                conn.request(method, url)
            else:
                conn.request(
                    method, url, json.dumps(body), {"Content-Type": "application/json"}
                )
            response = conn.getresponse()
            return (
                response.status,
                json.loads(response.read()),
                response.getheader("Cache-Control"),
            )


class HttpTests(PostgreSQLHttpTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.production_socket = cls.directory / "http.sock"
        cls.fixture_socket = cls.directory / "fixture.sock"
        cls.start_http("dentcourse.api:app", cls.production_socket)
        cls.start_http("test_t05_api:fixture_app", cls.fixture_socket, "--factory")

    def assert_state(self, ready_code, ready_body):
        self.assertEqual(
            self.request("GET", "/api/v1/health/live"),
            (200, {"status": "live"}, "no-store"),
        )
        self.assertEqual(
            self.request("GET", "/api/v1/health/ready"),
            (ready_code, ready_body, "no-store"),
        )

    def test_health_recovers_without_restarting_http(self):
        self.assert_state(200, {"status": "ready"})
        self.stop_database()
        try:
            self.assert_state(
                503,
                {
                    "error": {
                        "code": "database_unavailable",
                        "message": "База данных временно недоступна.",
                    }
                },
            )
        finally:
            self.start_database()
        self.assert_state(200, {"status": "ready"})

    def test_openapi_describes_only_implemented_routes(self):
        status, schema, _ = self.request("GET", "/api/v1/openapi.json")
        self.assertEqual(status, 200)
        self.assertEqual(
            set(schema["paths"]),
            {
                "/api/v1/health/live",
                "/api/v1/health/ready",
                "/api/v1/auth/login",
                "/api/v1/auth/register",
                "/api/v1/auth/session",
                "/api/v1/auth/logout",
                "/api/v1/filter-options",
                "/api/v1/courses",
                "/api/v1/courses/{id}",
                "/api/v1/admin/organizers",
                "/api/v1/analytics/events",
                "/api/v1/admin/analytics",
                "/api/v1/admin/organizers/{id}/password",
                "/api/v1/admin/organizers/{id}/access",
                "/api/v1/admin/courses",
                "/api/v1/admin/courses/{id}/block",
                "/api/v1/admin/courses/{id}/permit-publication",
                "/api/v1/organizer/courses",
                "/api/v1/organizer/courses/{id}",
                "/api/v1/organizer/courses/{id}/publish",
                "/api/v1/organizer/courses/{id}/unpublish",
                "/api/v1/organizer/courses/{id}/delete",
            },
        )
        error = schema["paths"]["/api/v1/health/ready"]["get"]["responses"]["503"]
        self.assertEqual(
            error["content"]["application/json"]["example"]["error"]["code"],
            "database_unavailable",
        )
        self.assertEqual(
            self.request("GET", "/api/v1/admin/organizers?organizer_id=1")[0], 401
        )
        self.assertEqual(self.request("GET", "/api/v1/organizer/courses")[0], 401)
        self.assertEqual(self.request("POST", "/api/v1/health/live")[0], 405)

    def test_transaction_commit_rollback_and_safe_errors(self):
        self.pg(
            "psql",
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            str(self.pg_socket_dir),
            "-U",
            "dentcourse",
            "-d",
            "postgres",
            "-c",
            "CREATE TABLE http_probe (id bigint PRIMARY KEY, label text UNIQUE INITIALLY DEFERRED)",
        )

        def write(url_id, json_id, label):
            return self.request(
                "POST",
                f"/probe/{url_id}",
                body={"record_id": json_id, "label": label},
                sock=self.fixture_socket,
            )

        private_label = "synthetic private database label"
        self.assertEqual(write(1, 1, private_label), (200, {"id": 1}, None))
        rejected = write(2, 20, "synthetic rollback label")
        self.assertEqual(
            rejected,
            (
                404,
                {"error": {"code": "not_found", "message": "Ресурс не найден."}},
                "no-store",
            ),
        )
        failed_commit = write(3, 3, private_label)
        self.assertEqual(
            failed_commit,
            (
                500,
                {
                    "error": {
                        "code": "database_error",
                        "message": "Ошибка обработки данных.",
                    }
                },
                "no-store",
            ),
        )
        self.assertEqual(
            write(MAX_HTTP_ID, MAX_HTTP_ID, "maximum"), (200, {"id": MAX_HTTP_ID}, None)
        )
        for url_id, json_id in (
            (0, 5),
            (MAX_HTTP_ID + 1, 5),
            ("5.0", 5),
            (5, 0),
            (5, MAX_HTTP_ID + 1),
            (5, "5"),
            (5, True),
            (5, 5.0),
        ):
            with self.subTest(url_id=url_id, json_id=json_id):
                self.assertEqual(
                    write(url_id, json_id, "synthetic private validation label"),
                    (
                        422,
                        {
                            "error": {
                                "code": "validation_error",
                                "message": "Проверьте данные запроса.",
                            }
                        },
                        "no-store",
                    ),
                )

        # A separate client observes persisted rows after all HTTP responses.
        result = self.pg(
            "psql",
            "-XAt",
            "-h",
            str(self.pg_socket_dir),
            "-U",
            "dentcourse",
            "-d",
            "postgres",
            "-c",
            "SELECT id FROM http_probe ORDER BY id",
        )
        self.assertEqual(result.stdout.splitlines(), ["1", str(MAX_HTTP_ID)])
        logs = (self.directory / "fixture.log").read_text()
        self.assertIn("Database operation failed", logs)
        for detail in (private_label, "http_probe", "Traceback", self.dsn):
            self.assertNotIn(detail, logs)
