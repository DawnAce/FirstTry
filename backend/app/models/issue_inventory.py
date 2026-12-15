"""按刊期和库房记录人工库存变动。转库和补发直接取业务凭证。"""

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base


class IssueInventoryMovement(Base):
    __tablename__ = "issue_inventory_movements"

    id = Column(Integer, primary_key=True, autoincrement=True)
    issue_id = Column(Integer, ForeignKey("issues.id"), nullable=False)
    warehouse = Column(String(16), nullable=False)
    version = Column(Integer, nullable=False)
    kind = Column(String(16), nullable=False)
    quantity = Column(Integer, nullable=False)
    balance_before = Column(BigInteger, nullable=False)
    delta = Column(BigInteger, nullable=False)
    correction_of = Column(Integer, ForeignKey("issue_inventory_movements.id"), nullable=True)
    reference = Column(String(80), nullable=True)
    destination = Column(String(100), nullable=True)
    reason = Column(String(255), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("issue_id", "warehouse", "version", name="uq_issue_inventory_version"),
        UniqueConstraint("issue_id", "warehouse", "reference", name="uq_issue_inventory_reference"),
        UniqueConstraint("correction_of", name="uq_issue_inventory_correction"),
    )
