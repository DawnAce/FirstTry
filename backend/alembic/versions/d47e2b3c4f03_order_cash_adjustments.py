"""订单收退款单笔更正、收款请求去重及退款前状态快照。"""
from alembic import op
import sqlalchemy as sa

revision = "d47e2b3c4f03"
down_revision = "d47e2b3c4f02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("refunds", sa.Column("commercial_status_before", sa.String(32)))
    op.add_column("payment_collections", sa.Column("request_id", sa.String(64)))
    op.create_index("uq_payment_request", "payment_collections", ["order_id", "request_id"], unique=True)
    op.create_table(
        "order_cash_adjustments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payment_collections.id")),
        sa.Column("refund_id", sa.Integer(), sa.ForeignKey("refunds.id")),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("amount_before", sa.Numeric(10, 2), nullable=False),
        sa.Column("amount_after", sa.Numeric(10, 2), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("operator_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("(payment_id IS NULL) <> (refund_id IS NULL)", name="ck_cash_adjustment_source"),
        sa.UniqueConstraint("payment_id", "version", name="uq_payment_adjustment_version"),
        sa.UniqueConstraint("refund_id", "version", name="uq_refund_adjustment_version"),
    )


def downgrade() -> None:
    op.drop_table("order_cash_adjustments")
    op.drop_index("uq_payment_request", table_name="payment_collections")
    op.drop_column("payment_collections", "request_id")
    op.drop_column("refunds", "commercial_status_before")
