"""Store daily JST portfolio valuations."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "portfolio_snapshots",
        sa.Column("list_id", sa.Integer(), sa.ForeignKey("user_lists.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("date", sa.Date(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("total_value_jpy", sa.Float(), nullable=False),
        sa.Column("cash_jpy", sa.BigInteger(), nullable=False),
        sa.Column("holdings", sa.JSON(), nullable=False),
        sa.Column("usd_jpy", sa.Float()),
        sa.Column("provisional", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_portfolio_snapshots_user_id", "portfolio_snapshots", ["user_id"])
    # The application also supports SQLite connections with foreign_keys=OFF.
    for parent, key in (("user_lists", "list_id"), ("users", "user_id")):
        op.execute(f"""
            CREATE TRIGGER portfolio_snapshots_delete_{parent} AFTER DELETE ON {parent}
            BEGIN
                DELETE FROM portfolio_snapshots WHERE {key} = OLD.id;
            END
        """)


def downgrade():
    for parent in ("user_lists", "users"):
        op.execute(f"DROP TRIGGER portfolio_snapshots_delete_{parent}")
    op.drop_table("portfolio_snapshots")
