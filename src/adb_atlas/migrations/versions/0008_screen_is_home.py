"""screen home flag (the app's main screen per the AI, task 18)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-22 00:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NOT NULL DEFAULT false: existing screens are not home (plain ADD COLUMN on SQLite)
    op.add_column(
        "screens",
        sa.Column("is_home", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("screens", "is_home")
