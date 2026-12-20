"""Account and session operations in a transaction owned by the caller."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
import re
from secrets import token_bytes, token_urlsafe
from typing import TypeGuard

from argon2 import PasswordHasher, profiles
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, Row

from dentcourse.models import Account, Course, Organizer, Session


class AccessDenied(Exception):
    """Credentials, session, or role did not authorize the operation."""

    def __init__(self) -> None:
        super().__init__("Доступ запрещён.")


class RoleDenied(AccessDenied):
    """The active session does not have the required role."""


class OrganizerNotFound(AccessDenied):
    """No organizer account matches the target of an authorized admin action."""


class DuplicateLogin(Exception):
    """The account login already exists after database normalization."""

    def __init__(self) -> None:
        super().__init__("Учётная запись с таким логином уже существует.")


class InvalidAccountInput(ValueError):
    """The account input failed validation without exposing its value."""


@dataclass(frozen=True)
class Principal:
    account_id: int
    role: str
    organizer_id: int | None


accounts = Account.__table__
organizers = Organizer.__table__
sessions = Session.__table__
_password_hasher = PasswordHasher.from_parameters(profiles.RFC_9106_LOW_MEMORY)
_token_pattern = re.compile(r"[A-Za-z0-9_-]{43}")
_idle_limits = {"organizer": timedelta(hours=1), "admin": timedelta(minutes=30), "buyer": timedelta(hours=1)}
SESSION_LIFETIME = timedelta(hours=8)


def normalize_login(value):
    return func.lower(func.btrim(value))


def _valid_login(login: str) -> bool:
    return bool(login.strip()) and "\0" not in login


def _hash_password(password: str) -> str:
    if not password:
        raise InvalidAccountInput("Пароль не может быть пустым.")
    return _password_hasher.hash(password)


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return _password_hasher.hash(token_bytes(32))


def _password_matches(password_hash: str | None, password: str) -> bool:
    is_argon2id = password_hash is not None and password_hash.startswith("$argon2id$")
    try:
        matches = _password_hasher.verify(
            password_hash if is_argon2id else _dummy_hash(), password
        )
    except (InvalidHashError, VerificationError):
        return False
    return is_argon2id and matches


def _token_digest(token: str) -> bytes:
    return sha256(token.encode("ascii")).digest()


def is_session_token(token: object) -> TypeGuard[str]:
    return isinstance(token, str) and _token_pattern.fullmatch(token) is not None


def _now(connection: Connection) -> datetime:
    # Sample the database clock after waiting for locks.
    return connection.scalar(select(func.clock_timestamp()))


def _lock_accounts(connection: Connection, *account_ids: int) -> dict[int, Row]:
    rows = connection.execute(
        select(accounts.c.id, accounts.c.role, accounts.c.organizer_id,
               accounts.c.enabled, accounts.c.password_hash)
        .where(accounts.c.id.in_(account_ids))
        .order_by(accounts.c.id)
        .with_for_update()
    )
    return {row.id: row for row in rows}


def _principal(account: Row) -> Principal:
    return Principal(account.id, account.role, account.organizer_id)


def _active_session(
    connection: Connection,
    token: str,
    *,
    role: str | None = None,
    organizer_account_id: int | None = None,
) -> tuple[Row, Row, datetime]:
    if not is_session_token(token):
        raise AccessDenied()
    digest = _token_digest(token)
    account_id = connection.scalar(
        select(sessions.c.account_id).where(sessions.c.token_digest == digest)
    )
    if account_id is None:
        raise AccessDenied()

    # The first session read only routes the request to its account. All
    # decisions use the current state read after acquiring the account locks.
    ids = (
        (account_id,)
        if organizer_account_id is None
        else (account_id, organizer_account_id)
    )
    locked = _lock_accounts(connection, *ids)
    account = locked.get(account_id)
    if account is None or not account.enabled:
        raise AccessDenied()
    session = connection.execute(
        select(sessions).where(
            sessions.c.account_id == account_id,
            sessions.c.token_digest == digest,
        )
    ).one_or_none()
    # PostgreSQL can return timestamps in a named zone with a changing UTC offset.
    now = _now(connection).astimezone(timezone.utc)
    if (
        session is None
        or session.revoked_at is not None
        or now
        >= session.last_seen_at.astimezone(timezone.utc) + _idle_limits[account.role]
        or now >= session.created_at.astimezone(timezone.utc) + SESSION_LIFETIME
    ):
        raise AccessDenied()
    if role is not None and account.role != role:
        raise RoleDenied()
    if organizer_account_id is not None:
        target = locked.get(organizer_account_id)
        if target is None or target.role != "organizer":
            raise OrganizerNotFound()
    return account, session, now


def _touch(connection: Connection, session: Row, now: datetime) -> None:
    connection.execute(
        update(sessions)
        .where(sessions.c.id == session.id)
        .values(last_seen_at=max(session.last_seen_at.astimezone(timezone.utc), now))
    )


def _revoke_sessions(connection: Connection, account_id: int, now: datetime) -> None:
    connection.execute(
        update(sessions)
        .where(
            sessions.c.account_id == account_id,
            sessions.c.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )


def _insert_account(
    connection: Connection,
    *,
    login: str,
    password_hash: str,
    role: str,
    organizer_id: int | None = None,
) -> Principal:
    account_id = connection.scalar(
        pg_insert(accounts)
        .values(
            login=normalize_login(login),
            password_hash=password_hash,
            role=role,
            organizer_id=organizer_id,
        )
        .on_conflict_do_nothing(index_elements=[normalize_login(accounts.c.login)])
        .returning(accounts.c.id)
    )
    if account_id is None:
        raise DuplicateLogin()
    return Principal(account_id, role, organizer_id)


def create_demo_buyer(connection: Connection, login: str, password: str, consent_version: str) -> Principal:
    buyer = _insert_account(connection, login=login, password_hash=_hash_password(password), role="buyer")
    connection.execute(accounts.update().where(accounts.c.id == buyer.account_id)
                       .values(consent_version=consent_version))
    return buyer


def create_admin(connection: Connection, login: str, password: str) -> Principal:
    """Bootstrap one admin from the local operator CLI."""
    if not _valid_login(login):
        raise InvalidAccountInput("Логин должен содержать непробельные символы.")
    return _insert_account(
        connection,
        login=login,
        password_hash=_hash_password(password),
        role="admin",
    )


def create_organizer(
    connection: Connection,
    *,
    admin_token: str,
    name: str,
    kind: str,
    login: str,
    password: str,
) -> Principal:
    """Create a cabinet and its one linked account as an authenticated admin."""
    _, session, now = _active_session(connection, admin_token, role="admin")
    if not name.strip() or "\0" in name or kind not in {"lecturer", "training_center"}:
        raise InvalidAccountInput("Укажите имя и допустимый тип организатора.")
    if not _valid_login(login):
        raise InvalidAccountInput("Логин должен содержать непробельные символы.")
    password_hash = _hash_password(password)
    # Roll back the cabinet too if another account owns the normalized login.
    with connection.begin_nested():
        organizer_id = connection.scalar(
            insert(organizers).values(name=name, kind=kind).returning(organizers.c.id)
        )
        principal = _insert_account(
            connection,
            login=login,
            password_hash=password_hash,
            role="organizer",
            organizer_id=organizer_id,
        )
    _touch(connection, session, now)
    return principal


def sign_in(connection: Connection, login: str, password: str) -> str:
    """Verify credentials and create an independent session. Return its bearer token once."""
    if not _valid_login(login):
        raise AccessDenied()
    candidate = connection.execute(
        select(accounts.c.id, accounts.c.password_hash).where(
            normalize_login(accounts.c.login) == normalize_login(login)
        )
    ).one_or_none()
    observed_hash = candidate.password_hash if candidate is not None else None
    if not _password_matches(observed_hash, password) or candidate is None:
        raise AccessDenied()

    # Password verification is expensive. Recheck the hash and access under
    # the account lock before issuing a token.
    account = _lock_accounts(connection, candidate.id).get(candidate.id)
    if account is None or not account.enabled or account.password_hash != observed_hash:
        raise AccessDenied()

    now = _now(connection)
    token = token_urlsafe(32)
    connection.execute(
        insert(sessions).values(
            account_id=account.id,
            token_digest=_token_digest(token),
            created_at=now,
            last_seen_at=now,
        )
    )
    return token


def authenticate(
    connection: Connection,
    token: str,
    *,
    role: str | None = None,
) -> Principal:
    """Check the session and retain the account lock for the protected operation."""
    account, session, now = _active_session(connection, token, role=role)
    _touch(connection, session, now)
    return _principal(account)


def authenticate_admin_for_organizer(
    connection: Connection,
    token: str,
    organizer_account_id: int,
) -> None:
    """Check an admin session while locking both accounts for a protected operation."""
    _, session, now = _active_session(
        connection, token, role="admin", organizer_account_id=organizer_account_id
    )
    _touch(connection, session, now)


def sign_out(connection: Connection, token: str) -> None:
    """Revoke the caller's current session."""
    _, session, now = _active_session(connection, token)
    connection.execute(
        update(sessions).where(sessions.c.id == session.id).values(revoked_at=now)
    )


def _change_password(
    connection: Connection,
    account_id: int,
    password: str,
    now: datetime,
) -> None:
    password_hash = _hash_password(password)
    connection.execute(
        update(accounts)
        .where(accounts.c.id == account_id)
        .values(password_hash=password_hash)
    )
    _revoke_sessions(connection, account_id, now)


def _set_enabled(
    connection: Connection,
    account_id: int,
    enabled: bool,
    now: datetime,
) -> None:
    if not isinstance(enabled, bool):
        raise InvalidAccountInput("Укажите состояние доступа.")
    connection.execute(
        update(accounts).where(accounts.c.id == account_id).values(enabled=enabled)
    )
    if not enabled:
        _revoke_sessions(connection, account_id, now)


def change_organizer_password(
    connection: Connection,
    *,
    admin_token: str,
    account_id: int,
    password: str,
) -> None:
    """Replace an organizer's password and revoke their sessions in the same transaction."""
    if account_id is None:
        raise AccessDenied()
    _, session, now = _active_session(
        connection,
        admin_token,
        role="admin",
        organizer_account_id=account_id,
    )
    _change_password(connection, account_id, password, now)
    _touch(connection, session, now)


def set_organizer_enabled(
    connection: Connection,
    *,
    admin_token: str,
    account_id: int,
    enabled: bool,
) -> None:
    """Change an organizer's access. Disabling revokes every session."""
    if account_id is None:
        raise AccessDenied()
    with connection.begin_nested():
        _, session, now = _active_session(
            connection,
            admin_token,
            role="admin",
            organizer_account_id=account_id,
        )
        was_enabled = connection.scalar(
            select(accounts.c.enabled).where(accounts.c.id == account_id)
        )
        _set_enabled(connection, account_id, enabled, now)
        if enabled and not was_enabled:
            # Earlier versions could disable accounts without withdrawing their courses.
            _revoke_sessions(connection, account_id, now)
        if not enabled or not was_enabled:
            _withdraw_organizer_courses(connection, account_id, now)
        _touch(connection, session, now)


def _withdraw_organizer_courses(
    connection: Connection,
    account_id: int,
    now: datetime,
) -> None:
    courses = Course.__table__
    owner = (
        select(accounts.c.organizer_id)
        .where(accounts.c.id == account_id)
        .scalar_subquery()
    )
    published = (
        select(courses.c.id)
        .where(
            courses.c.organizer_id == owner, courses.c.publication_state == "published"
        )
        .order_by(courses.c.id)
        .with_for_update()
    )
    connection.execute(
        update(courses)
        .where(courses.c.id.in_(published))
        .values(
            publication_state="unpublished",
            revision=courses.c.revision + 1,
            updated_at=now,
        )
    )


def _lock_admin_for_maintenance(connection: Connection, account_id: int) -> None:
    account = _lock_accounts(connection, account_id).get(account_id)
    if account is None or account.role != "admin":
        raise AccessDenied()


def change_admin_password(
    connection: Connection, *, account_id: int, password: str
) -> None:
    """Trusted server maintenance: replace an administrator's password and revoke sessions."""
    _lock_admin_for_maintenance(connection, account_id)
    _change_password(connection, account_id, password, _now(connection))


def set_admin_enabled(
    connection: Connection, *, account_id: int, enabled: bool
) -> None:
    """Trusted server maintenance: change administrator access and revoke sessions on disable."""
    _lock_admin_for_maintenance(connection, account_id)
    _set_enabled(connection, account_id, enabled, _now(connection))
