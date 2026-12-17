"""Add EDINET disclosure storage."""
import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "edinet_documents",
        sa.Column("doc_id", sa.String(8), primary_key=True), sa.Column("file_date", sa.Date()),
        sa.Column("seq_number", sa.Integer()), sa.Column("edinet_code", sa.String(6)),
        sa.Column("sec_code", sa.String(5)), sa.Column("filer_name", sa.Text()),
        sa.Column("doc_type_code", sa.String(3)), sa.Column("doc_description", sa.Text()),
        sa.Column("submitted_at", sa.DateTime()), sa.Column("issuer_edinet_code", sa.String(6)),
        sa.Column("subject_edinet_code", sa.String(6)), sa.Column("parent_doc_id", sa.String(8)),
        sa.Column("pdf_flag", sa.Boolean(), nullable=False), sa.Column("legal_status", sa.String(1)),
        sa.Column("fetched_at", sa.DateTime()),
        sa.Column("content_rev_at", sa.DateTime()), sa.Column("hidden", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("disclosure_rev_at", sa.DateTime()), sa.Column("withdrawn", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    for column in ("edinet_code", "issuer_edinet_code", "subject_edinet_code", "submitted_at"):
        op.create_index(f"ix_edinet_documents_{column}", "edinet_documents", [column])
    op.create_table("edinet_filers", sa.Column("edinet_code", sa.String(6), primary_key=True),
                    sa.Column("sec_code", sa.String(5), nullable=False), sa.Column("filer_name", sa.Text()),
                    sa.Column("last_seen", sa.Date(), nullable=False))
    op.create_index("ix_edinet_filers_sec_code", "edinet_filers", ["sec_code"])
    op.create_table("edinet_sync_state", sa.Column("key", sa.String(64), primary_key=True),
                    sa.Column("value", sa.Text(), nullable=False))


def downgrade():
    op.drop_table("edinet_sync_state")
    op.drop_index("ix_edinet_filers_sec_code", table_name="edinet_filers")
    op.drop_table("edinet_filers")
    for column in ("edinet_code", "issuer_edinet_code", "subject_edinet_code", "submitted_at"):
        op.drop_index(f"ix_edinet_documents_{column}", table_name="edinet_documents")
    op.drop_table("edinet_documents")
