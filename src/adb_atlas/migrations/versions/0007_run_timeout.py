"""per-run timeout (caller-resolvable inputs may wait for an email, task 17)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-21 23:59:30
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # nullable: existing runs keep the config default (plain ADD COLUMN on SQLite)
    op.add_column("runs", sa.Column("timeout_s", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "timeout_s")
