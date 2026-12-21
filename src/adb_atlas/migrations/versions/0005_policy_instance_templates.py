"""policy instance templates (instance-specific screens, task 15)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21 23:30:00
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _json() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    # plain ADD COLUMN on SQLite too: no table rebuild, so the expression index
    # uq_policies_active is kept; existing policies become generic ([])
    op.add_column(
        "policies",
        sa.Column(
            "instance_templates",
            _json(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )


def downgrade() -> None:
    # plain DROP COLUMN (SQLite >= 3.35): no rebuild, the expression index stays
    op.drop_column("policies", "instance_templates")
