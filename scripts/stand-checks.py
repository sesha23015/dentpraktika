#!/usr/bin/env python3
"""Check the local Compose release stand. Disruption checks are opt-in."""
import argparse
import json
from pathlib import Path
import ssl
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


def compose(*args, capture=False):
    return subprocess.run(["docker", "compose", *args], check=True, text=True, capture_output=capture)


def check_status(origin, tls, path, status, expected=None):
    try:
        with urlopen(origin + path, context=tls, timeout=5) as response:
            received = response.status
            data = response.read()
    except HTTPError as error:
        received = error.code
        data = error.read()
    if received != status:
        raise RuntimeError(f"{path}: HTTP {received}; expected {status}")
    if expected is not None and json.loads(data) != expected:
        raise RuntimeError(f"{path}: unexpected response")
    print(f"{path} → {received}")
    return data


def wait_ready(origin, tls, status):
    for _ in range(25):
        try:
            return check_status(origin, tls, "/api/v1/health/ready", status)
        except (RuntimeError, URLError, TimeoutError):
            time.sleep(1)
    raise RuntimeError(f"Readiness did not return HTTP {status}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="https://localhost:8443")
    parser.add_argument("--cert", type=Path, default=Path("nginx/tls/cert.pem"))
    parser.add_argument("--db-down", action="store_true")
    parser.add_argument("--recreate", action="store_true")
    args = parser.parse_args()
    tls = ssl.create_default_context(cafile=str(args.cert))

    db = compose("ps", "-q", "db", capture=True).stdout.strip()
    if not db:
        raise RuntimeError("The Compose database is not running")
    ports = subprocess.check_output(
        ["docker", "inspect", "--format", "{{json .HostConfig.PortBindings}}", db], text=True,
    )
    if json.loads(ports):
        raise RuntimeError("Database ports are published")
    print("PostgreSQL: нет опубликованных портов")

    check_status(args.origin, tls, "/", 200)
    check_status(args.origin, tls, "/api/v1/health/live", 200, {"status": "live"})
    check_status(args.origin, tls, "/api/v1/health/ready", 200, {"status": "ready"})
    catalog = check_status(args.origin, tls, "/api/v1/courses", 200)
    if args.recreate:
        compose("up", "-d", "--force-recreate", "--wait")
        if check_status(args.origin, tls, "/api/v1/courses", 200) != catalog:
            raise RuntimeError("Catalog changed after recreating containers")
        print("Каталог сохранился после пересоздания контейнеров")

    if args.db_down:
        compose("stop", "db")
        try:
            wait_ready(args.origin, tls, 503)
            check_status(args.origin, tls, "/api/v1/health/live", 200, {"status": "live"})
        finally:
            compose("start", "db")
            wait_ready(args.origin, tls, 200)


if __name__ == "__main__":
    main()
