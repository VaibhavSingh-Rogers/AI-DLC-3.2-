"""Add the local workspace profile without rewriting workflow history."""
from alembic import op

from app.run_schema import engineer_profile

revision = "3200_engineer_profile"
down_revision = "3100_relational_journal"
branch_labels = None
depends_on = None


def upgrade():
    engineer_profile.create(op.get_bind(), checkfirst=True)


def downgrade():
    # Keep the profile table so a rollback does not discard the user's display identity.
    pass
