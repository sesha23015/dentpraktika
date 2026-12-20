"""SQLAlchemy mappings for the PostgreSQL schema managed by Alembic."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    LargeBinary,
    MetaData,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
        }
    )
    type_annotation_map = {datetime: DateTime(timezone=True), str: Text()}


class Organizer(Base):
    __tablename__ = "organizers"
    __table_args__ = (
        CheckConstraint("name ~ '[^[:space:]]'", name="name"),
        CheckConstraint("kind IN ('lecturer', 'training_center')", name="kind"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str]
    kind: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("login ~ '[^[:space:]]'", name="login"),
        CheckConstraint(
            "(role = 'organizer' AND organizer_id IS NOT NULL) OR "
            "(role IN ('admin', 'buyer') AND organizer_id IS NULL)",
            name="role_organizer",
        ),
        Index("ux_accounts_normalized_login", text("lower(btrim(login))"), unique=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    organizer_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("organizers.id"), unique=True
    )
    login: Mapped[str]
    password_hash: Mapped[str]
    role: Mapped[str]
    consent_version: Mapped[str | None]
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("octet_length(token_digest) = 32", name="token_digest_size"),
        Index(
            "ix_sessions_active_account",
            "account_id",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    token_digest: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    account_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("accounts.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    revoked_at: Mapped[datetime | None]


class Course(Base):
    __tablename__ = "courses"
    __table_args__ = (
        CheckConstraint(
            "publication_state IN ('unpublished', 'published', 'blocked')",
            name="publication_state",
        ),
        CheckConstraint("revision >= 1", name="revision"),
        Index("ix_courses_organizer_id_id", "organizer_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    organizer_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("organizers.id"))
    publication_state: Mapped[str] = mapped_column(server_default="unpublished")
    published_at: Mapped[datetime | None]
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class City(Base):
    __tablename__ = "cities"
    __table_args__ = (UniqueConstraint("id", "tzid", name="uq_cities_id_tzid"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str]
    region: Mapped[str]
    tzid: Mapped[str]


class CourseVersion(Base):
    __tablename__ = "course_versions"
    __table_args__ = (
        UniqueConstraint("course_id", "kind", name="uq_course_versions_course_id_kind"),
        Index(
            "ix_course_versions_snapshot_search",
            text("catalog_document(title, theory_program, practice_program)"),
            postgresql_using="gin",
            postgresql_where=text("kind = 'snapshot'"),
        ),
        Index(
            "ix_course_versions_snapshot_order",
            "starts_at",
            "course_id",
            postgresql_where=text("kind = 'snapshot'"),
        ),
        ForeignKeyConstraint(["city_id", "tzid"], ["cities.id", "cities.tzid"]),
        CheckConstraint("kind IN ('draft', 'snapshot')", name="kind"),
        CheckConstraint("format IN ('offline', 'online')", name="format"),
        CheckConstraint(
            "city_id IS NULL OR (tzid IS NOT NULL AND format IS DISTINCT FROM 'online')",
            name="city_format",
        ),
        CheckConstraint("ends_at >= starts_at", name="time_order"),
        CheckConstraint("price_rub >= 0 AND price_rub < 'NaN'::numeric", name="price"),
        CheckConstraint(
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
            name="snapshot_fields",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    course_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("courses.id"))
    kind: Mapped[str]
    title: Mapped[str | None]
    theory_program: Mapped[str | None]
    practice_program: Mapped[str | None]
    lecturer: Mapped[str | None]
    requirements: Mapped[str | None]
    format: Mapped[str | None]
    city_id: Mapped[int | None] = mapped_column(BigInteger)
    tzid: Mapped[str | None]
    starts_at: Mapped[datetime | None]
    ends_at: Mapped[datetime | None]
    price_rub: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    external_url: Mapped[str | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Direction(Base):
    __tablename__ = "directions"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(unique=True)


class Level(Base):
    __tablename__ = "levels"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(unique=True)


class VersionDirection(Base):
    __tablename__ = "version_directions"
    __table_args__ = (Index("ix_version_directions_direction_id", "direction_id"),)

    version_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("course_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    direction_id: Mapped[int] = mapped_column(
        SmallInteger, ForeignKey("directions.id"), primary_key=True
    )


class VersionLevel(Base):
    __tablename__ = "version_levels"
    __table_args__ = (Index("ix_version_levels_level_id", "level_id"),)

    version_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("course_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    level_id: Mapped[int] = mapped_column(
        SmallInteger, ForeignKey("levels.id"), primary_key=True
    )
