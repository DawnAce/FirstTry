"""订单现金更正按原流水追加版本，金额归零表示作废，原业务凭证持续可查。"""
from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, Numeric, String, UniqueConstraint, func

from app.database import Base


class OrderCashAdjustment(Base):
    __tablename__ = "order_cash_adjustments"

    id = Column(Integer, primary_key=True)
    payment_id = Column(Integer, ForeignKey("payment_collections.id"))
    refund_id = Column(Integer, ForeignKey("refunds.id"))
    version = Column(Integer, nullable=False)
    amount_before = Column(Numeric(10, 2), nullable=False)
    amount_after = Column(Numeric(10, 2), nullable=False)
    reason = Column(String(500), nullable=False)
    operator_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint("(payment_id IS NULL) <> (refund_id IS NULL)", name="ck_cash_adjustment_source"),
        UniqueConstraint("payment_id", "version", name="uq_payment_adjustment_version"),
        UniqueConstraint("refund_id", "version", name="uq_refund_adjustment_version"),
    )
