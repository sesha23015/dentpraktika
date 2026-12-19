#!/usr/bin/env python3
"""Замер времени ответа и ресурсов на согласованной нагрузке (T-11, критерий 3).

Выполняет параллельные HTTPS-запросы к стенду и измеряет задержки, а также
забирает docker stats по контейнерам api/db. Результат — текстовый отчёт на stdout.
Пример:
    python3 scripts/load-check.py --requests 200 --concurrency 10
"""

from __future__ import annotations

import argparse
import json
import ssl
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.request import Request, urlopen

HOST = "courses.example.invalid"
PORT = 443
RESOLVE_ADDR = "127.0.0.1"
CONTEXTS = ssl.create_default_context()
CONTEXTS.check_hostname = False
CONTEXTS.verify_mode = ssl.CERT_NONE

results = []
lock = threading.Lock()


def fetch(path):
    url = f"https://{RESOLVE_ADDR}:{PORT}{path}"
    req = Request(url, headers={"Host": HOST})
    start = time.monotonic()
    try:
        with urlopen(req, context=CONTEXTS, timeout=30) as resp:
            resp.read()
            status = resp.status
    except Exception as exc:  # noqa: BLE001
        status = f"ERR:{type(exc).__name__}"
    elapsed = time.monotonic() - start
    with lock:
        results.append((status, elapsed))


def docker_stats():
    try:
        out = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}"],
            text=True, timeout=15,
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        return f"(docker stats unavailable: {exc})"
    lines = [line for line in out.splitlines() if "dentcourse" in line or "restore" in line]
    return "\n".join(lines) or "(no dentcourse containers in docker stats)"


def main():
    ap = argparse.ArgumentParser(description="Замер нагрузки стенда выпуска")
    ap.add_argument("--requests", type=int, default=100)
    ap.add_argument("--concurrency", type=int, default=10)
    ap.add_argument("--report", default="/tmp/dentcourse-load-report.txt")
    args = ap.parse_args()

    paths = ["/api/v1/health/live", "/api/v1/health/ready", "/api/v1/courses"]
    total = args.requests
    per_path = max(1, total // len(paths))
    tasks = []
    for i in range(total):
        tasks.append(paths[i % len(paths)])

    print(f"[load-check] requests={total} concurrency={args.concurrency} target=https://{HOST}:{PORT}")
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(fetch, p) for p in tasks]
        for fut in as_completed(futures):
            fut.result()
    wall = time.monotonic() - start

    latencies = sorted(elapsed for _status, elapsed in results)
    errors = [r for r in results if str(r[0]).startswith("ERR")]
    ok_count = len(results) - len(errors)

    def pct(data, q):
        if not data:
            return float("nan")
        k = (len(data) - 1) * q
        f = int(k)
        c = min(f + 1, len(data) - 1)
        if f == c:
            return data[int(k)]
        return data[f] + (data[c] - data[f]) * (k - f)

    report_lines = [
        "[load-check] результат замера",
        f"цель: https://{HOST}:{PORT} (({RESOLVE_ADDR}:{PORT}), заголовок Host={HOST})",
        f"запросов: {total}, параллельность: {args.concurrency}",
        f"успешно: {ok_count}, ошибок: {len(errors)}",
        f"время прогона: {wall:.3f} с",
        f"отклики (сек): min={latencies[0]:.4f} mean={statistics.mean(latencies):.4f} "
        f"median={statistics.median(latencies):.4f} p95={pct(latencies, 0.95):.4f} p99={pct(latencies, 0.99):.4f} max={latencies[-1]:.4f}",
        "",
        "[load-check] ресурсы контейнеров (docker stats --no-stream):",
        docker_stats(),
    ]
    report_text = "\n".join(report_lines) + "\n"
    print(report_text)
    with open(args.report, "w", encoding="utf-8") as fh:
        fh.write(report_text)
    print(f"[load-check] отчёт сохранён: {args.report}")
    if errors:
        print(f"[load-check] ошибки: {errors[:5]}")


if __name__ == "__main__":
    main()
