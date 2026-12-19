"""Initial PostgreSQL schema

Revision ID: 0001
Revises: none
"""

from alembic import op
import sqlalchemy as sa


revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cities",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("region", sa.Text(), nullable=False),
        sa.Column("tzid", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cities")),
        sa.UniqueConstraint("id", "tzid", name="uq_cities_id_tzid"),
    )
    op.create_table(
        "directions",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_directions")),
        sa.UniqueConstraint("name", name=op.f("uq_directions_name")),
    )
    op.create_table(
        "levels",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_levels")),
        sa.UniqueConstraint("name", name=op.f("uq_levels_name")),
    )
    op.create_table(
        "organizers",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('lecturer', 'training_center')", name=op.f("ck_organizers_kind")
        ),
        sa.CheckConstraint("name ~ '[^[:space:]]'", name=op.f("ck_organizers_name")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizers")),
    )
    op.create_table(
        "accounts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("organizer_id", sa.BigInteger(), nullable=True),
        sa.Column("login", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column(
            "enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(role = 'organizer' AND organizer_id IS NOT NULL) OR (role = 'admin' AND organizer_id IS NULL)",
            name=op.f("ck_accounts_role_organizer"),
        ),
        sa.CheckConstraint("login ~ '[^[:space:]]'", name=op.f("ck_accounts_login")),
        sa.ForeignKeyConstraint(
            ["organizer_id"],
            ["organizers.id"],
            name=op.f("fk_accounts_organizer_id_organizers"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounts")),
        sa.UniqueConstraint("organizer_id", name=op.f("uq_accounts_organizer_id")),
    )
    op.create_index(
        "ux_accounts_normalized_login",
        "accounts",
        [sa.literal_column("lower(btrim(login))")],
        unique=True,
    )
    op.create_table(
        "courses",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("organizer_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "publication_state", sa.Text(), server_default="unpublished", nullable=False
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "revision", sa.BigInteger(), server_default=sa.text("1"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "publication_state IN ('unpublished', 'published', 'blocked')",
            name=op.f("ck_courses_publication_state"),
        ),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_courses_revision")),
        sa.ForeignKeyConstraint(
            ["organizer_id"],
            ["organizers.id"],
            name=op.f("fk_courses_organizer_id_organizers"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_courses")),
    )
    op.create_index(
        "ix_courses_organizer_id_id", "courses", ["organizer_id", "id"], unique=False
    )
    op.create_table(
        "course_versions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("course_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("theory_program", sa.Text(), nullable=True),
        sa.Column("practice_program", sa.Text(), nullable=True),
        sa.Column("lecturer", sa.Text(), nullable=True),
        sa.Column("requirements", sa.Text(), nullable=True),
        sa.Column("format", sa.Text(), nullable=True),
        sa.Column("city_id", sa.BigInteger(), nullable=True),
        sa.Column("tzid", sa.Text(), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("price_rub", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("external_url", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            """
        kind = 'draft' OR (
            title IS NOT NULL AND title ~ '[^[:space:]]'
            AND theory_program IS NOT NULL AND theory_program ~ '[^[:space:]]'
            AND lecturer IS NOT NULL AND lecturer ~ '[^[:space:]]'
            AND requirements IS NOT NULL AND requirements ~ '[^[:space:]]'
            AND format IS NOT NULL
            AND (format <> 'offline' OR city_id IS NOT NULL)
            AND tzid IS NOT NULL AND tzid ~ '[^[:space:]]'
            AND starts_at IS NOT NULL AND ends_at IS NOT NULL
            AND price_rub IS NOT NULL
            AND external_url IS NOT NULL AND external_url ~* '^https?://[^[:space:]]+$'
        )
        """,
            name=op.f("ck_course_versions_snapshot_fields"),
        ),
        sa.CheckConstraint(
            "city_id IS NULL OR (tzid IS NOT NULL AND format IS DISTINCT FROM 'online')",
            name=op.f("ck_course_versions_city_format"),
        ),
        sa.CheckConstraint(
            "format IN ('offline', 'online')", name=op.f("ck_course_versions_format")
        ),
        sa.CheckConstraint(
            "kind IN ('draft', 'snapshot')", name=op.f("ck_course_versions_kind")
        ),
        sa.CheckConstraint(
            "price_rub >= 0 AND price_rub < 'NaN'::numeric",
            name=op.f("ck_course_versions_price"),
        ),
        sa.CheckConstraint(
            "ends_at >= starts_at", name=op.f("ck_course_versions_time_order")
        ),
        sa.ForeignKeyConstraint(
            ["city_id", "tzid"],
            ["cities.id", "cities.tzid"],
            name=op.f("fk_course_versions_city_id_cities"),
        ),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["courses.id"],
            name=op.f("fk_course_versions_course_id_courses"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_course_versions")),
        sa.UniqueConstraint(
            "course_id", "kind", name="uq_course_versions_course_id_kind"
        ),
    )
    op.create_table(
        "sessions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("token_digest", sa.LargeBinary(), nullable=False),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "octet_length(token_digest) = 32",
            name=op.f("ck_sessions_token_digest_size"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_sessions_account_id_accounts"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sessions")),
        sa.UniqueConstraint("token_digest", name=op.f("uq_sessions_token_digest")),
    )
    op.create_index(
        "ix_sessions_active_account",
        "sessions",
        ["account_id"],
        unique=False,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "version_directions",
        sa.Column("version_id", sa.BigInteger(), nullable=False),
        sa.Column("direction_id", sa.SmallInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["direction_id"],
            ["directions.id"],
            name=op.f("fk_version_directions_direction_id_directions"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["course_versions.id"],
            name=op.f("fk_version_directions_version_id_course_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "version_id", "direction_id", name=op.f("pk_version_directions")
        ),
    )
    op.create_index(
        "ix_version_directions_direction_id",
        "version_directions",
        ["direction_id"],
        unique=False,
    )
    op.create_table(
        "version_levels",
        sa.Column("version_id", sa.BigInteger(), nullable=False),
        sa.Column("level_id", sa.SmallInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["level_id"], ["levels.id"], name=op.f("fk_version_levels_level_id_levels")
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["course_versions.id"],
            name=op.f("fk_version_levels_version_id_course_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "version_id", "level_id", name=op.f("pk_version_levels")
        ),
    )
    op.create_index(
        "ix_version_levels_level_id", "version_levels", ["level_id"], unique=False
    )
    _seed_taxonomy()
    _create_integrity_triggers()


def downgrade() -> None:
    op.drop_table("version_levels")
    op.drop_table("version_directions")
    op.drop_table("sessions")
    op.drop_table("course_versions")
    op.drop_table("courses")
    op.drop_table("accounts")
    op.drop_table("organizers")
    op.drop_table("levels")
    op.drop_table("directions")
    op.drop_table("cities")
    for function_name in (
        "enforce_organizer_account",
        "enforce_course_versions",
        "enforce_snapshot_taxonomy",
        "protect_course_identity",
    ):
        op.execute(f"DROP FUNCTION {function_name}()")


def _seed_taxonomy() -> None:
    directions = (
        "Терапевтическая и реставрационная стоматология",
        "Эндодонтия",
        "Пародонтология",
        "Гигиена и профилактика",
        "Хирургическая стоматология",
        "Имплантология",
        "Ортопедическая стоматология",
        "Ортодонтия",
        "Гнатология и окклюзия",
        "Детская стоматология",
        "Лучевая диагностика",
        "Анатомия и физиология",
        "Анестезиология и фармакология",
        "Цифровая стоматология",
        "Зуботехника и CAD/CAM",
        "Стоматологическое материаловедение",
        "Работа с микроскопом",
        "Лазерные технологии",
        "Дентальная фотография",
        "Общая стоматология и междисциплинарные темы",
        "Сестринское дело и работа ассистента",
        "Менеджмент",
        "Маркетинг",
        "Право в стоматологии",
    )
    for table_name, names in (
        ("directions", directions),
        ("levels", ("Базовый", "Продвинутый")),
    ):
        table = sa.table(
            table_name, sa.column("id", sa.SmallInteger), sa.column("name", sa.Text)
        )
        op.bulk_insert(
            table, [{"id": id_, "name": name} for id_, name in enumerate(names, 1)]
        )


def _create_integrity_triggers() -> None:
    # The unchanged UPDATE serializes checks for the same parent. At READ
    # COMMITTED the subsequent query sees the prior writer's committed changes.
    # At REPEATABLE READ a concurrent parent update forces serialization failure.
    op.execute("""
        CREATE FUNCTION enforce_organizer_account() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            old_id bigint;
            new_id bigint;
            affected_id bigint;
        BEGIN
            IF TG_TABLE_NAME = 'organizers' THEN
                old_id := OLD.id;
                new_id := NEW.id;
            ELSE
                old_id := OLD.organizer_id;
                new_id := NEW.organizer_id;
            END IF;

            FOR affected_id IN
                SELECT DISTINCT id FROM unnest(ARRAY[old_id, new_id]) AS affected(id)
                WHERE id IS NOT NULL ORDER BY id
            LOOP
                UPDATE organizers SET created_at = created_at WHERE id = affected_id;
                IF FOUND AND NOT EXISTS (
                    SELECT 1 FROM accounts WHERE organizer_id = affected_id
                ) THEN
                    RAISE EXCEPTION USING ERRCODE = 'check_violation',
                        CONSTRAINT = 'ck_organizers_required_account',
                        MESSAGE = 'Organizer requires one linked account';
                END IF;
            END LOOP;
            RETURN NULL;
        END;
        $$
        """)
    op.execute("""
        CREATE FUNCTION enforce_course_versions() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            old_id bigint;
            new_id bigint;
            affected_id bigint;
            state text;
        BEGIN
            IF TG_TABLE_NAME = 'courses' THEN
                old_id := OLD.id;
                new_id := NEW.id;
            ELSE
                old_id := OLD.course_id;
                new_id := NEW.course_id;
            END IF;

            FOR affected_id IN
                SELECT DISTINCT id FROM unnest(ARRAY[old_id, new_id]) AS affected(id)
                WHERE id IS NOT NULL ORDER BY id
            LOOP
                UPDATE courses SET updated_at = updated_at WHERE id = affected_id
                RETURNING publication_state INTO state;
                IF NOT FOUND THEN
                    CONTINUE;
                END IF;
                IF NOT EXISTS (
                    SELECT 1 FROM course_versions WHERE course_id = affected_id AND kind = 'draft'
                ) THEN
                    RAISE EXCEPTION USING ERRCODE = 'check_violation',
                        CONSTRAINT = 'ck_courses_required_draft',
                        MESSAGE = 'Course requires one draft';
                END IF;
                IF state = 'published' AND NOT EXISTS (
                    SELECT 1 FROM course_versions
                    WHERE course_id = affected_id AND kind = 'snapshot'
                ) THEN
                    RAISE EXCEPTION USING ERRCODE = 'check_violation',
                        CONSTRAINT = 'ck_courses_required_snapshot',
                        MESSAGE = 'Published course requires a snapshot';
                END IF;
            END LOOP;
            RETURN NULL;
        END;
        $$
        """)
    op.execute("""
        CREATE FUNCTION enforce_snapshot_taxonomy() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            old_id bigint;
            new_id bigint;
            affected_id bigint;
            version_kind text;
        BEGIN
            IF TG_TABLE_NAME = 'course_versions' THEN
                old_id := OLD.id;
                new_id := NEW.id;
            ELSE
                old_id := OLD.version_id;
                new_id := NEW.version_id;
            END IF;

            FOR affected_id IN
                SELECT DISTINCT id FROM unnest(ARRAY[old_id, new_id]) AS affected(id)
                WHERE id IS NOT NULL ORDER BY id
            LOOP
                UPDATE course_versions SET updated_at = updated_at WHERE id = affected_id
                RETURNING kind INTO version_kind;
                IF version_kind = 'snapshot' THEN
                    IF NOT EXISTS (
                        SELECT 1 FROM version_directions WHERE version_id = affected_id
                    ) THEN
                        RAISE EXCEPTION USING ERRCODE = 'check_violation',
                            CONSTRAINT = 'ck_course_versions_required_direction',
                            MESSAGE = 'Snapshot requires one or more directions';
                    END IF;
                    IF NOT EXISTS (
                        SELECT 1 FROM version_levels WHERE version_id = affected_id
                    ) THEN
                        RAISE EXCEPTION USING ERRCODE = 'check_violation',
                            CONSTRAINT = 'ck_course_versions_required_level',
                            MESSAGE = 'Snapshot requires one or more levels';
                    END IF;
                END IF;
            END LOOP;
            RETURN NULL;
        END;
        $$
        """)
    op.execute("""
        CREATE FUNCTION protect_course_identity() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id <> OLD.id OR NEW.organizer_id <> OLD.organizer_id THEN
                RAISE EXCEPTION USING ERRCODE = 'check_violation',
                    CONSTRAINT = 'ck_courses_identity',
                    MESSAGE = 'Course id and organizer are fixed at creation';
            END IF;
            RETURN NEW;
        END;
        $$
        """)
    op.execute("""
        CREATE TRIGGER protect_course_identity
        BEFORE UPDATE OF id, organizer_id ON courses
        FOR EACH ROW EXECUTE FUNCTION protect_course_identity()
        """)

    for table_name, events, function_name in (
        ("organizers", "INSERT OR UPDATE OF id", "enforce_organizer_account"),
        (
            "accounts",
            "INSERT OR DELETE OR UPDATE OF organizer_id",
            "enforce_organizer_account",
        ),
        ("courses", "INSERT OR UPDATE OF publication_state", "enforce_course_versions"),
        (
            "course_versions",
            "INSERT OR DELETE OR UPDATE OF course_id, kind",
            "enforce_course_versions",
        ),
        (
            "course_versions",
            "INSERT OR UPDATE OF id, kind",
            "enforce_snapshot_taxonomy",
        ),
        (
            "version_directions",
            "INSERT OR DELETE OR UPDATE OF version_id",
            "enforce_snapshot_taxonomy",
        ),
        (
            "version_levels",
            "INSERT OR DELETE OR UPDATE OF version_id",
            "enforce_snapshot_taxonomy",
        ),
    ):
        op.execute(f"""
            CREATE CONSTRAINT TRIGGER {function_name}
            AFTER {events} ON {table_name}
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION {function_name}()
            """)
