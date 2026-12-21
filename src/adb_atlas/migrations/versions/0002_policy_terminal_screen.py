"""policy terminal screen

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21 18:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _unique_active_index() -> None:
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_policies_active ON policies "
        "(scope, coalesce(goal, ''), screen_id) WHERE active"
    )


def upgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        # SQLite cannot add a constraint later: rebuild the table. The rebuild
        # cannot reflect the expression index, so it is created again.
        with op.batch_alter_table("policies", recreate="always") as batch:
            batch.add_column(
                sa.Column(
                    "terminal_screen_id",
                    _ID,
                    sa.ForeignKey(
                        "screens.id",
                        name="policies_terminal_screen_id_fkey",
                        ondelete="SET NULL",
                    ),
                    nullable=True,
                )
            )
        _unique_active_index()
        return
    op.add_column("policies", sa.Column("terminal_screen_id", _ID, nullable=True))
    op.create_foreign_key(
        "policies_terminal_screen_id_fkey",
        "policies",
        "screens",
        ["terminal_screen_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":  # column has a reference: rebuild
        with op.batch_alter_table("policies", recreate="always") as batch:
            batch.drop_column("terminal_screen_id")
        _unique_active_index()
        return
    op.drop_constraint(
        "policies_terminal_screen_id_fkey", "policies", type_="foreignkey"
    )
    op.drop_column("policies", "terminal_screen_id")
