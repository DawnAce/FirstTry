"""按实际采用的需求分项或历史报数分项留存渠道交付依据。"""
from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, String, func

from app.database import Base


class ChannelDeliveryEvent(Base):
    __tablename__ = "channel_delivery_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    issue_id = Column(Integer, ForeignKey("issues.id"), nullable=False, index=True)
    category = Column(String(50), nullable=False)
    sub_category = Column(String(100), nullable=False)
    line_id = Column(Integer, ForeignKey("channel_demand_lines.id"))
    action = Column(String(32), nullable=False)
    quantity = Column(Integer, nullable=False)
    event_date = Column(Date, nullable=False)
    reference = Column(String(100), nullable=False)
    reason = Column(String(500), nullable=False)
    # 同一条发货只允许归属一个渠道分项。撤销关联时释放唯一键，审计保留原编号。
    shipping_detail_id = Column(Integer, ForeignKey("shipping_details.id"), unique=True)
    related_id = Column(Integer, ForeignKey("channel_delivery_events.id"))
    token = Column(String(64), nullable=False, unique=True)
    request_hash = Column(String(64), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
