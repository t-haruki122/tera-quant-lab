"""Add persistent provider response cache."""
import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "provider_cache",
        sa.Column("kind", sa.String(32), primary_key=True),
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("cached_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_provider_cache_cached_at", "provider_cache", ["cached_at"])


def downgrade():
    op.drop_index("ix_provider_cache_cached_at", table_name="provider_cache")
    op.drop_table("provider_cache")
