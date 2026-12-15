"""渠道结算的逐笔收付款与收开票凭证。"""

from sqlalchemy import (
    Boolean, Column, Date, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint, func,
)

from app.database import Base


class SettlementLedgerEntry(Base):
    __tablename__ = "settlement_ledger_entries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    settlement_id = Column(Integer, ForeignKey("channel_settlements.id"))
    system_no = Column(String(64), nullable=False)
    entity_code = Column(String(16), ForeignKey("financial_entities.code"))
    direction = Column(String(16), nullable=False)
    kind = Column(String(16), nullable=False)
    legacy = Column(Boolean, nullable=False, default=False, server_default="0")
    request_id = Column(String(64))
    request_hash = Column(String(64))
    # 作废时释放登记约束，原金额、日期、附件与原编号永久保留。
    active_reference = Column(String(64))
    invoice_for = Column(Integer)
    amount = Column(Numeric(12, 2))
    event_date = Column(Date)
    reference = Column(String(128))
    on_time = Column(Boolean)
    notes = Column(Text)
    attachment_id = Column(Integer, ForeignKey("settlement_attachments.id"))
    replaces_id = Column(Integer, ForeignKey("settlement_ledger_entries.id"))
    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    voided_by = Column(Integer, ForeignKey("users.id"))
    voided_at = Column(DateTime)
    void_reason = Column(String(500))

    __table_args__ = (
        UniqueConstraint("settlement_id", "request_id", name="uq_settlement_ledger_request"),
        UniqueConstraint("active_reference", name="uq_settlement_ledger_reference"),
        UniqueConstraint("invoice_for", name="uq_settlement_ledger_invoice"),
        UniqueConstraint("replaces_id", name="uq_settlement_ledger_correction"),
    )
