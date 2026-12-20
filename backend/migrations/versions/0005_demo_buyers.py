"""Allow demo buyer accounts and record the accepted consent version."""

from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("accounts", sa.Column("consent_version", sa.Text(), nullable=True))
    op.drop_constraint(op.f("ck_accounts_role_organizer"), "accounts", type_="check")
    op.create_check_constraint(op.f("ck_accounts_role_organizer"), "accounts",
        "(role = 'organizer' AND organizer_id IS NOT NULL) OR "
        "(role IN ('admin', 'buyer') AND organizer_id IS NULL)")


def downgrade():
    op.drop_constraint(op.f("ck_accounts_role_organizer"), "accounts", type_="check")
    op.create_check_constraint(op.f("ck_accounts_role_organizer"), "accounts",
        "(role = 'organizer' AND organizer_id IS NOT NULL) OR (role = 'admin' AND organizer_id IS NULL)")
    op.drop_column("accounts", "consent_version")
