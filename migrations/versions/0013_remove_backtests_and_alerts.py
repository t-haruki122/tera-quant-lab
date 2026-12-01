"""Remove retired backtest and price alert data."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_table("backtest_runs")
    op.drop_table("price_alerts")
    op.execute(sa.text("""
        DELETE FROM api_stats_daily
        WHERE endpoint LIKE '/backtest/%'
           OR endpoint IN ('/user/{user_id}/alerts', '/user/{user_id}/alerts/{alert_id}', '/user/{user_id}/alerts/check')
    """))


def downgrade():
    op.create_table(
        "price_alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("symbol", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("note", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_triggered_at", sa.DateTime()),
        sa.Column("last_triggered_market_date", sa.Date()),
        sa.Column("trigger_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("armed", sa.Boolean(), nullable=False, server_default="1"),
        sa.CheckConstraint("kind IN ('above', 'below', 'change_pct')", name="ck_price_alert_kind"),
        sa.CheckConstraint("threshold > 0", name="ck_price_alert_threshold"),
        sa.CheckConstraint("trigger_count >= 0", name="ck_price_alert_trigger_count"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_price_alerts_user_id", "price_alerts", ["user_id"])
    op.create_table(
        "backtest_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("request", sa.JSON(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("note", sa.Text()),
        sa.CheckConstraint("kind IN ('single', 'grid', 'portfolio', 'walkforward')", name="ck_backtest_run_kind"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_backtest_runs_user_id", "backtest_runs", ["user_id"])
