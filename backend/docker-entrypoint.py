"""Точка входа контейнера API: применение миграций, затем запуск uvicorn."""

import os
import sys

PYTHON = "/home/kirill/.pyenv/versions/3.12.12/bin/python3"

if __name__ == "__main__":
    # Шаг выпуска: миграции применяются до старта приложения (см. раздел 10, шаг 5 архитектуры).
    alembic_cmd = [PYTHON, "-m", "alembic", "-c", "/app/alembic.ini", "upgrade", "head"]
    print("[dentcourse] applying database migrations:", " ".join(alembic_cmd), flush=True)
    ret = os.spawnvp(os.P_WAIT, PYTHON, alembic_cmd)
    if ret != 0:
        sys.exit(ret)

    # Запуск приложения. Логи доступа отключены, чтобы в журналах не попадали
    # заголовки запросов (в т.ч. cookie сеанса) и тела с персональными данными.
    uvicorn_cmd = [
        PYTHON, "-m", "uvicorn", "dentcourse.api:app",
        "--host", "0.0.0.0", "--port", "8000",
        "--no-access-log",
    ]
    print("[dentcourse] starting uvicorn:", " ".join(uvicorn_cmd), flush=True)
    os.execv(PYTHON, uvicorn_cmd)
