from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from queue import Queue
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from dentcourse import access, courses
from dentcourse.course_data import CourseData, InvalidCourseInput
from dentcourse.db import create_db_engine
from dentcourse.models import (
    Account,
    City,
    Course,
    CourseVersion,
    Session,
    VersionDirection,
    VersionLevel,
)


BACKEND = Path(__file__).resolve().parents[1]
PASSWORD = "synthetic-course-test-passphrase"
COMPLETE = CourseData(
    title="Вымышленный онлайн-курс",
    theory_program="Теория для вымышленного занятия",
    lecturer="Вымышленный лектор",
    requirements="Базовые знания",
    format="online",
    starts_at=datetime(2030, 1, 15, 10),
    ends_at=datetime(2030, 1, 15, 17),
    price_rub=Decimal("1500.01"),
    external_url="https://example.invalid/course?from=catalog",
    direction_ids=(1, 2),
    level_ids=(1,),
)


class CourseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_db_engine()
        cls.addClassCleanup(cls.engine.dispose)
        command.upgrade(Config(BACKEND / "alembic.ini"), "head")

    def setUp(self):
        prefix = f"t03-{uuid4().hex}"
        self.login_a = prefix + "-a"
        with self.engine.begin() as connection:
            self.admin_a, self.admin_b = [
                self.create_admin(connection, prefix + suffix)
                for suffix in ("-admin-a", "-admin-b")
            ]
            self.owner_a, self.owner_b = [
                access.create_organizer(
                    connection,
                    admin_token=self.admin_a,
                    name="Вымышленный кабинет",
                    kind=kind,
                    login=login,
                    password=PASSWORD,
                )
                for kind, login in (
                    ("training_center", self.login_a),
                    ("lecturer", prefix + "-b"),
                )
            ]
            self.a = access.sign_in(connection, self.login_a, PASSWORD)
            self.a2 = access.sign_in(connection, self.login_a, PASSWORD)
            self.b = access.sign_in(connection, prefix + "-b", PASSWORD)

    @staticmethod
    def create_admin(connection, login):
        access.create_admin(connection, login, PASSWORD)
        return access.sign_in(connection, login, PASSWORD)

    def call(self, operation, token, **kwargs):
        with self.engine.begin() as connection:
            return operation(connection, token, **kwargs)

    @staticmethod
    def course_arg(resource):
        status = resource.status if isinstance(resource, courses.Draft) else resource
        return {"course_id": status.course_id, "expected_revision": status.revision}

    def create_and_save(self, data=COMPLETE, *, token=None):
        token = token or self.a
        created = self.call(courses.create_course, token)
        return self.call(
            courses.save_draft, token, **self.course_arg(created), data=data
        )

    def publish(self, resource):
        return self.call(courses.publish_course, self.a, **self.course_arg(resource))

    def read_course(self, course_id):
        return self.call(courses.get_draft, self.a, course_id=course_id)

    def course_rows(self, course_id, *, connection=None):
        if connection is None:
            with self.engine.connect() as own:
                return self.course_rows(course_id, connection=own)
        course = connection.execute(
            sa.select(Course).where(Course.id == course_id)
        ).one()
        versions = connection.execute(
            sa.select(CourseVersion)
            .where(CourseVersion.course_id == course_id)
            .order_by(CourseVersion.kind)
        ).all()
        links = {}
        for model, column in (
            (VersionDirection, VersionDirection.direction_id),
            (VersionLevel, VersionLevel.level_id),
        ):
            links[model.__tablename__] = connection.execute(
                sa.select(model)
                .join(CourseVersion, CourseVersion.id == model.version_id)
                .where(CourseVersion.course_id == course_id)
                .order_by(model.version_id, column)
            ).all()
        return course, versions, links

    def test_owner_only_listing_loading_saving_and_publishing(self):
        first = self.call(courses.create_course, self.a)
        self.assertEqual(first.data, CourseData())
        self.assertEqual(first.status.revision, 1)
        self.assertEqual(first.status.publication_state, "unpublished")
        mine = self.call(
            courses.save_draft, self.a2, **self.course_arg(first), data=COMPLETE
        )
        theirs = self.create_and_save(
            replace(COMPLETE, title="Другой курс"), token=self.b
        )
        first_id, second_id = mine.status.course_id, theirs.status.course_id
        self.assertEqual(self.read_course(first_id), mine)
        self.assertEqual(
            self.call(courses.list_courses, self.a),
            (courses.CourseSummary(mine.status, COMPLETE.title),),
        )
        self.assertEqual(
            self.call(courses.list_courses, self.b),
            (courses.CourseSummary(theirs.status, "Другой курс"),),
        )

        before = self.course_rows(first_id), self.course_rows(second_id)
        for token in (self.b, self.admin_a, self.admin_b, None):
            with self.engine.begin() as connection:
                for operation, arguments in (
                    (courses.get_draft, {"course_id": first_id}),
                    (
                        courses.save_draft,
                        self.course_arg(mine)
                        | {"data": CourseData(title="Чужая правка")},
                    ),
                    (courses.publish_course, self.course_arg(mine)),
                    (courses.unpublish_course, self.course_arg(mine)),
                ):
                    with (
                        self.subTest(operation=operation.__name__),
                        self.assertRaises(access.AccessDenied),
                    ):
                        operation(connection, token, **arguments)
        for token in (self.admin_a, self.admin_b, None):
            for operation in (courses.create_course, courses.list_courses):
                with self.assertRaises(access.AccessDenied):
                    self.call(operation, token)
        for token in (self.a, self.b, None):
            for operation in (courses.block_course, courses.permit_publication):
                with self.assertRaises(access.AccessDenied):
                    self.call(operation, token, **self.course_arg(mine))
        with self.assertRaises(access.AccessDenied) as missing:
            self.call(courses.get_draft, self.b, course_id=-1)
        with self.assertRaises(access.AccessDenied) as foreign:
            self.call(courses.get_draft, self.b, course_id=first_id)
        self.assertEqual(str(missing.exception), str(foreign.exception))
        self.assertEqual(
            (self.course_rows(first_id), self.course_rows(second_id)), before
        )

    def test_publication_copies_fields_and_links_and_draft_edits_stay_private(self):
        draft = self.create_and_save()
        first = self.publish(draft)
        row, versions, links = self.course_rows(first.course_id)
        self.assertEqual(
            (row.publication_state, row.revision),
            ("published", draft.status.revision + 1),
        )
        self.assertIsNotNone(first.published_at)
        old_snapshot = versions[1]
        self.assertEqual(old_snapshot.kind, "snapshot")
        self.assertIsNone(old_snapshot.practice_program)
        self.assertEqual(
            (old_snapshot.title, old_snapshot.theory_program),
            (COMPLETE.title, COMPLETE.theory_program),
        )
        self.assertEqual(old_snapshot.price_rub, Decimal("1500.01"))
        self.assertEqual(old_snapshot.tzid, "Europe/Moscow")
        self.assertEqual(
            old_snapshot.starts_at.astimezone(timezone.utc),
            datetime(2030, 1, 15, 7, tzinfo=timezone.utc),
        )
        self.assertEqual(
            {
                row.direction_id
                for row in links["version_directions"]
                if row.version_id == old_snapshot.id
            },
            {1, 2},
        )
        self.assertEqual(
            {
                row.level_id
                for row in links["version_levels"]
                if row.version_id == old_snapshot.id
            },
            {1},
        )

        changed = replace(
            COMPLETE,
            title="Рабочая правка",
            price_rub=Decimal("0"),
            practice_program="Практика",
            direction_ids=(3,),
            level_ids=(2,),
        )
        revised = self.call(
            courses.save_draft, self.a, **self.course_arg(first), data=changed
        )
        self.assertEqual(self.course_rows(first.course_id)[1][1], old_snapshot)
        self.assertEqual(revised.data.price_rub, Decimal("0.00"))
        second = self.publish(revised)
        _, versions, links = self.course_rows(first.course_id)
        self.assertEqual(second.revision, revised.status.revision + 1)
        self.assertEqual(len(versions), 2)
        snapshot = versions[1]
        self.assertEqual(
            (
                snapshot.id,
                snapshot.title,
                snapshot.practice_program,
                snapshot.price_rub,
            ),
            (old_snapshot.id, changed.title, changed.practice_program, Decimal("0.00")),
        )
        self.assertEqual(
            {
                row.direction_id
                for row in links["version_directions"]
                if row.version_id == snapshot.id
            },
            {3},
        )
        self.assertEqual(
            {
                row.level_id
                for row in links["version_levels"]
                if row.version_id == snapshot.id
            },
            {2},
        )

    def test_incomplete_publication_keeps_latest_snapshot_and_does_not_touch_session(
        self,
    ):
        published = self.publish(self.create_and_save())
        for change in (
            {"theory_program": None},
            {"theory_program": " \t"},
            {"direction_ids": ()},
            {"level_ids": ()},
            {"title": None},
            {"lecturer": " "},
            {"requirements": None},
            {"format": None, "starts_at": None, "ends_at": None},
            {"starts_at": None},
            {"ends_at": None},
            {"price_rub": None},
            {"external_url": ""},
            {"format": "offline", "starts_at": None, "ends_at": None},
        ):
            with self.subTest(change=change):
                current = self.read_course(published.course_id)
                draft = self.call(
                    courses.save_draft,
                    self.a,
                    **self.course_arg(current),
                    data=replace(COMPLETE, **change),
                )
                before = self.course_rows(published.course_id)
                with self.engine.begin() as connection:
                    activity = connection.execute(
                        sa.select(Session.id, Session.last_seen_at).where(
                            Session.account_id == self.owner_a.account_id
                        )
                    ).all()
                    with self.assertRaises(InvalidCourseInput):
                        courses.publish_course(
                            connection, self.a, **self.course_arg(draft)
                        )
                    self.assertEqual(
                        connection.execute(
                            sa.select(Session.id, Session.last_seen_at).where(
                                Session.account_id == self.owner_a.account_id
                            )
                        ).all(),
                        activity,
                    )
                self.assertEqual(self.course_rows(published.course_id), before)
        empty = self.call(courses.create_course, self.a)
        with self.assertRaises(InvalidCourseInput):
            self.publish(empty)
        self.assertEqual(len(self.course_rows(empty.status.course_id)[1]), 1)

    def test_storage_failure_during_link_copy_rolls_back_the_entire_publication(self):
        first = self.publish(self.create_and_save())
        changed = replace(
            COMPLETE,
            title="Новый снимок",
            theory_program="Новая теория",
            direction_ids=(3,),
            level_ids=(2,),
        )
        complete = self.call(
            courses.save_draft, self.a, **self.course_arg(first), data=changed
        )
        first_publication = self.create_and_save(changed)
        for draft in (complete, first_publication):
            course_id = draft.status.course_id
            before = self.course_rows(course_id)
            with self.engine.begin() as connection:
                connection.exec_driver_sql(
                    "ALTER TABLE version_levels ADD CONSTRAINT t03_copy_failure CHECK (level_id <> 2) NOT VALID"
                )
                with self.assertRaises(IntegrityError) as error:
                    courses.publish_course(connection, self.a, **self.course_arg(draft))
                self.assertEqual(
                    error.exception.orig.diag.constraint_name, "t03_copy_failure"
                )
                self.assertEqual(
                    self.course_rows(course_id, connection=connection), before
                )
                connection.exec_driver_sql(
                    "ALTER TABLE version_levels DROP CONSTRAINT t03_copy_failure"
                )
            self.assertEqual(self.course_rows(course_id), before)

    def test_owner_and_moderator_transitions_keep_snapshot_and_require_explicit_publish(
        self,
    ):
        published = self.publish(self.create_and_save())
        hidden = self.call(
            courses.unpublish_course, self.a, **self.course_arg(published)
        )
        snapshot = self.course_rows(published.course_id)[1][1]
        self.assertEqual(hidden.publication_state, "unpublished")
        self.assertEqual(hidden.published_at, published.published_at)
        self.assertEqual(hidden.revision, published.revision + 1)
        blocked = self.call(
            courses.block_course, self.admin_a, **self.course_arg(hidden)
        )
        self.assertEqual(blocked.publication_state, "blocked")
        self.assertEqual(
            self.call(courses.unpublish_course, self.a, **self.course_arg(blocked)),
            blocked,
        )
        draft = self.call(
            courses.save_draft,
            self.a,
            **self.course_arg(blocked),
            data=replace(COMPLETE, title="Изменения после запрета"),
        )
        with self.assertRaises(courses.PublicationBlocked):
            self.publish(draft)
        allowed = self.call(
            courses.permit_publication, self.admin_b, **self.course_arg(draft)
        )
        self.assertEqual(allowed.publication_state, "unpublished")
        self.assertEqual(self.course_rows(published.course_id)[1][1], snapshot)
        self.assertEqual(self.publish(allowed).publication_state, "published")
        self.assertEqual(
            self.course_rows(published.course_id)[1][1].title, "Изменения после запрета"
        )

    def test_existing_disable_path_revokes_sessions_and_only_withdraws_published_courses(
        self,
    ):
        active = self.publish(self.create_and_save())
        blocked = self.call(
            courses.block_course,
            self.admin_a,
            **self.course_arg(self.publish(self.create_and_save())),
        )
        unpublished = self.create_and_save().status
        other = self.create_and_save(token=self.b)
        self.call(courses.publish_course, self.b, **self.course_arg(other))
        unchanged = {
            id_: self.course_rows(id_)
            for id_ in (
                blocked.course_id,
                unpublished.course_id,
                other.status.course_id,
            )
        }
        active_before = self.course_rows(active.course_id)
        settings = {"account_id": self.owner_a.account_id}
        with self.assertRaisesRegex(RuntimeError, "later operation"):
            with self.engine.begin() as connection:
                access.set_organizer_enabled(
                    connection, admin_token=self.admin_a, enabled=False, **settings
                )
                raise RuntimeError("later operation")
        self.assertEqual(self.course_rows(active.course_id), active_before)
        self.call(courses.list_courses, self.a2)

        with self.engine.begin() as connection:
            access.set_organizer_enabled(
                connection, admin_token=self.admin_b, enabled=False, **settings
            )
        now = self.course_rows(active.course_id)
        self.assertEqual(
            (now[0].publication_state, now[0].revision),
            ("unpublished", active.revision + 1),
        )
        self.assertEqual(now[1:], active_before[1:])
        self.assertEqual({id_: self.course_rows(id_) for id_ in unchanged}, unchanged)
        for token in (self.a, self.a2):
            with self.assertRaises(access.AccessDenied):
                self.call(courses.get_draft, token, course_id=active.course_id)
        with self.engine.begin() as connection, self.assertRaises(access.AccessDenied):
            access.sign_in(connection, self.login_a, PASSWORD)
        with self.engine.begin() as connection:
            access.set_organizer_enabled(
                connection, admin_token=self.admin_a, enabled=True, **settings
            )
            replacement = access.sign_in(connection, self.login_a, PASSWORD)
        for token in (self.a, self.a2):
            with self.assertRaises(access.AccessDenied):
                self.call(courses.list_courses, token)
        restored = self.call(courses.get_draft, replacement, course_id=active.course_id)
        self.assertEqual(restored.status.publication_state, "unpublished")
        self.assertEqual(
            self.call(
                courses.publish_course, replacement, **self.course_arg(restored)
            ).publication_state,
            "published",
        )
        self.assertEqual(
            self.course_rows(blocked.course_id), unchanged[blocked.course_id]
        )

    def test_reenable_does_not_expose_a_snapshot_left_published_before_t03(self):
        published = self.publish(self.create_and_save())
        old_snapshot = self.course_rows(published.course_id)[1][1]
        with self.engine.begin() as connection:
            connection.execute(
                sa.update(Account)
                .where(Account.id == self.owner_a.account_id)
                .values(enabled=False)
            )
            access.set_organizer_enabled(
                connection,
                admin_token=self.admin_a,
                account_id=self.owner_a.account_id,
                enabled=True,
            )
            replacement = access.sign_in(connection, self.login_a, PASSWORD)
        self.assertEqual(
            self.call(
                courses.get_draft, replacement, course_id=published.course_id
            ).status.publication_state,
            "unpublished",
        )
        self.assertEqual(self.course_rows(published.course_id)[1][1], old_snapshot)
        for token in (self.a, self.a2):
            with self.assertRaises(access.AccessDenied):
                self.call(courses.list_courses, token)

    def test_field_validation_and_decimal_bounds(self):
        draft = self.call(courses.create_course, self.a)
        course_id = draft.status.course_id
        before = self.course_rows(course_id)
        invalid = (
            {"price_rub": Decimal("-0.01")},
            {"price_rub": Decimal("0.001")},
            {"price_rub": Decimal("10000000000")},
            {"price_rub": Decimal("NaN")},
            {"price_rub": Decimal("Infinity")},
            {"price_rub": 0.1},
            {"external_url": "javascript:alert(1)"},
            {"external_url": "//example.invalid/x"},
            {"external_url": "https:///path"},
            {"external_url": "https://example.invalid:port"},
            {"external_url": "https://user@example.invalid/"},
            {"external_url": "https://example.invalid/\n"},
            {"external_url": "https://example.invalid\\other"},
            {"external_url": "https://example.invalid/%xx"},
            {"external_url": "https://invalid..example/"},
            {"external_url": "https://-invalid.example/"},
            {"format": "hybrid"},
            {"city_id": -1, "format": "offline"},
            {"city_id": 999999, "format": "offline"},
            {"city_id": 1},
            {"direction_ids": (1, 1)},
            {"level_ids": (32767,)},
            {"direction_ids": (True,)},
            {"tzid": "Unknown/Zone"},
            {"tzid": "../Europe/Moscow"},
            {"starts_at": datetime(2030, 1, 16, 10)},
            {"title": "x" * 65537},
            {"title": "a\0b"},
        )
        for override in invalid:
            with (
                self.subTest(field=next(iter(override))),
                self.assertRaises(InvalidCourseInput),
            ):
                self.call(
                    courses.save_draft,
                    self.a,
                    **self.course_arg(draft),
                    data=replace(COMPLETE, **override),
                )
        self.assertEqual(self.course_rows(course_id), before)

        valid = replace(
            COMPLETE,
            title="'<script>тест</script>",
            price_rub=Decimal("9999999999.9900"),
            external_url="https://пример.invalid/path?a=1#part",
        )
        saved = self.call(
            courses.save_draft, self.a, **self.course_arg(draft), data=valid
        )
        self.assertEqual(saved.data.price_rub, Decimal("9999999999.99"))
        self.assertEqual(self.read_course(course_id).data.title, valid.title)
        self.assertEqual(
            self.read_course(course_id).data.external_url, valid.external_url
        )

    def test_browser_host_syntax_is_checked_on_save_and_publication(self):
        current = self.publish(self.create_and_save())
        course_id = current.course_id
        for url in (
            "https://xn--a.invalid/course",
            "https://a\u200db.invalid/course",
            "https://xn--.invalid/course",
            "https://xn--abc.invalid/course",
            "https://a\u200cb.invalid/course",
            "https://\u200d.invalid/course",
            "https://abcאב.invalid/course",
            "https://\u0301x.invalid/course",
            "https://x\ufdd0.invalid/course",
            "https://a\u1806b.invalid/course",
            "https://a\u180eb.invalid/course",
            "https://xn--ab-h0o.invalid/course",
            "https://999.999.999.999/course",
            "https://[fe80::1%25eth0]/course",
            "https://center.123/course",
            "https://center.0x23/course",
            "http://192.0.2.09/course",
            "http://4294967296/course",
            "http://1.2.3.4.5/course",
        ):
            with self.subTest(url=url):
                before = self.course_rows(course_id)
                with self.assertRaises(InvalidCourseInput):
                    self.call(
                        courses.save_draft,
                        self.a,
                        **self.course_arg(current),
                        data=replace(COMPLETE, external_url=url),
                    )
                self.assertEqual(self.course_rows(course_id), before)
                with self.engine.begin() as connection:
                    connection.execute(
                        sa.update(CourseVersion)
                        .where(
                            CourseVersion.course_id == course_id,
                            CourseVersion.kind == "draft",
                        )
                        .values(external_url=url)
                    )
                legacy = self.course_rows(course_id)
                with self.assertRaises(InvalidCourseInput):
                    self.publish(current)
                self.assertEqual(self.course_rows(course_id), legacy)
                self.assertEqual(legacy[0].revision, current.revision)
                self.assertEqual(legacy[1][1], before[1][1])

        for url in (
            "https://center.123.invalid:8443/course?id=1#part",
            "https://пример.invalid/курс?src=%D0%B0",
            "https://xn--e1afmkfd.invalid/курс?src=%D0%B0",
            "https://XN--E1AFMKFD.invalid/course",
            "https://пример\u3002invalid/course",
            "https://пример\uff0einvalid/course",
            "https://пример\uff61invalid/course",
            "https://www.例え\u3002テスト./course",
            "https://abc--def.invalid/course",
            "https://faß.invalid/course",
            "https://xn--fa-hia.invalid/course",
            "https://نامه\u200cای.invalid/course",
            "https://क्\u200dष.invalid/course",
            "https://क्\u200cष.invalid/course",
            "https://example%2einvalid/course",
            "http://１９２。０。２。１/course",
            "https://192.0.2.4:8443/course",
            "http://0xc0000204/course",
            "http://0300.0.2.4/course",
            "https://[2001:db8::1]:8443/course",
            "https://[::ffff:192.0.2.4]/course",
        ):
            with self.subTest(url=url):
                saved = self.call(
                    courses.save_draft,
                    self.a,
                    **self.course_arg(current),
                    data=replace(COMPLETE, external_url=url),
                )
                self.assertEqual(saved.data.external_url, url)
                current = self.publish(saved)
                self.assertEqual(self.course_rows(course_id)[1][1].external_url, url)

    def test_protected_operations_measure_session_limits_across_the_autumn_clock_change(
        self,
    ):
        cutoff = datetime(2030, 10, 27, 1, 15, tzinfo=timezone.utc)
        before_cutoff = cutoff - timedelta(microseconds=1)
        draft = self.call(courses.create_course, self.a)

        def set_times(connection, token, created, seen):
            digest = sha256(token.encode("ascii")).digest()
            return connection.scalar(
                sa.update(Session)
                .where(Session.token_digest == digest)
                .values(created_at=created, last_seen_at=seen)
                .returning(Session.last_seen_at)
            )

        with self.engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL TIME ZONE 'Europe/Paris'")
            exact = connection.scalar(
                sa.text("SELECT CAST(:instant AS timestamptz)"), {"instant": cutoff}
            )
            just_before = connection.scalar(
                sa.text("SELECT CAST(:instant AS timestamptz)"),
                {"instant": before_cutoff},
            )
            self.assertEqual((exact.hour, exact.minute, exact.fold), (2, 15, 1))

            for token, role, limit in (
                (self.admin_a, "admin", 30),
                (self.a, "organizer", 60),
            ):
                with self.subTest(role=role):
                    initial = cutoff - timedelta(minutes=limit)
                    seen = set_times(connection, token, initial, initial)
                    self.assertEqual(seen.fold, 0)
                    with patch("dentcourse.access._now", return_value=just_before):
                        self.assertEqual(
                            access.authenticate(connection, token).role, role
                        )
                    touched = connection.scalar(
                        sa.select(Session.last_seen_at).where(
                            Session.token_digest == sha256(token.encode()).digest()
                        )
                    )
                    set_times(connection, token, initial, initial)
                    with (
                        patch("dentcourse.access._now", return_value=exact),
                        self.assertRaises(access.AccessDenied),
                    ):
                        if role == "admin":
                            courses.block_course(
                                connection, token, **self.course_arg(draft)
                            )
                        else:
                            courses.get_draft(
                                connection, token, course_id=draft.status.course_id
                            )

                    self.assertEqual(touched.astimezone(timezone.utc), before_cutoff)

                    created = cutoff - timedelta(hours=8)
                    set_times(connection, token, created, cutoff - timedelta(minutes=2))
                    with patch("dentcourse.access._now", return_value=just_before):
                        self.assertEqual(
                            access.authenticate(connection, token).role, role
                        )
                    with (
                        patch("dentcourse.access._now", return_value=exact),
                        self.assertRaises(access.AccessDenied),
                    ):
                        access.authenticate(connection, token)

        row, _, _ = self.course_rows(draft.status.course_id)
        self.assertEqual(
            (row.publication_state, row.revision),
            ("unpublished", draft.status.revision),
        )

    def test_offline_city_zone_and_online_dst(self):
        with self.engine.begin() as connection:
            city = connection.scalar(
                sa.insert(City)
                .values(
                    name="Вымышленный город",
                    region="Вымышленная область",
                    tzid="Europe/Paris",
                )
                .returning(City.id)
            )
        offline = self.create_and_save(
            replace(COMPLETE, format="offline", city_id=city, tzid="Europe/Moscow")
        )
        self.assertEqual(offline.data.tzid, "Europe/Paris")
        self.assertEqual(
            offline.data.starts_at, datetime(2030, 1, 15, 9, tzinfo=timezone.utc)
        )
        self.publish(offline)
        naive = self.call(courses.create_course, self.a)
        for value, error in (
            (datetime(2030, 3, 31, 2, 30), "не существует"),
            (datetime(2030, 10, 27, 2, 30), "Уточните смещение"),
        ):
            with self.assertRaisesRegex(InvalidCourseInput, error):
                self.call(
                    courses.save_draft,
                    self.a,
                    **self.course_arg(naive),
                    data=replace(
                        COMPLETE,
                        tzid="Europe/Paris",
                        starts_at=value,
                        ends_at=None,
                    ),
                )
        first = datetime(2030, 10, 27, 2, 30, tzinfo=timezone(timedelta(hours=2)))
        second = datetime(2030, 10, 27, 2, 30, tzinfo=timezone(timedelta(hours=1)))
        explicit = self.call(
            courses.save_draft,
            self.a,
            **self.course_arg(naive),
            data=replace(
                COMPLETE,
                tzid="Europe/Paris",
                starts_at=first,
                ends_at=second,
            ),
        )
        self.assertEqual(
            explicit.data.ends_at - explicit.data.starts_at, timedelta(hours=1)
        )
        self.assertIsNone(explicit.data.city_id)
        self.assertEqual(self.read_course(explicit.status.course_id), explicit)
        self.publish(explicit)

    def race(self, holder_operation, waiter_operation, *, waiter_error=None):
        ready = Queue()

        def run_waiter():
            with self.engine.begin() as waiter:
                ready.put(waiter.scalar(sa.select(sa.func.pg_backend_pid())))
                return waiter_operation(waiter)

        with ThreadPoolExecutor(max_workers=1) as worker:
            with self.engine.begin() as holder:
                main = holder_operation(holder)
                blocker = holder.scalar(sa.select(sa.func.pg_backend_pid()))
                waiting = worker.submit(run_waiter)
                peer = ready.get(timeout=10)
                with self.engine.connect().execution_options(
                    isolation_level="AUTOCOMMIT"
                ) as observer:
                    deadline = monotonic() + 10
                    while not observer.scalar(
                        sa.text("SELECT :blocker = ANY(pg_blocking_pids(:peer))"),
                        {"blocker": blocker, "peer": peer},
                    ):
                        if waiting.done() or monotonic() > deadline:
                            self.fail(
                                "Second PostgreSQL connection did not wait on the expected lock."
                            )
                        sleep(0.01)
            if waiter_error is None:
                other = waiting.result(timeout=10)
            else:
                with self.assertRaises(waiter_error):
                    waiting.result(timeout=10)
                other = None
            return main, other

    def test_parallel_saves_serialize_and_stale_save_preserves_the_winner(self):
        draft = self.create_and_save()
        arguments = self.course_arg(draft)
        chosen = replace(
            COMPLETE, title="Первый сотрудник сохранил", direction_ids=(4,)
        )
        stale = replace(COMPLETE, title="Устаревший черновик", direction_ids=(5,))

        winner, _ = self.race(
            lambda conn: courses.save_draft(conn, self.a, **arguments, data=chosen),
            lambda conn: courses.save_draft(conn, self.a2, **arguments, data=stale),
            waiter_error=courses.RevisionConflict,
        )
        self.assertEqual(self.read_course(draft.status.course_id), winner)
        self.assertEqual(winner.status.revision, draft.status.revision + 1)
        self.assertEqual(winner.data.direction_ids, (4,))

    def test_publication_and_disabling_serialize_in_both_orders(self):
        pending = self.create_and_save()
        arguments = self.course_arg(pending)

        def disable(conn):
            return access.set_organizer_enabled(
                conn,
                admin_token=self.admin_a,
                account_id=self.owner_a.account_id,
                enabled=False,
            )

        self.race(
            disable,
            lambda conn: courses.publish_course(conn, self.a, **arguments),
            waiter_error=access.AccessDenied,
        )
        course, versions, _ = self.course_rows(pending.status.course_id)
        self.assertEqual(course.publication_state, "unpublished")
        self.assertEqual(len(versions), 1)
        with self.engine.begin() as connection:
            access.set_organizer_enabled(
                connection,
                admin_token=self.admin_b,
                account_id=self.owner_a.account_id,
                enabled=True,
            )
            token = access.sign_in(connection, self.login_a, PASSWORD)

        published, _ = self.race(
            lambda conn: courses.publish_course(conn, token, **arguments),
            disable,
        )
        course, versions, _ = self.course_rows(pending.status.course_id)
        self.assertEqual(course.publication_state, "unpublished")
        self.assertEqual(course.revision, published.revision + 1)
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[1].title, COMPLETE.title)
        with self.assertRaises(access.AccessDenied):
            self.call(courses.list_courses, token)

    def test_publication_and_moderation_serialize_in_both_orders(self):
        first = self.create_and_save()
        args = self.course_arg(first)
        block, _ = self.race(
            lambda conn: courses.block_course(conn, self.admin_a, **args),
            lambda conn: courses.publish_course(conn, self.a, **args),
            waiter_error=courses.RevisionConflict,
        )
        with self.assertRaises(courses.PublicationBlocked):
            self.publish(block)
        row, versions, _ = self.course_rows(block.course_id)
        self.assertEqual(row.publication_state, "blocked")
        self.assertEqual(len(versions), 1)

        allowed = self.call(
            courses.permit_publication, self.admin_b, **self.course_arg(block)
        )
        args = self.course_arg(allowed)
        published, _ = self.race(
            lambda conn: courses.publish_course(conn, self.a, **args),
            lambda conn: courses.block_course(conn, self.admin_a, **args),
            waiter_error=courses.RevisionConflict,
        )
        self.assertEqual(
            self.course_rows(published.course_id)[0].publication_state, "published"
        )
        blocked = self.call(
            courses.block_course, self.admin_a, **self.course_arg(published)
        )
        self.assertEqual(blocked.publication_state, "blocked")
        self.assertEqual(
            self.course_rows(blocked.course_id)[1][1].title, COMPLETE.title
        )

    def test_publication_racing_owner_unpublish_cannot_restore_the_old_snapshot(self):
        published = self.publish(self.create_and_save())
        changed = self.call(
            courses.save_draft,
            self.a,
            **self.course_arg(published),
            data=replace(COMPLETE, title="Поздняя правка"),
        )
        args = self.course_arg(changed)
        unpublished, _ = self.race(
            lambda conn: courses.unpublish_course(conn, self.a2, **args),
            lambda conn: courses.publish_course(conn, self.a, **args),
            waiter_error=courses.RevisionConflict,
        )
        row, versions, _ = self.course_rows(unpublished.course_id)
        self.assertEqual(row.publication_state, "unpublished")
        self.assertEqual(versions[1].title, COMPLETE.title)
        republished = self.publish(unpublished)
        self.assertEqual(republished.publication_state, "published")
        self.assertEqual(
            self.course_rows(republished.course_id)[1][1].title, "Поздняя правка"
        )
