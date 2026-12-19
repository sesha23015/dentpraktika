from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import errno
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import termios
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from alembic import command
from alembic.config import Config
from argon2 import PasswordHasher, Type, extract_parameters

from dentcourse import access
from dentcourse.db import create_db_engine
from dentcourse.models import Account, Organizer, Session


BACKEND = Path(__file__).resolve().parents[1]
PASSWORD = "synthetic-original-passphrase"
NEW_PASSWORD = "synthetic-replacement-passphrase"
START = datetime(2030, 1, 15, 9, tzinfo=timezone.utc)
TICK = timedelta(microseconds=1)


def run_cli(login, password, *, environment=None):
    executable = Path(sys.executable).with_name("create-admin")
    master, slave = pty.openpty()
    child = None
    output = bytearray()
    try:
        child = subprocess.Popen(
            [executable, login],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=environment,
            start_new_session=True,
        )
        deadline = monotonic() + 15
        prompt = "Пароль: ".encode()
        while prompt not in output:
            ready, _, _ = select.select(
                [master], [], [], max(0, deadline - monotonic())
            )
            if not ready:
                raise AssertionError("CLI did not show its password prompt")
            output.extend(os.read(master, 65536))
        if termios.tcgetattr(slave)[3] & termios.ECHO:
            raise AssertionError("CLI left terminal echo on")
        if any(password in os.fsdecode(arg) for arg in child.args):
            raise AssertionError("CLI included the password in argv")
        os.write(master, password.encode() + b"\n")
        os.close(slave)
        slave = None
        while True:
            ready, _, _ = select.select(
                [master], [], [], max(0, deadline - monotonic())
            )
            if not ready:
                raise AssertionError("CLI did not finish")
            try:
                result = os.read(master, 65536)
            except OSError as error:
                if error.errno != errno.EIO:  # Linux PTY no longer has an open slave.
                    raise
                break
            if not result:
                break
            output.extend(result)
        return child.wait(timeout=5), bytes(output)
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        if slave is not None:
            os.close(slave)
        os.close(master)


def postgres_log_checkpoint():
    path = os.environ.get("DENTCOURSE_TEST_POSTGRES_LOG")
    if path is None:
        return None, 0
    log = Path(path)
    return log, log.stat().st_size


def postgres_log_since(checkpoint):
    path, offset = checkpoint
    if path is None:
        return None
    with path.open("rb") as file:
        file.seek(offset)
        return file.read()


class AccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_db_engine()
        cls.addClassCleanup(cls.engine.dispose)
        command.upgrade(Config(BACKEND / "alembic.ini"), "head")

    def setUp(self):
        self.prefix = f"t02-{uuid4().hex}"
        self.admin_login = f"{self.prefix}-operator"
        self.organizer_login = f"{self.prefix}-cabinet"
        with self.engine.begin() as connection:
            self.admin = access.create_admin(connection, self.admin_login, PASSWORD)
            self.admin_token = access.sign_in(connection, self.admin_login, PASSWORD)
            self.organizer = access.create_organizer(
                connection,
                admin_token=self.admin_token,
                name="Вымышленный центр",
                kind="training_center",
                login=self.organizer_login,
                password=PASSWORD,
            )

    def sign_in(self, login, password=PASSWORD, *, now=None):
        with self.engine.begin() as connection:
            if now is None:
                return access.sign_in(connection, login, password)
            with patch("dentcourse.access._now", return_value=now):
                return access.sign_in(connection, login, password)

    def authenticate(self, token, *, now=None, role=None):
        with self.engine.begin() as connection:
            if now is None:
                return access.authenticate(connection, token, role=role)
            with patch("dentcourse.access._now", return_value=now):
                return access.authenticate(connection, token, role=role)

    def read_session(self, token):
        with self.engine.connect() as connection:
            return connection.execute(
                sa.select(Session).where(
                    Session.token_digest == sha256(token.encode()).digest()
                )
            ).one()

    def test_db05_and_db06_installed_cli(self):
        first = f"{self.prefix}-cli-first"
        second = f"{self.prefix}-cli-second"
        with self.engine.connect() as connection:
            count = connection.scalar(sa.select(sa.func.count(Account.id)))

        for index, login in enumerate((first, second), 1):
            code, output = run_cli(login, PASSWORD)
            self.assertEqual(code, 0)
            self.assertIn("администратора создана".encode(), output)
            self.assertFalse(PASSWORD.encode() in output, "CLI echoed its password")
            self.assertFalse(b"$argon2" in output, "CLI printed a hash")
            self.assertFalse(
                os.environ["DATABASE_URL"].encode() in output, "CLI printed its DSN"
            )
            with self.engine.connect() as connection:
                self.assertEqual(
                    connection.scalar(sa.select(sa.func.count(Account.id))),
                    count + index,
                )

        def read_accounts():
            with self.engine.connect() as connection:
                return connection.execute(
                    sa.select(Account)
                    .where(Account.login.in_((first, second)))
                    .order_by(Account.login)
                ).all()

        accounts = read_accounts()
        self.assertEqual(len(accounts), 2)
        self.assertNotEqual(accounts[0].id, accounts[1].id)
        for account in accounts:
            self.assertEqual(
                (account.role, account.enabled, account.organizer_id),
                ("admin", True, None),
            )
            self.assertIs(extract_parameters(account.password_hash).type, Type.ID)
            self.assertTrue(PasswordHasher().verify(account.password_hash, PASSWORD))
        self.assertFalse(
            accounts[0].password_hash == accounts[1].password_hash,
            "Expected distinct salts",
        )

        code, output = run_cli(f" {first.upper()} ", NEW_PASSWORD)
        self.assertEqual(code, 1)
        self.assertIn("уже существует".encode(), output)
        self.assertFalse(NEW_PASSWORD.encode() in output, "CLI echoed its password")
        self.assertFalse(b"$argon2" in output, "CLI printed a hash")
        self.assertTrue(
            read_accounts() == accounts, "Duplicate changed credentials or rights"
        )
        with self.engine.connect() as connection:
            self.assertEqual(
                connection.scalar(sa.select(sa.func.count(Account.id))), count + 2
            )

    def test_cli_nonterminal_invalid_args_and_bad_dsn_are_safe(self):
        login = f"{self.prefix}-untouched"
        executable = Path(sys.executable).with_name("create-admin")
        no_tty = subprocess.run(
            [executable, login],
            input=PASSWORD.encode() + b"\n",
            capture_output=True,
            start_new_session=True,
            timeout=15,
        )
        self.assertEqual(no_tty.returncode, 1)
        self.assertIn("скрытым вводом".encode(), no_tty.stderr)
        self.assertFalse(
            PASSWORD.encode() in no_tty.stdout + no_tty.stderr, "CLI echoed piped input"
        )
        unexpected = subprocess.run(
            [executable, login, PASSWORD],
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(unexpected.returncode, 2)
        self.assertFalse(
            PASSWORD.encode() in unexpected.stdout + unexpected.stderr,
            "CLI echoed argv",
        )
        bad_dsn = "postgresql://test:synthetic-dsn-secret@/missing?host=/tmp/missing-t02-socket"
        code, output = run_cli(
            login, PASSWORD, environment=os.environ | {"DATABASE_URL": bad_dsn}
        )
        self.assertEqual(code, 1)
        for value in (
            "synthetic-dsn-secret",
            bad_dsn,
            PASSWORD,
            "$argon2",
            "Traceback",
        ):
            self.assertFalse(value.encode() in output, "CLI revealed error details")
        with self.engine.connect() as connection:
            self.assertIsNone(
                connection.scalar(sa.select(Account.id).where(Account.login == login))
            )

    def test_cli_sql_error_reports_no_database_parameters(self):
        schema = f"empty_{uuid4().hex}"
        with self.engine.begin() as connection:
            connection.execute(sa.schema.CreateSchema(schema))
        try:
            url = make_url(os.environ["DATABASE_URL"])
            options = f"{url.query.get('options', '')} -csearch_path={schema}"
            isolated_url = url.update_query_dict({"options": options}).render_as_string(
                hide_password=False
            )
            with patch.dict(os.environ, {"DATABASE_URL": isolated_url}):
                engine = create_db_engine()
                try:
                    with engine.connect() as connection:
                        self.assertEqual(
                            connection.scalar(sa.text("SELECT current_schema()")),
                            schema,
                        )
                        self.assertIsNone(
                            connection.scalar(sa.text("SELECT to_regclass('accounts')"))
                        )
                        self.assertEqual(
                            connection.exec_driver_sql(
                                "SHOW log_parameter_max_length_on_error"
                            ).scalar_one(),
                            "0",
                        )
                finally:
                    engine.dispose()

            checkpoint = postgres_log_checkpoint()
            code, output = run_cli(
                f"{self.prefix}-missing-table",
                PASSWORD,
                environment=os.environ | {"DATABASE_URL": isolated_url},
            )
            self.assertEqual(code, 1)
            self.assertIn("Не удалось создать администратора".encode(), output)
            for value in (PASSWORD, isolated_url, "$argon2", "Traceback", "INSERT"):
                self.assertFalse(
                    value.encode() in output, "CLI exposed database error details"
                )
            log = postgres_log_since(checkpoint)
            if log is not None:
                self.assertTrue(
                    b'relation "accounts" does not exist' in log,
                    "Expected a PostgreSQL undefined-table error from the CLI",
                )
                self.assertTrue(
                    any(
                        b"INSERT INTO accounts" in line and b"$1" in line
                        for line in log.splitlines()
                        if b"STATEMENT:" in line
                    ),
                    "PostgreSQL did not log the failed INSERT with bind placeholders",
                )
                self.assertFalse(
                    b"$argon2id$" in log or PASSWORD.encode() in log,
                    "PostgreSQL logged a password or password hash",
                )
        finally:
            with self.engine.begin() as connection:
                connection.execute(sa.schema.DropSchema(schema))

    def test_postgres_check_errors_keep_password_hash_and_session_digest_out_of_log(
        self,
    ):
        synthetic_token = "T" * 43
        digest = sha256(synthetic_token.encode()).hexdigest().encode()
        checkpoint = postgres_log_checkpoint()
        for table, operation in (
            (
                "accounts",
                lambda conn: access.create_admin(
                    conn, f"{self.prefix}-check", PASSWORD
                ),
            ),
            (
                "sessions",
                lambda conn: access.sign_in(conn, self.organizer_login, PASSWORD),
            ),
        ):
            with self.subTest(table=table), self.assertRaises(IntegrityError) as error:
                with self.engine.begin() as connection:
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table} ADD CONSTRAINT t02_reject_row CHECK (false) NOT VALID"
                    )
                    with patch(
                        "dentcourse.access.token_urlsafe", return_value=synthetic_token
                    ):
                        operation(connection)
            self.assertEqual(error.exception.orig.sqlstate, "23514")
            self.assertTrue(
                bool(error.exception.orig.diag.message_detail),
                "Expected failing-row DETAIL",
            )
        log = postgres_log_since(checkpoint)
        if log is not None:
            self.assertTrue(
                all(
                    any(
                        b"STATEMENT:" in line
                        and f"INSERT INTO {table}".encode() in line
                        and b"$1" in line
                        for line in log.splitlines()
                    )
                    for table in ("accounts", "sessions")
                ),
                "Expected both failed INSERT statements with PostgreSQL bind placeholders",
            )
            for value in (
                digest,
                synthetic_token.encode(),
                b"$argon2id$",
                PASSWORD.encode(),
                b"Failing row contains",
            ):
                self.assertFalse(
                    value in log, "PostgreSQL exposed sensitive values in its error log"
                )

    def test_organizer_setup_duplicate_and_role_rejections(self):
        other_login = f"{self.prefix}-lecturer"
        with self.engine.begin() as connection:
            lecturer = access.create_organizer(
                connection,
                admin_token=self.admin_token,
                login=other_login,
                password=PASSWORD,
                kind="lecturer",
                name="Вымышленный лектор",
            )
        self.assertEqual(self.authenticate(self.sign_in(other_login)), lecturer)
        organizer_token = self.sign_in(self.organizer_login)
        with self.engine.begin() as connection:
            kinds = (
                connection.execute(
                    sa.select(Organizer.kind).where(
                        Organizer.id.in_(
                            (lecturer.organizer_id, self.organizer.organizer_id)
                        )
                    )
                )
                .scalars()
                .all()
            )
            self.assertCountEqual(kinds, ["lecturer", "training_center"])
            before = connection.scalar(sa.select(sa.func.count(Organizer.id)))
            with self.assertRaises(access.DuplicateLogin):
                access.create_organizer(
                    connection,
                    admin_token=self.admin_token,
                    login=f" {other_login.upper()} ",
                    password=NEW_PASSWORD,
                    kind="lecturer",
                    name="Вымышленный дубликат",
                )
            with self.assertRaises(access.AccessDenied):
                access.create_organizer(
                    connection,
                    admin_token=organizer_token,
                    login=f"{other_login}-denied",
                    password=NEW_PASSWORD,
                    kind="lecturer",
                    name="Вымышленный отказ",
                )
            self.assertEqual(
                connection.scalar(sa.select(sa.func.count(Organizer.id))), before
            )
            for actor, target in (
                (organizer_token, lecturer.account_id),
                (self.admin_token, self.admin.account_id),
                (self.admin_token, -1),
                (self.admin_token, None),
                ("invalid", lecturer.account_id),
            ):
                with (
                    self.subTest(target=target),
                    self.assertRaises(access.AccessDenied),
                ):
                    access.change_organizer_password(
                        connection,
                        admin_token=actor,
                        account_id=target,
                        password=NEW_PASSWORD,
                    )
                with self.assertRaises(access.AccessDenied):
                    access.set_organizer_enabled(
                        connection, admin_token=actor, account_id=target, enabled=False
                    )
        self.assertEqual(self.authenticate(self.sign_in(other_login)), lecturer)

    def test_normalized_sign_in_stores_digest_and_sessions_are_independent(self):
        with self.assertRaises(access.AccessDenied):
            self.sign_in(self.organizer_login, NEW_PASSWORD)
        with self.assertRaises(access.AccessDenied):
            self.sign_in(f"{self.prefix}-missing")
        first = self.sign_in(f" {self.organizer_login.upper()} ")
        second = self.sign_in(self.organizer_login)
        self.assertFalse(
            first == second, "Independent sign-ins produced identical tokens"
        )
        for token in (first, second):
            self.assertEqual(len(token), 43)
            self.assertEqual(self.authenticate(token, role="organizer"), self.organizer)
            row = self.read_session(token)
            self.assertTrue(row.token_digest == sha256(token.encode()).digest())
            self.assertEqual(len(row.token_digest), 32)
            self.assertFalse(token.encode() in row.token_digest, "Stored the token")
            self.assertIsNone(row.revoked_at)
        with self.engine.begin() as connection:
            access.sign_out(connection, first)
        self.assertIsNotNone(self.read_session(first).revoked_at)
        with self.assertRaises(access.AccessDenied):
            self.authenticate(first)
        self.assertEqual(self.authenticate(second), self.organizer)
        with self.assertRaises(access.AccessDenied):
            self.authenticate(second, role="admin")

    def test_password_change_disable_and_enable(self):
        old_tokens = [self.sign_in(self.organizer_login) for _ in range(2)]
        account = {
            "admin_token": self.admin_token,
            "account_id": self.organizer.account_id,
        }
        with self.engine.begin() as connection:
            access.change_organizer_password(
                connection, **account, password=NEW_PASSWORD
            )
        for token in old_tokens:
            self.assertIsNotNone(self.read_session(token).revoked_at)
            with self.assertRaises(access.AccessDenied):
                self.authenticate(token)
        with self.assertRaises(access.AccessDenied):
            self.sign_in(self.organizer_login)
        new_tokens = [
            self.sign_in(self.organizer_login, NEW_PASSWORD) for _ in range(2)
        ]
        with self.engine.begin() as connection:
            access.set_organizer_enabled(connection, **account, enabled=False)
        for token in new_tokens:
            self.assertIsNotNone(self.read_session(token).revoked_at)
        with self.assertRaises(access.AccessDenied):
            self.sign_in(self.organizer_login, NEW_PASSWORD)
        with self.engine.begin() as connection:
            access.set_organizer_enabled(connection, **account, enabled=True)
        for token in old_tokens + new_tokens:
            with self.assertRaises(access.AccessDenied):
                self.authenticate(token)
        self.assertEqual(
            self.authenticate(self.sign_in(self.organizer_login, NEW_PASSWORD)),
            self.organizer,
        )

    def test_caller_can_roll_back_password_and_access_changes_with_later_operation(
        self,
    ):
        token = self.sign_in(self.organizer_login)
        account = {
            "admin_token": self.admin_token,
            "account_id": self.organizer.account_id,
        }
        with self.assertRaisesRegex(RuntimeError, "synthetic later failure"):
            with self.engine.begin() as connection:
                access.change_organizer_password(
                    connection, **account, password=NEW_PASSWORD
                )
                access.set_organizer_enabled(connection, **account, enabled=False)
                raise RuntimeError("synthetic later failure")
        self.assertIsNone(self.read_session(token).revoked_at)
        self.assertEqual(self.authenticate(token), self.organizer)
        self.assertEqual(
            self.authenticate(self.sign_in(self.organizer_login)), self.organizer
        )
        with self.assertRaises(access.AccessDenied):
            self.sign_in(self.organizer_login, NEW_PASSWORD)

    def test_trusted_admin_maintenance_revokes_sessions_and_can_rollback(self):
        first = self.admin_token
        second = self.sign_in(self.admin_login)
        account = {"account_id": self.admin.account_id}
        with self.assertRaisesRegex(RuntimeError, "synthetic rollback"):
            with self.engine.begin() as connection:
                access.change_admin_password(
                    connection, **account, password=NEW_PASSWORD
                )
                access.set_admin_enabled(connection, **account, enabled=False)
                raise RuntimeError("synthetic rollback")
        for token in (first, second):
            self.assertIsNone(self.read_session(token).revoked_at)
            self.assertEqual(self.authenticate(token), self.admin)
        self.assertEqual(self.authenticate(self.sign_in(self.admin_login)), self.admin)
        with self.assertRaises(access.AccessDenied):
            self.sign_in(self.admin_login, NEW_PASSWORD)

        with self.engine.begin() as connection:
            access.change_admin_password(connection, **account, password=NEW_PASSWORD)
        for token in (first, second):
            self.assertIsNotNone(self.read_session(token).revoked_at)
            with self.assertRaises(access.AccessDenied):
                self.authenticate(token)
        with self.assertRaises(access.AccessDenied):
            self.sign_in(self.admin_login)
        new_tokens = [self.sign_in(self.admin_login, NEW_PASSWORD) for _ in range(2)]
        with self.engine.begin() as connection:
            access.set_admin_enabled(connection, **account, enabled=False)
        for token in new_tokens:
            self.assertIsNotNone(self.read_session(token).revoked_at)
        with self.assertRaises(access.AccessDenied):
            self.sign_in(self.admin_login, NEW_PASSWORD)
        with self.engine.begin() as connection:
            access.set_admin_enabled(connection, **account, enabled=True)
        for token in (first, second, *new_tokens):
            with self.assertRaises(access.AccessDenied):
                self.authenticate(token)
        self.assertEqual(
            self.authenticate(self.sign_in(self.admin_login, NEW_PASSWORD)), self.admin
        )
        with self.engine.begin() as connection:
            organizer = {"account_id": self.organizer.account_id}
            with self.assertRaises(access.AccessDenied):
                access.change_admin_password(
                    connection, **organizer, password=NEW_PASSWORD
                )
            with self.assertRaises(access.AccessDenied):
                access.set_admin_enabled(connection, **organizer, enabled=False)
        self.assertEqual(
            self.authenticate(self.sign_in(self.organizer_login)), self.organizer
        )

    def test_idle_and_absolute_deadlines_for_both_roles(self):
        for login, principal, idle_minutes in (
            (self.admin_login, self.admin, 30),
            (self.organizer_login, self.organizer, 60),
        ):
            with self.subTest(role=principal.role):
                idle_at = START + timedelta(minutes=idle_minutes)
                just_live = self.sign_in(login, now=START)
                exact_idle = self.sign_in(login, now=START)
                past_idle = self.sign_in(login, now=START)
                self.assertEqual(
                    self.authenticate(just_live, now=idle_at - TICK), principal
                )
                self.assertEqual(
                    self.read_session(just_live).last_seen_at, idle_at - TICK
                )
                for token, now in ((exact_idle, idle_at), (past_idle, idle_at + TICK)):
                    with self.assertRaises(access.AccessDenied):
                        self.authenticate(token, now=now)
                    self.assertEqual(self.read_session(token).last_seen_at, START)

                absolute = START + timedelta(hours=8)
                token = self.sign_in(login, now=START)
                for minutes in range(20, 480, 20):
                    self.assertEqual(
                        self.authenticate(
                            token, now=START + timedelta(minutes=minutes)
                        ),
                        principal,
                    )
                self.assertEqual(
                    self.authenticate(token, now=absolute - TICK), principal
                )
                for now in (absolute, absolute + TICK):
                    with self.assertRaises(access.AccessDenied):
                        self.authenticate(token, now=now)
                    self.assertEqual(
                        self.read_session(token).last_seen_at, absolute - TICK
                    )
                    self.assertEqual(self.read_session(token).created_at, START)

    def test_admin_operations_recheck_the_admin_session(self):
        for mode in ("revoked", "idle", "absolute"):
            with self.subTest(mode=mode):
                token = self.sign_in(self.admin_login, now=START)
                now = START
                if mode == "revoked":
                    with (
                        self.engine.begin() as connection,
                        patch("dentcourse.access._now", return_value=START),
                    ):
                        access.sign_out(connection, token)
                elif mode == "idle":
                    now = START + timedelta(minutes=30)
                else:
                    now = START + timedelta(hours=8)
                    for minutes in range(20, 480, 20):
                        self.authenticate(token, now=START + timedelta(minutes=minutes))
                with (
                    self.engine.begin() as connection,
                    patch("dentcourse.access._now", return_value=now),
                ):
                    with self.assertRaises(access.AccessDenied):
                        access.create_organizer(
                            connection,
                            admin_token=token,
                            login=f"{self.prefix}-{mode}",
                            password=PASSWORD,
                            kind="lecturer",
                            name="Вымышленный лектор",
                        )
                    with self.assertRaises(access.AccessDenied):
                        access.set_organizer_enabled(
                            connection,
                            admin_token=token,
                            account_id=self.organizer.account_id,
                            enabled=False,
                        )

    def wait_for_blocked_peer(self, holder, future):
        blocker = holder.scalar(sa.select(sa.func.pg_backend_pid()))
        deadline = monotonic() + 10
        with self.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as observer:
            while monotonic() < deadline:
                if future.done():
                    raise AssertionError(
                        "Concurrent operation finished without waiting for the account lock"
                    )
                if observer.scalar(
                    sa.text("""
                    SELECT EXISTS (
                        SELECT FROM pg_stat_activity WHERE :blocker = ANY(pg_blocking_pids(pid))
                    )
                    """),
                    {"blocker": blocker},
                ):
                    return
                sleep(0.01)
        raise AssertionError("Concurrent operation did not wait for the account lock")

    def test_old_password_login_cannot_cross_password_change_or_disable(self):
        account = {
            "admin_token": self.admin_token,
            "account_id": self.organizer.account_id,
        }
        for mutation in ("change", "disable"):
            with (
                self.subTest(mutation=mutation),
                ThreadPoolExecutor(max_workers=1) as worker,
            ):
                old_password = PASSWORD if mutation == "change" else NEW_PASSWORD
                with self.engine.begin() as holder:
                    if mutation == "change":
                        access.change_organizer_password(
                            holder, **account, password=NEW_PASSWORD
                        )
                    else:
                        access.set_organizer_enabled(holder, **account, enabled=False)
                    login = worker.submit(
                        self.sign_in, self.organizer_login, old_password
                    )
                    self.wait_for_blocked_peer(holder, login)
                with self.assertRaises(access.AccessDenied):
                    login.result(timeout=10)
                with self.engine.connect() as connection:
                    self.assertEqual(
                        connection.scalar(
                            sa.select(sa.func.count(Session.id)).where(
                                Session.account_id == self.organizer.account_id
                            )
                        ),
                        0,
                    )

    def test_login_before_admin_revocation_is_revoked(self):
        account = {
            "admin_token": self.admin_token,
            "account_id": self.organizer.account_id,
        }

        def revoke(mutation):
            with self.engine.begin() as connection:
                if mutation == "change":
                    access.change_organizer_password(
                        connection, **account, password=NEW_PASSWORD
                    )
                else:
                    access.set_organizer_enabled(connection, **account, enabled=False)

        for mutation in ("change", "disable"):
            with (
                self.subTest(mutation=mutation),
                ThreadPoolExecutor(max_workers=1) as worker,
            ):
                password = PASSWORD if mutation == "change" else NEW_PASSWORD
                with self.engine.begin() as holder:
                    token = access.sign_in(holder, self.organizer_login, password)
                    revocation = worker.submit(revoke, mutation)
                    self.wait_for_blocked_peer(holder, revocation)
                revocation.result(timeout=10)
                self.assertIsNotNone(self.read_session(token).revoked_at)
                with self.assertRaises(access.AccessDenied):
                    self.authenticate(token)

    def test_trusted_admin_maintenance_serializes_with_logins(self):
        account = {"account_id": self.admin.account_id}

        def disable():
            with self.engine.begin() as connection:
                access.set_admin_enabled(connection, **account, enabled=False)

        with ThreadPoolExecutor(max_workers=1) as worker:
            with self.engine.begin() as holder:
                access.change_admin_password(holder, **account, password=NEW_PASSWORD)
                stale_login = worker.submit(self.sign_in, self.admin_login)
                self.wait_for_blocked_peer(holder, stale_login)
            with self.assertRaises(access.AccessDenied):
                stale_login.result(timeout=10)

            with self.engine.begin() as holder:
                token = access.sign_in(holder, self.admin_login, NEW_PASSWORD)
                pending_disable = worker.submit(disable)
                self.wait_for_blocked_peer(holder, pending_disable)
            pending_disable.result(timeout=10)
        self.assertIsNotNone(self.read_session(token).revoked_at)
        with self.assertRaises(access.AccessDenied):
            self.authenticate(token)
        with self.assertRaises(access.AccessDenied):
            self.sign_in(self.admin_login, NEW_PASSWORD)

    def test_use_and_revocation_serialize_in_both_orders(self):
        def logout(token):
            with self.engine.begin() as connection:
                access.sign_out(connection, token)

        first = self.sign_in(self.organizer_login)
        second = self.sign_in(self.organizer_login)
        with ThreadPoolExecutor(max_workers=1) as worker:
            with self.engine.begin() as holder:
                access.sign_out(holder, first)
                use = worker.submit(self.authenticate, first)
                self.wait_for_blocked_peer(holder, use)
            with self.assertRaises(access.AccessDenied):
                use.result(timeout=10)
            with self.engine.begin() as holder:
                self.assertEqual(access.authenticate(holder, second), self.organizer)
                revoke = worker.submit(logout, second)
                self.wait_for_blocked_peer(holder, revoke)
            revoke.result(timeout=10)
        with self.assertRaises(access.AccessDenied):
            self.authenticate(second)
