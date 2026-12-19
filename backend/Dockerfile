FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/opt/dentcourse
WORKDIR /app/backend

RUN apt-get update && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.12.23
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY dentcourse ./dentcourse
COPY migrations ./migrations
COPY alembic.ini docker-entrypoint.py ./
RUN uv sync --locked --no-dev --no-editable --no-cache \
    && useradd --system --create-home dentcourse

ENV PATH="/opt/dentcourse/bin:${PATH}"
USER dentcourse
EXPOSE 8000
ENTRYPOINT ["python", "docker-entrypoint.py"]

FROM runtime AS tests
USER root
RUN apt-get update && apt-get install -y --no-install-recommends postgresql \
    && rm -rf /var/lib/apt/lists/*
COPY tests ./tests
COPY test-entrypoint.sh openapi-pilot.yaml ./
USER dentcourse
ENTRYPOINT ["sh", "test-entrypoint.sh"]
