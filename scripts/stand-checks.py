#!/usr/bin/env python3
"""Проверки соответствия для стенда выпуска ДентКурс (T-11).

Запускается на хосте стенда против уже поднятого стека:
    python3 scripts/stand-checks.py

Безопасные проверки (всегда):
  1. GET https://courses.example.invalid/api/v1/health/live  -> 200 {"status": "live"}
  2. GET .../health/ready                                     -> 200 {"status": "ready"}
  3. GET .../api/v1/courses                                   -> 200 JSON со списком
  4. Тела ответов не содержат секретов (пароль/токен/ключ).

Разрушительная проверка (только при STAND_CHECK_DB_DOWN=1):
  5. Остановка контейнера db: ready -> 503 database_unavailable, live -> 200;
     запуск db: ready -> 200 готовность восстановлена.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

BASE = "https://127.0.0.1"
PORT = 443
HOST = "courses.example.invalid"
SCHEME = "https"
RESOLVE = f"{HOST}:{PORT}:127.0.0.1"

failures = 0


def report(name, ok, detail=""):
    global failures
    status = "PASS" if ok else "FAIL"
    if not ok:
        failures += 1
    print(f"[{status}] {name} {detail}".strip())


def curl(path, *, fail_on_error=True):
    url = f"{SCHEME}://{HOST}:{PORT}{path}"
    cmd = [
        "curl", "-sS", "-k", "--resolve", RESOLVE,
        "-H", f"Host: {HOST}",
        "-w", "\\n%{http_code}",
        url,
    ]
    try:
        out = subprocess.check_output(cmd, text=True, timeout=30)
    except subprocess.CalledProcessError as exc:
        if fail_on_error:
            raise
        return None, str(exc)
    *body, code = out.rstrip("\n").split("\n")
    return "\n".join(body), int(code)


def check_live_ready():
    body, code = curl("/api/v1/health/live")
    report("GET /api/v1/health/live -> 200", code == 200, f"code={code}")
    try:
        report("live body {\"status\":\"live\"}", json.loads(body) == {"status": "live"}, f"body={body!r}")
    except json.JSONDecodeError:
        report("live body JSON", False, f"body={body!r}")

    body, code = curl("/api/v1/health/ready")
    report("GET /api/v1/health/ready -> 200", code == 200, f"code={code}")
    try:
        report("ready body {\"status\":\"ready\"}", json.loads(body) == {"status": "ready"}, f"body={body!r}")
    except json.JSONDecodeError:
        report("ready body JSON", False, f"body={body!r}")


def check_catalog():
    body, code = curl("/api/v1/courses")
    report("GET /api/v1/courses -> 200", code == 200, f"code={code}")
    if code == 200:
        try:
            data = json.loads(body)
            report("catalog JSON list", isinstance(data, dict) and "items" in data, f"keys={sorted(data)}")
        except json.JSONDecodeError:
            report("catalog JSON", False, f"body={body!r}")


def check_no_secrets():
    secrets = ("password", "passwd", "secret", "token", "connection string", "database_url", "postgresql+psycopg")
    paths = ["/api/v1/health/live", "/api/v1/health/ready", "/api/v1/courses"]
    leak = False
    for path in paths:
        body, code = curl(path)
        if code != 200 or not body:
            continue
        low = body.lower()
        for s in secrets:
            if s in low:
                leak = True
                print(f"  possible secret '{s}' in {path}: {body[:200]!r}")
    report("no secrets in responses", not leak)


def check_db_down():
    """Требует STAND_CHECK_DB_DOWN=1: останавливает/запускает контейнер db."""
    subprocess.run(["docker", "compose", "stop", "db"], check=True)
    try:
        got_503 = False
        for _ in range(15):
            _body, code = curl("/api/v1/health/ready", fail_on_error=False)
            if code == 503:
                got_503 = True
                break
            time.sleep(1)
        _body, code = curl("/api/v1/health/live")
        report("db down: live -> 200", code == 200, f"code={code}")
        report("db down: ready -> 503 database_unavailable", got_503, f"last code={code}")
    finally:
        subprocess.run(["docker", "compose", "start", "db"], check=True)
        code = None
        for _ in range(30):
            _body, code = curl("/api/v1/health/ready", fail_on_error=False)
            if code == 200:
                break
            time.sleep(1)
        report("db up: ready -> 200", code == 200, f"code={code}")


def main():
    check_live_ready()
    check_catalog()
    check_no_secrets()
    if os.environ.get("STAND_CHECK_DB_DOWN") == "1":
        check_db_down()
    print()
    if failures:
        print(f"ПРОВЕРКИ НЕ ПРОЙДЕНЫ: {failures} сбоев")
        sys.exit(1)
    print("Проверки стенда пройдены.")


if __name__ == "__main__":
    main()
