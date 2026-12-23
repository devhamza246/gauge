"""Where a run happened, and whether it passed the gate."""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.add_column("runs", sa.Column("environment", sa.String(40), nullable=True))
    op.add_column("runs", sa.Column("gate", sa.String(10), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "gate")
    op.drop_column("runs", "environment")
