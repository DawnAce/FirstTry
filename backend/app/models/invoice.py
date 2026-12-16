import enum

from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class InvoiceType(str, enum.Enum):
    normal = "normal"              # 正票
    red_reversal = "red_reversal"  # 红冲（退款冲红）


class Invoice(Base):
    """订单发票登记（开票 + 退款冲红追踪）。

    只做登记 / 追踪，不生成发票文件。正票可分次登记，累计正票扣除已冲红后的净额受
    有效可开上限约束。待开票及需冲红差额由 ``finance_service`` 根据订单与票据实时推导。
    每条登记可选归档一份电子发票附件，文件通过鉴权接口读取，不做静态暴露。
    """

    __tablename__ = "invoices"

    id = Column(Integer, primary_key=True, autoincrement=True)
    order_id = Column(
        Integer,
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    invoice_type = Column(
        SAEnum(InvoiceType),
        nullable=False,
        default=InvoiceType.normal,
    )
    invoice_no = Column(String(64), nullable=True, index=True)
    amount = Column(Numeric(10, 2), nullable=True)
    issued_date = Column(Date, nullable=True)
    buyer_title = Column(Text, nullable=True)   # 开票抬头
    tax_no = Column(String(64), nullable=True)  # 税号
    attachment_filename = Column(String(255), nullable=True)
    attachment_path = Column(String(500), nullable=True)
    notes = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime,
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    order = relationship("Order")

    @property
    def has_attachment(self) -> bool:
        return bool(self.attachment_path)
