"""Independent ledger for cash received from channel returns (not invoiceable)."""

from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, Numeric, String, Text, func

from app.database import Base


class ChannelReturnReceipt(Base):
    __tablename__ = "channel_return_receipts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    entity_code = Column(String(16), ForeignKey("financial_entities.code"), nullable=True)
    partner_id = Column(Integer, ForeignKey("partners.id"), nullable=False, index=True)
    settlement_id = Column(Integer, ForeignKey("channel_settlements.id", ondelete="SET NULL"))
    period = Column(String(32))
    return_start_date = Column(Date)
    return_end_date = Column(Date)
    amount = Column(Numeric(12, 2), nullable=False)
    received_date = Column(Date, nullable=False, index=True)
    reference_no = Column(String(64))
    notes = Column(Text)
    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())
