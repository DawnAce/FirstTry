"""中通原始账单、按月核实快照及按期计重基准。"""
from sqlalchemy import (
    Column, DateTime, ForeignKey, Index, Integer, JSON, Numeric, String, UniqueConstraint, func,
)

from app.database import Base


class ZtoIssueWeight(Base):
    __tablename__ = "zto_issue_weights"

    id = Column(Integer, primary_key=True, autoincrement=True)
    publication = Column(String(8), nullable=False)
    issue_no = Column(String(32), nullable=False)
    unit_weight_g = Column(Numeric(12, 2), nullable=False)
    version = Column(Integer, nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("publication", "issue_no", name="uq_zto_weight_issue"),)


class ZtoBillBatch(Base):
    __tablename__ = "zto_bill_batches"

    id = Column(Integer, primary_key=True, autoincrement=True)
    month = Column(String(7), nullable=False, unique=True)
    partner_id = Column(Integer, ForeignKey("partners.id"), nullable=False)
    partner_name = Column(String(128), nullable=False)
    status = Column(String(16), nullable=False)
    version = Column(Integer, nullable=False)
    # 核实只增加版本号，复算产生新一组明细，替换原件还会更新文件版本。
    revision = Column(Integer, nullable=False)
    file_version = Column(Integer, nullable=False)
    issue_keys = Column(JSON, nullable=False)
    warnings = Column(JSON, nullable=False)
    cbj_settlement_id = Column(Integer, ForeignKey("channel_settlements.id"), unique=True)
    bs_settlement_id = Column(Integer, ForeignKey("channel_settlements.id"), unique=True)
    confirmed_at = Column(DateTime)
    confirmed_by = Column(Integer, ForeignKey("users.id"))
    confirm_request = Column(JSON)


class ZtoBillDocument(Base):
    __tablename__ = "zto_bill_documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    batch_id = Column(Integer, ForeignKey("zto_bill_batches.id"), nullable=False)
    file_version = Column(Integer, nullable=False)
    file_index = Column(Integer, nullable=False)
    filename = Column(String(255), nullable=False)
    path = Column(String(512), nullable=False)
    digest = Column(String(64), nullable=False, index=True)
    confirmed_digest = Column(String(64), unique=True)

    __table_args__ = (
        UniqueConstraint("batch_id", "file_version", "file_index", name="uq_zto_file_version"),
    )


class ZtoBillLine(Base):
    __tablename__ = "zto_bill_lines"

    id = Column(Integer, primary_key=True, autoincrement=True)
    batch_id = Column(Integer, ForeignKey("zto_bill_batches.id"), nullable=False)
    revision = Column(Integer, nullable=False)
    file_version = Column(Integer, nullable=False)
    status = Column(String(16), nullable=False)
    tracking_no = Column(String(100))
    # 只有确认计费的正向运费占用唯一运单号，退回、送货和已免运费分别留痕。
    charged_tracking = Column(String(100), unique=True)
    publication = Column(String(8))
    cost_publication = Column(String(8))
    original_amount = Column(Numeric(12, 2))
    calculated_amount = Column(Numeric(16, 2))
    expected_amount = Column(Numeric(16, 2))
    exempt_amount = Column(Numeric(16, 2))
    final_amount = Column(Numeric(12, 2))
    snapshot = Column(JSON, nullable=False)
    review = Column(JSON)

    __table_args__ = (
        Index("ix_zto_lines_batch_revision_status", "batch_id", "revision", "status"),
    )
