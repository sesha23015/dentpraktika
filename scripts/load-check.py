#!/usr/bin/env python3
"""Measure a local release stand over verified HTTPS."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import cycle, islice
from pathlib import Path
import ssl
import statistics
import subprocess
import time
from urllib.error import URLError
from urllib.request import urlopen


def fetch(origin, tls, path):
    start = time.monotonic()
    try:
        with urlopen(origin + path, context=tls, timeout=10) as response:
            response.read()
            ok = response.status == 200
    except (URLError, TimeoutError):
        ok = False
    return ok, time.monotonic() - start


def docker_stats():
    try:
        ids = subprocess.check_output(["docker", "compose", "ps", "-q"], text=True, timeout=15).split()
        if ids:
            return subprocess.check_output(
                ["docker", "stats", "--no-stream", "--format",
                 "{{.Name}} CPU {{.CPUPerc}}, RAM {{.MemUsage}}", *ids], text=True, timeout=15,
            ).strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "Данные Docker недоступны."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="https://localhost:8443")
    parser.add_argument("--cert", type=Path, default=Path("nginx/tls/cert.pem"))
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--report", type=Path, default=Path(".runtime/load-report.txt"))
    args = parser.parse_args()
    if args.requests < 1 or args.concurrency < 1:
        parser.error("requests and concurrency must be positive")
    tls = ssl.create_default_context(cafile=str(args.cert))
    paths = ["/api/v1/health/live", "/api/v1/health/ready", "/api/v1/courses"]
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(pool.map(lambda path: fetch(args.origin, tls, path), islice(cycle(paths), args.requests)))
    wall = time.monotonic() - start
    times = sorted(latency * 1000 for _, latency in results)
    errors = sum(not ok for ok, _ in results)
    p95 = times[(95 * len(times) + 99) // 100 - 1]
    report = "\n".join([
        f"Стенд {args.origin}",
        f"{len(results)} запросов при параллельности {args.concurrency}, ошибок {errors}, всего {wall:.3f} с",
        f"Медиана {statistics.median(times):.1f} мс, p95 {p95:.1f} мс, максимум {max(times):.1f} мс",
        "Ресурсы после прогона",
        docker_stats(),
    ])
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(report + "\n", encoding="utf-8")
    print(report)
    raise SystemExit(1 if errors else 0)


if __name__ == "__main__":
    main()
