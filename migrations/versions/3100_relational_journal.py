"""Create the relational journal and copy legacy runs."""
from alembic import op

from app.run_schema import upgrade as migrate

revision = "3100_relational_journal"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    migrate(op.get_bind())


def downgrade():
    raise RuntimeError("Restore the previous application and journal backup to roll back")
