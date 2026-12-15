"""增加渠道结算的业务批次与逐期来源。"""
import sqlalchemy as sa
from alembic import op

revision = "d47e2b3c4f01"
down_revision = "c36d1a2b3e03"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "channel_billing_batches",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("partner_id", sa.Integer(), sa.ForeignKey("partners.id"), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("settlement_id", sa.Integer(), sa.ForeignKey("channel_settlements.id"), nullable=False, unique=True),
        sa.Column("fee_settlement_id", sa.Integer(), sa.ForeignKey("channel_settlements.id"), unique=True),
        sa.Column("period_key", sa.String(100), unique=True),
        sa.Column("token", sa.String(64), nullable=False, unique=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    for column in ("partner_id", "period_start"):
        op.create_index(f"ix_channel_billing_batches_{column}", "channel_billing_batches", [column])
    op.create_table(
        "channel_billing_lines",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("channel_billing_batches.id"), nullable=False),
        sa.Column("issue_id", sa.Integer(), sa.ForeignKey("issues.id"), nullable=False),
        sa.Column("source_key", sa.String(64), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.UniqueConstraint("batch_id", "source_key", name="uq_channel_billing_source"),
    )
    for column in ("issue_id", "source_key"):
        op.create_index(f"ix_channel_billing_lines_{column}", "channel_billing_lines", [column])


def downgrade() -> None:
    op.drop_table("channel_billing_lines")
    op.drop_table("channel_billing_batches")
