import hashlib
import os
import re
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session as OrmSession

from dentcourse.db import create_db_engine
from dentcourse.models import (
    Account,
    Base,
    City,
    Course,
    CourseVersion,
    Direction,
    Level,
    Organizer,
    Session,
    VersionDirection,
    VersionLevel,
)


BACKEND = Path(__file__).resolve().parents[1]
SUBJECT_TABLES = {
    "accounts",
    "cities",
    "course_versions",
    "courses",
    "directions",
    "levels",
    "organizers",
    "sessions",
    "version_directions",
    "version_levels",
}
SNAPSHOT = {
    "title": "Вымышленный курс",
    "theory_program": "Пример теоретической программы",
    "practice_program": None,
    "lecturer": "Тестовый лектор",
    "requirements": "Базовые знания",
    "format": "online",
    "tzid": "Europe/Moscow",
    "starts_at": datetime(2030, 1, 15, 9, tzinfo=timezone.utc),
    "ends_at": datetime(2030, 1, 15, 17, tzinfo=timezone.utc),
    "price_rub": Decimal("0.00"),
    "external_url": "https://example.invalid/test-course",
}


def insert_id(connection, model, **values):
    return connection.scalar(sa.insert(model).values(**values).returning(model.id))


def add_organizer(connection, kind="lecturer"):
    organizer_id = insert_id(
        connection, Organizer, name="Вымышленный кабинет", kind=kind
    )
    account_id = insert_id(
        connection,
        Account,
        organizer_id=organizer_id,
        role="organizer",
        login=f"organizer-{uuid4().hex}",
        password_hash="fixture-placeholder",
    )
    return organizer_id, account_id


def add_draft(connection, organizer_id):
    course_id = insert_id(connection, Course, organizer_id=organizer_id)
    draft_id = insert_id(connection, CourseVersion, course_id=course_id, kind="draft")
    return course_id, draft_id


def add_snapshot(connection, course_id, *, direction=1, level=1, **overrides):
    version_id = insert_id(
        connection,
        CourseVersion,
        course_id=course_id,
        kind="snapshot",
        **(SNAPSHOT | overrides),
    )
    if direction is not None:
        connection.execute(
            sa.insert(VersionDirection).values(
                version_id=version_id, direction_id=direction
            )
        )
    if level is not None:
        connection.execute(
            sa.insert(VersionLevel).values(version_id=version_id, level_id=level)
        )
    return version_id


def database_snapshot(connection):
    inspector = sa.inspect(connection)
    tables = sorted(inspector.get_table_names())
    structures = []
    contents = []
    for table in Base.metadata.sorted_tables:
        name = table.name
        structures.append(
            (
                [
                    {**column, "type": str(column["type"])}
                    for column in inspector.get_columns(name)
                ],
                inspector.get_pk_constraint(name),
                inspector.get_foreign_keys(name),
                inspector.get_unique_constraints(name),
                inspector.get_check_constraints(name),
                inspector.get_indexes(name),
            )
        )
        current_table = sa.Table(name, sa.MetaData(), autoload_with=connection)
        contents.append(connection.execute(current_table.select().order_by(*current_table.primary_key)).all())
    triggers = connection.execute(
        sa.text("""
        SELECT event_object_table, trigger_name, event_manipulation, action_statement
        FROM information_schema.triggers
        WHERE event_object_schema = current_schema()
        ORDER BY 1, 2, 3
        """)
    ).all()
    return (
        tables,
        structures,
        contents,
        triggers,
        MigrationContext.configure(connection).get_current_revision(),
    )


class ConnectionConfigurationTests(unittest.TestCase):
    def test_missing_and_invalid_url(self):
        invalid_options = [
            ({}, "Set DATABASE_URL"),
            ({"DATABASE_URL": "sqlite:///:memory:"}, "must use PostgreSQL"),
            (
                {"DATABASE_URL": "synthetic-sensitive-value"},
                "is not a valid PostgreSQL URL",
            ),
        ]
        for environment, expected in invalid_options:
            with patch.dict(os.environ, environment, clear=True):
                with self.assertRaisesRegex(RuntimeError, expected) as error:
                    create_db_engine()
                self.assertNotIn("synthetic-sensitive-value", str(error.exception))
                self.assertIsNone(error.exception.__cause__)


class PostgreSQLSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_db_engine()
        cls.addClassCleanup(cls.engine.dispose)
        if sa.inspect(cls.engine).get_table_names():
            raise RuntimeError(
                "Run schema tests against an empty isolated test database"
            )
        cls.alembic = Config(BACKEND / "alembic.ini")
        command.upgrade(cls.alembic, "0001")

    def setUp(self):
        with self.engine.begin() as connection:
            self.organizer_id, self.account_id = add_organizer(connection)
            self.course_id, self.draft_id = add_draft(connection, self.organizer_id)

    def assert_rejected(self, constraint, operation, *, at_commit=False):
        with self.engine.connect() as connection:
            transaction = connection.begin()
            try:
                if at_commit:
                    operation(connection)
                with self.assertRaises(IntegrityError) as error:
                    if at_commit:
                        transaction.commit()
                    else:
                        operation(connection)
                if constraint is None:
                    self.assertEqual(error.exception.orig.sqlstate, "23502")
                else:
                    self.assertEqual(
                        error.exception.orig.diag.constraint_name, constraint
                    )
            finally:
                transaction.rollback()

    def test_db02_upgrade_preserves_schema_and_rows(self):
        specification = (BACKEND.parent / "docs" / "spec.md").read_text()
        taxonomy = specification.split("#### Направления и уровни подготовки", 1)[1]
        taxonomy = taxonomy.split("**Сценарий приёмки:", 1)[0]
        expected_directions = [
            (int(id_), name)
            for id_, name in re.findall(r"^(\d+)\. (.+)$", taxonomy, re.M)
        ]
        expected_levels = list(enumerate(re.findall(r"\*\*«([^»]+)»\*\*", taxonomy), 1))
        with self.engine.connect() as connection:
            before = database_snapshot(connection)
            self.assertEqual(set(before[0]), SUBJECT_TABLES | {"alembic_version"})
            self.assertEqual(before[-1], "0001")
            self.assertEqual(len(expected_directions), 24)
            self.assertEqual(len(expected_levels), 2)
            self.assertEqual(
                connection.execute(sa.select(Direction).order_by(Direction.id)).all(),
                expected_directions,
            )
            self.assertEqual(
                connection.execute(sa.select(Level).order_by(Level.id)).all(),
                expected_levels,
            )
        command.upgrade(self.alembic, "0001")
        with self.engine.connect() as connection:
            self.assertEqual(database_snapshot(connection), before)
        with OrmSession(self.engine) as session:
            course = session.get(Course, self.course_id)
            draft = session.get(CourseVersion, self.draft_id)
            self.assertEqual(course.organizer_id, self.organizer_id)
            self.assertEqual(course.revision, 1)
            self.assertEqual(draft.course_id, course.id)
            self.assertIsNone(draft.theory_program)
            self.assertIsNone(draft.price_rub)

    def test_required_organizer_and_roles(self):
        for values, constraint in (
            ({"name": None, "kind": "lecturer"}, None),
            ({"name": "\t\n", "kind": "lecturer"}, "ck_organizers_name"),
            ({"name": "Вымышленный кабинет", "kind": None}, None),
            ({"name": "Вымышленный кабинет", "kind": "admin"}, "ck_organizers_kind"),
        ):
            with self.subTest(values=values):
                self.assert_rejected(
                    constraint, lambda conn: insert_id(conn, Organizer, **values)
                )
        self.assert_rejected(
            "ck_organizers_required_account",
            lambda conn: insert_id(
                conn, Organizer, name="Вымышленный кабинет", kind="lecturer"
            ),
            at_commit=True,
        )
        self.assert_rejected(
            "ck_organizers_required_account",
            lambda conn: conn.execute(
                sa.delete(Account).where(Account.id == self.account_id)
            ),
            at_commit=True,
        )
        with self.engine.begin() as connection:
            center_id, _ = add_organizer(connection, "training_center")
            for login in ("fixture-admin-a", "fixture-admin-b"):
                insert_id(
                    connection,
                    Account,
                    login=login,
                    password_hash="fixture-placeholder",
                    role="admin",
                )
        self.assertNotEqual(center_id, self.organizer_id)

        for role, owner, login, constraint in (
            ("organizer", None, "missing-owner", "ck_accounts_role_organizer"),
            (
                "admin",
                self.organizer_id,
                "admin-with-owner",
                "ck_accounts_role_organizer",
            ),
            ("visitor", None, "bad-role", "ck_accounts_role_organizer"),
            ("admin", None, " \t ", "ck_accounts_login"),
            ("admin", None, " FIXTURE-ADMIN-A ", "ux_accounts_normalized_login"),
            (
                "organizer",
                self.organizer_id,
                "second-account",
                "uq_accounts_organizer_id",
            ),
            (
                "organizer",
                -1,
                "unknown-organizer",
                "fk_accounts_organizer_id_organizers",
            ),
        ):
            with self.subTest(login=login):
                self.assert_rejected(
                    constraint,
                    lambda conn: insert_id(
                        conn,
                        Account,
                        role=role,
                        organizer_id=owner,
                        login=login,
                        password_hash="fixture-placeholder",
                    ),
                )

    def test_session_digest_and_owner_reference(self):
        digest = hashlib.sha256(b"synthetic input for session digest").digest()
        with self.engine.begin() as connection:
            insert_id(
                connection, Session, account_id=self.account_id, token_digest=digest
            )
        for account, token_digest, constraint in (
            (self.account_id, digest, "uq_sessions_token_digest"),
            (self.account_id, b"short", "ck_sessions_token_digest_size"),
            (-1, b"\0" * 32, "fk_sessions_account_id_accounts"),
        ):
            with self.subTest(constraint=constraint):
                self.assert_rejected(
                    constraint,
                    lambda conn: insert_id(
                        conn,
                        Session,
                        account_id=account,
                        token_digest=token_digest,
                    ),
                )

    def test_course_must_keep_its_draft_and_owner(self):
        self.assert_rejected(
            "ck_courses_required_draft",
            lambda conn: insert_id(conn, Course, organizer_id=self.organizer_id),
            at_commit=True,
        )
        self.assert_rejected(
            "ck_courses_required_draft",
            lambda conn: conn.execute(
                sa.delete(CourseVersion).where(CourseVersion.id == self.draft_id)
            ),
            at_commit=True,
        )
        self.assert_rejected(
            "uq_course_versions_course_id_kind",
            lambda conn: insert_id(
                conn, CourseVersion, course_id=self.course_id, kind="draft"
            ),
        )
        self.assert_rejected(
            "fk_courses_organizer_id_organizers",
            lambda conn: insert_id(conn, Course, organizer_id=-1),
        )
        self.assert_rejected(
            "fk_course_versions_course_id_courses",
            lambda conn: insert_id(conn, CourseVersion, course_id=-1, kind="draft"),
        )
        self.assert_rejected(
            "ck_courses_identity",
            lambda conn: conn.execute(
                sa.update(Course).where(Course.id == self.course_id).values(id=-1)
            ),
        )

        def move_draft(connection):
            other_course_id = insert_id(
                connection, Course, organizer_id=self.organizer_id
            )
            connection.execute(
                sa.update(CourseVersion)
                .where(CourseVersion.id == self.draft_id)
                .values(course_id=other_course_id)
            )

        self.assert_rejected("ck_courses_required_draft", move_draft, at_commit=True)

    def test_publication_states_and_snapshot_replacement(self):
        state = sa.update(Course).where(Course.id == self.course_id)
        self.assert_rejected(
            "ck_courses_required_snapshot",
            lambda conn: conn.execute(state.values(publication_state="published")),
            at_commit=True,
        )
        with self.engine.begin() as connection:
            connection.execute(state.values(publication_state="blocked"))
        with self.engine.begin() as connection:
            connection.execute(
                state.values(publication_state="published", published_at=sa.func.now())
            )
            snapshot_id = add_snapshot(connection, self.course_id)
        self.assert_rejected(
            "uq_course_versions_course_id_kind",
            lambda conn: add_snapshot(conn, self.course_id),
        )
        remove_snapshot = sa.delete(CourseVersion).where(
            CourseVersion.id == snapshot_id
        )
        self.assert_rejected(
            "ck_courses_required_snapshot",
            lambda conn: conn.execute(remove_snapshot),
            at_commit=True,
        )
        with self.engine.begin() as connection:
            connection.execute(state.values(publication_state="unpublished"))
        with self.engine.connect() as connection:
            self.assertEqual(
                connection.scalar(
                    sa.select(CourseVersion.kind).where(CourseVersion.id == snapshot_id)
                ),
                "snapshot",
            )
        with self.engine.begin() as connection:
            connection.execute(remove_snapshot)
            self.assertIsNone(
                connection.scalar(
                    sa.select(VersionDirection.version_id).where(
                        VersionDirection.version_id == snapshot_id
                    )
                )
            )
            self.assertIsNone(
                connection.scalar(
                    sa.select(VersionLevel.version_id).where(
                        VersionLevel.version_id == snapshot_id
                    )
                )
            )
            add_snapshot(
                connection, self.course_id, practice_program="Вымышленная практика"
            )
            connection.execute(state.values(publication_state="blocked"))

    def test_missing_snapshot_fields_and_invalid_values(self):
        required = set(SNAPSHOT) - {"practice_program"}
        for field in sorted(required):
            with self.subTest(field=field):
                self.assert_rejected(
                    "ck_course_versions_snapshot_fields",
                    lambda conn: add_snapshot(conn, self.course_id, **{field: None}),
                )
        for invalid, constraint in (
            ({"theory_program": " \t\n"}, "snapshot_fields"),
            ({"format": "offline"}, "snapshot_fields"),
            ({"format": "hybrid"}, "format"),
            ({"external_url": "javascript:alert(1)"}, "snapshot_fields"),
            ({"ends_at": datetime(2030, 1, 14, tzinfo=timezone.utc)}, "time_order"),
            ({"price_rub": Decimal("-1.01")}, "price"),
            ({"price_rub": Decimal("NaN")}, "price"),
        ):
            with self.subTest(invalid=invalid):
                self.assert_rejected(
                    f"ck_course_versions_{constraint}",
                    lambda conn: add_snapshot(conn, self.course_id, **invalid),
                )

    def test_offline_city_and_zone(self):
        with self.engine.begin() as connection:
            city_id = insert_id(
                connection,
                City,
                name="Вымышленный город",
                region="Вымышленная область",
                tzid="Europe/Moscow",
            )
        for format_, tzid, constraint in (
            ("online", "Europe/Moscow", "ck_course_versions_city_format"),
            ("offline", None, "ck_course_versions_city_format"),
            ("offline", "Europe/Samara", "fk_course_versions_city_id_cities"),
        ):
            with self.subTest(format=format_, tzid=tzid):
                self.assert_rejected(
                    constraint,
                    lambda conn: add_snapshot(
                        conn, self.course_id, city_id=city_id, tzid=tzid, format=format_
                    ),
                )
        with self.engine.begin() as connection:
            version_id = add_snapshot(
                connection,
                self.course_id,
                city_id=city_id,
                format="offline",
                price_rub=Decimal("1500.01"),
            )
        with OrmSession(self.engine) as session:
            version = session.get(CourseVersion, version_id)
            self.assertEqual(version.price_rub, Decimal("1500.01"))
            self.assertIsNone(version.practice_program)

    def test_snapshot_taxonomy_is_required_on_commit(self):
        for column in ("direction", "level"):
            self.assert_rejected(
                f"ck_course_versions_required_{column}",
                lambda conn: add_snapshot(conn, self.course_id, **{column: None}),
                at_commit=True,
            )
        with self.engine.begin() as connection:
            snapshot_id = add_snapshot(connection, self.course_id)
        for model, key in ((VersionDirection, "direction"), (VersionLevel, "level")):
            with self.subTest(key=key):
                rows = model.version_id == snapshot_id
                constraint = f"ck_course_versions_required_{key}"
                self.assert_rejected(
                    constraint,
                    lambda conn: conn.execute(sa.delete(model).where(rows)),
                    at_commit=True,
                )
                self.assert_rejected(
                    constraint,
                    lambda conn: conn.execute(
                        sa.update(model).where(rows).values(version_id=self.draft_id),
                    ),
                    at_commit=True,
                )
                self.assert_rejected(
                    f"pk_{model.__tablename__}",
                    lambda conn: conn.execute(
                        sa.insert(model).values(
                            version_id=snapshot_id, **{f"{key}_id": 1}
                        ),
                    ),
                )
                self.assert_rejected(
                    f"fk_{model.__tablename__}_{key}_id_{key}s",
                    lambda conn: conn.execute(
                        sa.insert(model).values(
                            version_id=snapshot_id, **{f"{key}_id": -1}
                        ),
                    ),
                )

    def test_concurrent_removals_cannot_lose_the_last_direction(self):
        for isolation, expected_code in (
            ("READ COMMITTED", "23514"),
            ("REPEATABLE READ", "40001"),
        ):
            with self.subTest(isolation=isolation):
                with self.engine.begin() as connection:
                    course_id, _ = add_draft(connection, self.organizer_id)
                    snapshot_id = add_snapshot(connection, course_id)
                    connection.execute(
                        sa.insert(VersionDirection).values(
                            version_id=snapshot_id, direction_id=2
                        )
                    )
                with self.engine.connect().execution_options(
                    isolation_level=isolation
                ) as first:
                    with self.engine.connect().execution_options(
                        isolation_level=isolation
                    ) as second:
                        remove_direction = sa.delete(VersionDirection).where(
                            VersionDirection.version_id == snapshot_id
                        )
                        first.execute(
                            remove_direction.where(VersionDirection.direction_id == 1)
                        )
                        second.execute(
                            remove_direction.where(VersionDirection.direction_id == 2)
                        )
                        first.commit()
                        with self.assertRaises(DBAPIError) as error:
                            second.commit()
                        self.assertEqual(error.exception.orig.sqlstate, expected_code)
                with self.engine.connect() as connection:
                    remaining = connection.scalars(
                        sa.select(VersionDirection.direction_id).where(
                            VersionDirection.version_id == snapshot_id
                        )
                    ).all()
                    self.assertEqual(remaining, [2])
