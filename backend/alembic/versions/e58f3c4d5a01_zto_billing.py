"""中通双刊月结、逐行核实、原件版本与每期单份克重。"""
from alembic import op
import sqlalchemy as sa

revision = "e58f3c4d5a01"
down_revision = "d47e2b3c4f03"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "zto_issue_weights",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("publication", sa.String(8), nullable=False),
        sa.Column("issue_no", sa.String(32), nullable=False),
        sa.Column("unit_weight_g", sa.Numeric(12, 2), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("publication", "issue_no", name="uq_zto_weight_issue"),
    )
    op.create_table(
        "zto_bill_batches",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("month", sa.String(7), nullable=False, unique=True),
        sa.Column("partner_id", sa.Integer(), sa.ForeignKey("partners.id"), nullable=False),
        sa.Column("partner_name", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("file_version", sa.Integer(), nullable=False),
        sa.Column("issue_keys", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("cbj_settlement_id", sa.Integer(), sa.ForeignKey("channel_settlements.id"), unique=True),
        sa.Column("bs_settlement_id", sa.Integer(), sa.ForeignKey("channel_settlements.id"), unique=True),
        sa.Column("confirmed_at", sa.DateTime()),
        sa.Column("confirmed_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("confirm_request", sa.JSON()),
    )
    op.create_table(
        "zto_bill_documents",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("zto_bill_batches.id"), nullable=False),
        sa.Column("file_version", sa.Integer(), nullable=False),
        sa.Column("file_index", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("path", sa.String(512), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("confirmed_digest", sa.String(64), unique=True),
        sa.UniqueConstraint("batch_id", "file_version", "file_index", name="uq_zto_file_version"),
    )
    op.create_table(
        "zto_bill_lines",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("zto_bill_batches.id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("file_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("tracking_no", sa.String(100)),
        sa.Column("charged_tracking", sa.String(100), unique=True),
        sa.Column("publication", sa.String(8)),
        sa.Column("cost_publication", sa.String(8)),
        sa.Column("original_amount", sa.Numeric(12, 2)),
        sa.Column("calculated_amount", sa.Numeric(16, 2)),
        sa.Column("expected_amount", sa.Numeric(16, 2)),
        sa.Column("exempt_amount", sa.Numeric(16, 2)),
        sa.Column("final_amount", sa.Numeric(12, 2)),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("review", sa.JSON()),
    )
    op.create_index("ix_zto_bill_documents_digest", "zto_bill_documents", ["digest"])
    op.create_index("ix_zto_lines_batch_revision_status", "zto_bill_lines", ["batch_id", "revision", "status"])
    for table in ("shipping_packages", "shipping_details"):
        for column in ("shipped_at", "tracking_no"):
            op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    for table in ("shipping_packages", "shipping_details"):
        for column in ("shipped_at", "tracking_no"):
            op.drop_index(f"ix_{table}_{column}", table_name=table)
    op.drop_table("zto_bill_lines")
    op.drop_table("zto_bill_documents")
    op.drop_table("zto_bill_batches")
    op.drop_table("zto_issue_weights")
