"""Public course catalog and Russian full-text search.

Revision ID: 0002
Revises: 0001
"""

from alembic import op
import sqlalchemy as sa


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TEXT SEARCH DICTIONARY catalog_russian_stem (
            TEMPLATE = pg_catalog.snowball, Language = russian
        )
    """)
    op.execute("""
        CREATE TEXT SEARCH CONFIGURATION catalog_russian (COPY = pg_catalog.russian)
    """)
    op.execute("""
        ALTER TEXT SEARCH CONFIGURATION catalog_russian
        ALTER MAPPING REPLACE pg_catalog.russian_stem WITH catalog_russian_stem
    """)
    op.execute("""
        ALTER TEXT SEARCH CONFIGURATION catalog_russian
        ALTER MAPPING REPLACE pg_catalog.english_stem WITH pg_catalog.simple
    """)
    op.execute("""
        CREATE FUNCTION catalog_document(title text, theory text, practice text)
        RETURNS tsvector LANGUAGE sql IMMUTABLE PARALLEL SAFE
        RETURN pg_catalog.to_tsvector(
            'catalog_russian'::regconfig,
            coalesce(title, '') || ' ' || coalesce(theory, '') || ' ' || coalesce(practice, '')
        )
    """)
    op.execute("""
        CREATE FUNCTION catalog_statement_time()
        RETURNS timestamptz LANGUAGE sql STABLE PARALLEL SAFE
        RETURN pg_catalog.statement_timestamp()
    """)
    op.execute("""
        CREATE FUNCTION catalog_before_local_day(
            local_midnight timestamp, zone_name text, instant timestamptz
        )
        RETURNS boolean LANGUAGE plpgsql STABLE STRICT PARALLEL SAFE AS $$
        DECLARE
            -- A leading colon makes PostgreSQL load the named zone, even
            -- when the name is also an abbreviation (for example, CET).
            named_zone constant text := ':' || zone_name;
            default_boundary timestamptz := local_midnight AT TIME ZONE named_zone;
            -- This window spans even IANA date-line changes of 24 hours.
            probe_window constant interval := interval '26 hours';
            prior_instant timestamptz := default_boundary - probe_window;
            prior_offset_boundary timestamptz;
        BEGIN
            IF instant >= default_boundary THEN
                RETURN false;
            END IF;
            IF instant < prior_instant THEN
                RETURN true;
            END IF;

            -- PostgreSQL picks the later instant for a repeated local midnight.
            -- Reconstruct the candidate with the offset in effect before the shift.
            prior_offset_boundary := default_boundary + (
                local_midnight - probe_window - (prior_instant AT TIME ZONE named_zone)
            );
            IF (prior_offset_boundary AT TIME ZONE named_zone) = local_midnight THEN
                RETURN instant < prior_offset_boundary;
            END IF;
            IF (default_boundary AT TIME ZONE named_zone) = local_midnight THEN
                RETURN true;
            END IF;

            -- In a gap the default instant may overshoot the transition. On
            -- the bounded interval above, the wall clock first reaches the
            -- new date when it jumps over this missing midnight.
            RETURN (instant AT TIME ZONE named_zone) < local_midnight;
        END;
        $$
    """)
    op.create_index(
        "ix_course_versions_snapshot_search",
        "course_versions",
        [sa.text("catalog_document(title, theory_program, practice_program)")],
        postgresql_using="gin",
        postgresql_where=sa.text("kind = 'snapshot'"),
    )
    op.create_index(
        "ix_course_versions_snapshot_order",
        "course_versions",
        ["starts_at", "course_id"],
        postgresql_where=sa.text("kind = 'snapshot'"),
    )
    op.execute("""
        CREATE VIEW public_courses AS
        SELECT c.id AS course_id, v.id AS version_id,
               v.title, v.theory_program, v.practice_program, v.lecturer,
               v.requirements, v.external_url, v.format, v.city_id, city.name AS city_name,
               v.tzid AS source_tzid, v.starts_at, v.ends_at, v.price_rub,
               local_period.starts_on AS local_start_date,
               local_period.ends_on AS local_end_date,
               catalog_document(v.title, v.theory_program, v.practice_program) AS search_document
        FROM courses AS c
        JOIN course_versions AS v ON v.course_id = c.id AND v.kind = 'snapshot'
        JOIN accounts AS owner ON owner.organizer_id = c.organizer_id
                              AND owner.role = 'organizer' AND owner.enabled
        LEFT JOIN cities AS city ON city.id = v.city_id
        JOIN LATERAL (
            -- Resolve against one statement-wide set and pass only a known name
            -- into the conversions, regardless of predicate evaluation order.
            SELECT CASE WHEN v.tzid = ANY(ARRAY(
                SELECT tz.name FROM pg_catalog.pg_timezone_names AS tz
            )) THEN v.tzid END AS name
            LIMIT 1
        ) AS verified_zone ON verified_zone.name IS NOT NULL
        CROSS JOIN LATERAL (
            -- Guard local date projections as well as the cutoff, since a
            -- filter on one of these columns may be evaluated independently.
            SELECT
                CASE WHEN v.starts_at >= timestamptz '0001-01-01 00:00:00+00'
                      AND v.ends_at <= timestamptz '9999-12-31 23:59:59.999999+00'
                    THEN (v.starts_at AT TIME ZONE (':' || verified_zone.name))::date
                END AS starts_on,
                CASE WHEN v.starts_at >= timestamptz '0001-01-01 00:00:00+00'
                      AND v.ends_at <= timestamptz '9999-12-31 23:59:59.999999+00'
                    THEN (v.ends_at AT TIME ZONE (':' || verified_zone.name))::date
                END AS ends_on
        ) AS local_period
        WHERE c.publication_state = 'published'
          AND catalog_before_local_day(
              (local_period.ends_on + 1)::timestamp,
              verified_zone.name,
              catalog_statement_time()
          )
    """)


def downgrade() -> None:
    op.execute("DROP VIEW public_courses")
    op.drop_index("ix_course_versions_snapshot_order", table_name="course_versions")
    op.drop_index("ix_course_versions_snapshot_search", table_name="course_versions")
    op.execute("DROP FUNCTION catalog_before_local_day(timestamp, text, timestamptz)")
    op.execute("DROP FUNCTION catalog_statement_time()")
    op.execute("DROP FUNCTION catalog_document(text, text, text)")
    op.execute("DROP TEXT SEARCH CONFIGURATION catalog_russian")
    op.execute("DROP TEXT SEARCH DICTIONARY catalog_russian_stem")
