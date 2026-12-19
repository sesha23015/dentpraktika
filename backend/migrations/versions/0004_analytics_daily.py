"""Add aggregate catalog counters."""

from alembic import op
import sqlalchemy as sa


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "analytics_daily",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("event", sa.Text(), primary_key=True),
        sa.Column("total", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("event IN ('search', 'course_open', 'organizer_click')", name="event"),
        sa.CheckConstraint("total > 0", name="positive_total"),
    )


def downgrade() -> None:
    op.drop_table("analytics_daily")
