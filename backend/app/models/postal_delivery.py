"""邮局投递 · 投递记录（重构后）。

**邮局投递 = 一种投递方式，与中通 ZTO-MF 同级。** 数据来源于平台订单，但邮局明细本身是
**投递记录、不是订单**（照 ``shipping_details`` 的成熟模型）：

* ``PostalDelivery``      —— 一条投递记录（《邮局读者明细》一行）。``(year, delivery_no)``
  唯一；``order_id / order_item_id / fulfillment_target_id`` 全可空——该表只有内部「编号」、
  没有平台订单号，多数记录独立（你不负责的平台就是纯投递数据），将来有平台订单号且对得上
  才挂真实订单。与中通一样「可挂单 / 可独立」。

投递明细为纯台账；给邮局的名单由「订报转投」产出（原月度起投明细/快照层已移除）。
"""

import enum

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class PostalDeliverySourceType(str, enum.Enum):
    """一条投递记录的来源（照 ``shipping_details`` 的 source_type）。

    * ``historical_import`` —— 导入《邮局读者明细》（默认）。
    * ``order_generated``   —— 将来：从真实平台订单同步生成。
    * ``manual``            —— 页面手工新增。
    * ``subscription_generated`` —— 由「订报转投」版本设为有效时汇入。
    """

    historical_import = "historical_import"
    order_generated = "order_generated"
    manual = "manual"
    subscription_generated = "subscription_generated"


class PostalDelivery(Base):
    """邮局投递记录（投递层，与中通 ``shipping_details`` 同级，可挂订单 / 可独立）。"""

    __tablename__ = "postal_delivery"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 身份 / 去重键：年度 + 编号（去前导零，如 "000680"→"680"）。
    year = Column(Integer, nullable=False, index=True)
    delivery_no = Column(String(64), nullable=False)
    # 挂真实订单：有平台订单号且是负责的平台才挂；SET NULL（订单删了记录仍在）。多数为空。
    order_id = Column(
        Integer,
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    order_item_id = Column(
        Integer,
        ForeignKey("order_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    fulfillment_target_id = Column(
        Integer,
        ForeignKey("fulfillment_targets.id", ondelete="SET NULL"),
        nullable=True,
    )
    external_order_no = Column(String(128), nullable=True, index=True)  # 平台订单号（将来补齐）
    # 由哪个「订报转投」批次汇入（用于幂等替换；SET NULL 保留记录）。多数为空。
    subscription_batch_id = Column(
        Integer,
        ForeignKey("subscription_batches.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # 订报版本切换时不物理删除旧记录：保留稳定 id，避免工单关联被 SET NULL。
    # 归档记录不进入当前投递明细，也不参与新工单的自动关联。
    is_archived = Column(Boolean, default=False, server_default="0", nullable=False, index=True)
    source_type = Column(
        SAEnum(PostalDeliverySourceType, name="postaldeliverysourcetype"),
        default=PostalDeliverySourceType.historical_import,
        server_default="historical_import",
        nullable=False,
        index=True,
    )
    slot_status = Column(String(32), nullable=False, default="normal", server_default="normal", index=True)
    vacated_from_issue = Column(Integer)
    vacated_from_date = Column(Date)
    replaced_from_delivery_id = Column(
        Integer, ForeignKey("postal_delivery.id", name="fk_postal_delivery_replaced_from", ondelete="SET NULL")
    )
    segment_kind = Column(String(32), nullable=False, default="formal", server_default="formal")
    # 收报人。
    recipient_name = Column(String(128), nullable=False)
    recipient_phone = Column(String(64), nullable=True)
    recipient_province = Column(String(50), nullable=True)
    recipient_city = Column(String(50), nullable=True)
    recipient_district = Column(String(50), nullable=True)
    recipient_address = Column(Text, nullable=False)
    recipient_postal_code = Column(String(20), nullable=True)
    # 订阅信息。
    product = Column(String(64), nullable=True)                # 产品（认不出留原文，不强求枚举）
    copies = Column(Integer, default=1, nullable=False)        # 份数
    amount = Column(Numeric(10, 2), nullable=True)             # 金额
    coverage_start_date = Column(Date, nullable=True, index=True)  # 起投（归批依据）
    coverage_end_date = Column(Date, nullable=True)               # 止
    source_channel = Column(String(64), nullable=True)         # 渠道/平台（CBJ+小程序 等）
    # 投递单位（各地集订分送 → partners.distribution）；原表未填则留空、不推断。
    distribution_unit_id = Column(
        Integer,
        ForeignKey("partners.id"),
        nullable=True,
        index=True,
    )
    salesperson = Column(String(64), nullable=True)            # 业务员
    remittance_name = Column(String(128), nullable=True)       # 汇款名称（付款方）
    remittance_date = Column(Date, nullable=True)              # 汇款日期
    notes = Column(Text, nullable=True)                        # 备注（赠阅/关联等杂项）
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime,
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint("year", "delivery_no", name="uq_postal_delivery_year_no"),
        Index("ix_postal_delivery_replaced_from", "replaced_from_delivery_id"),
    )
