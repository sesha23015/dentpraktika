"""Shared PostgreSQL limits for unsuccessful sign-ins."""

from dataclasses import dataclass
from datetime import timedelta, timezone
from hashlib import sha256
from ipaddress import IPv6Address, ip_address
from math import ceil
import os

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Identity,
    Index,
    LargeBinary,
    MetaData,
    Table,
    cast,
    delete,
    func,
    insert,
    select,
)
from sqlalchemy.engine import Connection

from dentcourse.access import AccessDenied, normalize_login, sign_in


metadata = MetaData()
failures = Table(
    "login_failures",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("login_key", LargeBinary, nullable=False),
    Column("ip_key", LargeBinary, nullable=False),
    Column("failed_at", DateTime(timezone=True), nullable=False),
)
Index("ix_login_failures_login", failures.c.login_key, failures.c.failed_at)
Index("ix_login_failures_ip", failures.c.ip_key, failures.c.failed_at)
Index("ix_login_failures_expiry", failures.c.failed_at)


@dataclass(frozen=True)
class AttemptLimit:
    failures: int
    period: timedelta

    @classmethod
    def from_environment(cls, scope: str, default: int) -> "AttemptLimit":
        setting = f"DENTCOURSE_AUTH_{scope}"
        try:
            count = int(os.environ.get(f"{setting}_FAILURES", str(default)))
            seconds = int(os.environ.get(f"{setting}_WINDOW_SECONDS", "900"))
            if not 1 <= count <= 1_000_000 or not 1 <= seconds <= 86_400:
                raise ValueError
            return cls(count, timedelta(seconds=seconds))
        except ValueError:
            raise RuntimeError(f"Invalid {setting} rate-limit settings") from None


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


def _ip_key(peer: str | None) -> bytes:
    try:
        address = ip_address(peer)
    except ValueError:
        return sha256(b"dentcourse:ip:unknown-peer").digest()
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return sha256(b"dentcourse:ip:" + address.packed).digest()


def limited_sign_in(
    connection: Connection,
    login: str,
    password: str,
    peer: str | None,
    *,
    login_limit: AttemptLimit,
    ip_limit: AttemptLimit,
) -> str | None:
    """Commit a counted denial, or commit a successful session, as one unit."""
    normalized = connection.scalar(select(normalize_login(login)))
    login_key = sha256(b"dentcourse:login:" + normalized.encode("utf-8")).digest()
    ip_key = _ip_key(peer)
    # Both dimensions share the transaction and always lock in the same order.
    lock_keys = {int.from_bytes(key[:8], signed=True) for key in (login_key, ip_key)}
    for key in sorted(lock_keys):
        connection.execute(select(func.pg_advisory_xact_lock(cast(key, BigInteger))))

    now = connection.scalar(select(func.clock_timestamp())).astimezone(timezone.utc)
    oldest = now - max(login_limit.period, ip_limit.period)
    expired = (
        select(failures.c.id)
        .where(failures.c.failed_at <= oldest)
        .order_by(failures.c.failed_at)
        .limit(256)
        .with_for_update(skip_locked=True)
    )
    connection.execute(delete(failures).where(failures.c.id.in_(expired)))

    retry_after = 0
    for column, key, limit in (
        (failures.c.login_key, login_key, login_limit),
        (failures.c.ip_key, ip_key, ip_limit),
    ):
        threshold_time = connection.scalar(
            select(failures.c.failed_at)
            .where(column == key, failures.c.failed_at > now - limit.period)
            .order_by(failures.c.failed_at.desc())
            .offset(limit.failures - 1)
            .limit(1)
        )
        if threshold_time is not None:
            expires_at = threshold_time.astimezone(timezone.utc) + limit.period
            wait = (expires_at - now).total_seconds()
            retry_after = max(retry_after, ceil(wait))
    if retry_after:
        raise RateLimited(retry_after)

    try:
        return sign_in(connection, login, password)
    except AccessDenied:
        connection.execute(
            insert(failures).values(
                login_key=login_key, ip_key=ip_key, failed_at=func.clock_timestamp()
            )
        )
        return None
