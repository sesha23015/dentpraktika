"""Store unsuccessful sign-ins for PostgreSQL-backed rate limits."""

from alembic import op
import sqlalchemy as sa


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "login_failures",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("login_key", sa.LargeBinary(), nullable=False),
        sa.Column("ip_key", sa.LargeBinary(), nullable=False),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_login_failures_login", "login_failures", ["login_key", "failed_at"]
    )
    op.create_index("ix_login_failures_ip", "login_failures", ["ip_key", "failed_at"])
    op.create_index("ix_login_failures_expiry", "login_failures", ["failed_at"])


def downgrade() -> None:
    op.drop_table("login_failures")
