"""按单迁移既有结算金额与已登记发票，后续逐笔记账。"""

from alembic import op
import sqlalchemy as sa

revision = "d47e2b3c4f02"
down_revision = "d47e2b3c4f01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "settlement_ledger_entries",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("settlement_id", sa.Integer(), sa.ForeignKey("channel_settlements.id")),
        sa.Column("system_no", sa.String(64), nullable=False),
        sa.Column("entity_code", sa.String(16), sa.ForeignKey("financial_entities.code")),
        sa.Column("direction", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("legacy", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("request_id", sa.String(64)),
        sa.Column("request_hash", sa.String(64)),
        sa.Column("active_reference", sa.String(64)),
        sa.Column("invoice_for", sa.Integer()),
        sa.Column("amount", sa.Numeric(12, 2)),
        sa.Column("event_date", sa.Date()),
        sa.Column("reference", sa.String(128)),
        sa.Column("on_time", sa.Boolean()),
        sa.Column("notes", sa.Text()),
        sa.Column("attachment_id", sa.Integer(), sa.ForeignKey("settlement_attachments.id")),
        sa.Column("replaces_id", sa.Integer(), sa.ForeignKey("settlement_ledger_entries.id")),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("voided_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("voided_at", sa.DateTime()),
        sa.Column("void_reason", sa.String(500)),
        sa.UniqueConstraint("settlement_id", "request_id", name="uq_settlement_ledger_request"),
        sa.UniqueConstraint("active_reference", name="uq_settlement_ledger_reference"),
        sa.UniqueConstraint("invoice_for", name="uq_settlement_ledger_invoice"),
        sa.UniqueConstraint("replaces_id", name="uq_settlement_ledger_correction"),
    )
    # 历史只有累计数字，不凭最后一次打款日期虚构多笔明细。
    op.execute("""
        INSERT INTO settlement_ledger_entries
            (settlement_id, system_no, entity_code, direction, kind, legacy, amount, event_date, on_time, notes)
        SELECT id, system_no, entity_code, direction, 'payment', 1, paid_amount, paid_date, on_time,
               '历史已结金额结转，日期沿用原单最后收付款日'
        FROM channel_settlements WHERE paid_amount > 0
    """)
    # 旧入口曾支持只上传附件，已有开票日期的才是正式登记。
    op.execute("""
        INSERT INTO settlement_ledger_entries
            (settlement_id, system_no, entity_code, direction, kind, legacy, amount, event_date,
             reference, invoice_for, attachment_id, notes)
        SELECT s.id, s.system_no, s.entity_code, s.direction, 'invoice', 1, s.invoice_amount,
               s.invoice_date, s.invoice_no, s.id,
               (SELECT MAX(a.id) FROM settlement_attachments a
                  WHERE a.settlement_id = s.id AND a.category = 'invoice'),
               '历史发票登记'
        FROM channel_settlements s
        WHERE s.invoice_status = 'issued' AND s.invoice_date IS NOT NULL
    """)


def downgrade() -> None:
    op.drop_table("settlement_ledger_entries")
