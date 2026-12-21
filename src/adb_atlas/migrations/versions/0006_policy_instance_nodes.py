"""policy instance nodes (instance node per template, task 16)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-21 23:59:00
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def _json() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    # [{"template": "{contact}", "selector": {...} | null}]; instance_templates is
    # kept in sync by the store (a template without node keeps its protection).
    # Plain ADD COLUMN on SQLite: no rebuild, uq_policies_active is kept.
    op.add_column(
        "policies",
        sa.Column(
            "instance_nodes",
            _json(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("policies", "instance_nodes")
