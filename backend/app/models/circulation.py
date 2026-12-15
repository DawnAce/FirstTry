"""单期发行核对的人工凭证，按来源追加版本。"""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, UniqueConstraint, func

from app.database import Base


class CirculationRecord(Base):
    __tablename__ = "circulation_records"

    id = Column(Integer, primary_key=True)
    issue_id = Column(Integer, ForeignKey("issues.id"), nullable=False)
    source_key = Column(String(200), nullable=False)
    version = Column(Integer, nullable=False)
    fingerprint = Column(String(64), nullable=False)
    quantity = Column(Integer)
    allocations = Column(JSON, nullable=False)
    reason = Column(String(500), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    __table_args__ = (
        UniqueConstraint("issue_id", "source_key", "version", name="uq_circulation_source_version"),
    )
