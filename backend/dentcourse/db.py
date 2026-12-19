import os

from psycopg import Connection
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import ArgumentError


def _suppress_error_parameters(connection: Connection, _record: object) -> None:
    # For statement logs and failing-row DETAIL, set log_parameter_max_length
    # to 0 and log_error_verbosity to terse on the database server.
    with connection.transaction():
        connection.execute("SET log_parameter_max_length_on_error = 0")


def create_db_engine(
    *,
    check_pool_connections: bool = False,
    pool_timeout: float = 30.0,
    connect_timeout: int | None = None,
) -> Engine:
    value = os.environ.get("DATABASE_URL")
    if not value:
        raise RuntimeError("Set DATABASE_URL for PostgreSQL")
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise RuntimeError("DATABASE_URL is not a valid PostgreSQL URL") from None
    if url.drivername not in {
        "postgresql",
        "postgresql+psycopg",
        "postgresql+psycopg2",
    }:
        raise RuntimeError("DATABASE_URL must use PostgreSQL with psycopg")

    # Preserve existing URLs while always binding values on the PostgreSQL server.
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"),
        hide_parameters=True,
        pool_pre_ping=check_pool_connections,
        pool_timeout=pool_timeout,
        connect_args={}
        if connect_timeout is None
        else {"connect_timeout": connect_timeout},
    )
    event.listen(engine, "connect", _suppress_error_parameters, insert=True)
    return engine
