"""邮局坑位、库存补发责任与渠道退报款实收账。

Revision ID: e1f3a5b7c9d2
Revises: d0e2f4a6b8c1
"""

import sqlalchemy as sa
from alembic import op

revision = "e1f3a5b7c9d2"
down_revision = "d0e2f4a6b8c1"
branch_labels = None
depends_on = None


_REPLACED_FK = "fk_postal_delivery_replaced_from"
_REFUND_FK = "fk_makeup_task_refund"
_MAKEUP = "postal_complaint_makeup_tasks"


def upgrade() -> None:
    with op.batch_alter_table("postal_delivery") as batch:
        batch.add_column(sa.Column("slot_status", sa.String(32), nullable=False, server_default="normal"))
        batch.add_column(sa.Column("vacated_from_issue", sa.Integer()))
        batch.add_column(sa.Column("vacated_from_date", sa.Date()))
        batch.add_column(sa.Column("replaced_from_delivery_id", sa.Integer()))
        batch.add_column(sa.Column("segment_kind", sa.String(32), nullable=False, server_default="formal"))
        batch.create_index("ix_postal_delivery_slot_status", ["slot_status"])
        batch.create_index("ix_postal_delivery_replaced_from", ["replaced_from_delivery_id"])
        batch.create_foreign_key(_REPLACED_FK, "postal_delivery", ["replaced_from_delivery_id"], ["id"], ondelete="SET NULL")

    with op.batch_alter_table(_MAKEUP) as batch:
        batch.alter_column("complaint_id", existing_type=sa.Integer(), nullable=True)
        batch.add_column(sa.Column("refund_id", sa.Integer()))
        batch.create_foreign_key(_REFUND_FK, "refunds", ["refund_id"], ["id"], ondelete="SET NULL")
        batch.add_column(sa.Column("responsibility", sa.String(32), nullable=False, server_default="non_zto"))
        batch.add_column(sa.Column("freight_exempt", sa.Boolean(), nullable=False, server_default=sa.false()))

    op.add_column("shipping_details", sa.Column("makeup_responsibility", sa.String(32)))
    op.add_column("shipping_details", sa.Column("freight_exempt", sa.Boolean(), nullable=False, server_default=sa.false()))

    op.add_column("partners", sa.Column("has_return_business", sa.Boolean(), nullable=False, server_default=sa.false()))
    partners = sa.table("partners", sa.column("name", sa.String), sa.column("has_return_business", sa.Boolean))
    op.execute(partners.update().where(partners.c.name.in_((
        "成都邮征天下", "成都邮征天下（成都杂志铺）", "成都邮征天下信息技术有限公司", "成都杂志铺",
        "北京报刊零售局", "北京报零", "广州日报",
    ))).values(has_return_business=True))

    op.create_table(
        "channel_return_receipts",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("partner_id", sa.Integer(), sa.ForeignKey("partners.id"), nullable=False),
        sa.Column("settlement_id", sa.Integer(), sa.ForeignKey("channel_settlements.id", ondelete="SET NULL")),
        sa.Column("period", sa.String(32)),
        sa.Column("return_start_date", sa.Date()),
        sa.Column("return_end_date", sa.Date()),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("received_date", sa.Date(), nullable=False),
        sa.Column("reference_no", sa.String(64)),
        sa.Column("notes", sa.Text()),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_channel_return_receipts_partner_id", "channel_return_receipts", ["partner_id"])
    op.create_index("ix_channel_return_receipts_received_date", "channel_return_receipts", ["received_date"])


def downgrade() -> None:
    # The previous schema cannot represent refund-only tasks. Never discard such
    # tasks or their shipments as a side effect of a version rollback.
    if op.get_bind().execute(sa.text(
        "SELECT 1 FROM postal_complaint_makeup_tasks WHERE complaint_id IS NULL LIMIT 1"
    )).first():
        raise RuntimeError("退报款/补发迁移无法降级：存在无投诉关联的补发任务，请先备份并制定保留方案")

    op.drop_table("channel_return_receipts")
    op.drop_column("partners", "has_return_business")
    with op.batch_alter_table("shipping_details") as batch:
        batch.drop_column("freight_exempt")
        batch.drop_column("makeup_responsibility")
    with op.batch_alter_table(_MAKEUP) as batch:
        batch.drop_constraint(_REFUND_FK, type_="foreignkey")
        batch.drop_column("freight_exempt")
        batch.drop_column("responsibility")
        batch.drop_column("refund_id")
        batch.alter_column("complaint_id", existing_type=sa.Integer(), nullable=False)
    with op.batch_alter_table("postal_delivery") as batch:
        batch.drop_constraint(_REPLACED_FK, type_="foreignkey")
        batch.drop_index("ix_postal_delivery_replaced_from")
        batch.drop_index("ix_postal_delivery_slot_status")
        batch.drop_column("segment_kind")
        batch.drop_column("replaced_from_delivery_id")
        batch.drop_column("vacated_from_date")
        batch.drop_column("vacated_from_issue")
        batch.drop_column("slot_status")
