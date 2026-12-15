"""渠道结算业务批次、逐期数量分摊及提交时的确认依据。"""
from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, JSON, String, UniqueConstraint, func

from app.database import Base


class ChannelBillingBatch(Base):
    __tablename__ = "channel_billing_batches"

    id = Column(Integer, primary_key=True, autoincrement=True)
    partner_id = Column(Integer, ForeignKey("partners.id"), nullable=False, index=True)
    category = Column(String(32), nullable=False)
    period_start = Column(Date, nullable=False, index=True)
    period_end = Column(Date, nullable=False)
    settlement_id = Column(Integer, ForeignKey("channel_settlements.id"), nullable=False, unique=True)
    fee_settlement_id = Column(Integer, ForeignKey("channel_settlements.id"), unique=True)
    # 成都半年、广州季度各一个批次，北京按实际单据分批核销。
    period_key = Column(String(100), unique=True)
    token = Column(String(64), nullable=False, unique=True)
    request_hash = Column(String(64), nullable=False)
    snapshot = Column(JSON, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class ChannelBillingLine(Base):
    __tablename__ = "channel_billing_lines"

    id = Column(Integer, primary_key=True, autoincrement=True)
    batch_id = Column(Integer, ForeignKey("channel_billing_batches.id"), nullable=False)
    issue_id = Column(Integer, ForeignKey("issues.id"), nullable=False, index=True)
    source_key = Column(String(64), nullable=False, index=True)
    quantity = Column(Integer, nullable=False)
    snapshot = Column(JSON, nullable=False)

    __table_args__ = (UniqueConstraint("batch_id", "source_key", name="uq_channel_billing_source"),)
