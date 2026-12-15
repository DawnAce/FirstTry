"""邮局投递 · Pydantic schemas（投递记录 / 工单 / 提交）。"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, List, Literal, Optional, Union

from pydantic import BaseModel, Field, StringConstraints

from app.models.postal_delivery import PostalDeliverySourceType
from app.models.postal_complaint import PostalComplaintStatus
from app.models.postal_complaint_makeup import PostalComplaintMakeupStatus


class PostalCommitIn(BaseModel):
    session_id: str


class TicketOut(BaseModel):
    """统一邮局工单行（投诉 / 改地址 / 回访 归一，仅用于列表呈现）。"""
    type: str                       # complaint | address | follow
    id: int
    year: Optional[int] = None
    delivery_no: Optional[str] = None
    recipient_name: Optional[str] = None
    recipient_phone: Optional[str] = None
    postal_delivery_id: Optional[int] = None
    order_id: Optional[int] = None
    ticket_date: Optional[Union[datetime, date]] = None
    summary: Optional[str] = None
    status: Optional[str] = None     # 投诉三态；改地址 applied/pending/unmatched；回访 None
    handling_count: Optional[int] = None
    applied_to_order: Optional[bool] = None
    pending_copies: int = 0
    allocation_summary: Optional[str] = None


class TicketSummary(BaseModel):
    complaint: int
    address: int
    follow: int
    address_recipient_pending: int = 0


class TicketListOut(BaseModel):
    rows: List[TicketOut]
    total: int
    summary: TicketSummary


PostalSlotStatus = Literal["normal", "pending_replacement", "gift_kept", "replaced"]
PostalSegmentKind = Literal["formal", "replacement_handover"]


class DeliveryOut(BaseModel):
    id: int
    year: int
    delivery_no: str
    order_id: Optional[int] = None
    order_item_id: Optional[int] = None
    fulfillment_target_id: Optional[int] = None
    order_code: Optional[str] = None
    external_order_no: Optional[str] = None
    recipient_name: str
    recipient_phone: Optional[str] = None
    recipient_province: Optional[str] = None
    recipient_city: Optional[str] = None
    recipient_district: Optional[str] = None
    recipient_address: str
    recipient_postal_code: Optional[str] = None
    product: Optional[str] = None
    copies: int
    amount: Optional[Decimal] = None
    coverage_start_date: Optional[date] = None
    coverage_end_date: Optional[date] = None
    source_channel: Optional[str] = None
    distribution_unit_id: Optional[int] = None
    distribution_unit_name: Optional[str] = None
    salesperson: Optional[str] = None
    remittance_name: Optional[str] = None
    source_type: Optional[PostalDeliverySourceType] = None
    slot_status: PostalSlotStatus = "normal"
    vacated_from_issue: Optional[int] = None
    vacated_from_date: Optional[date] = None
    replaced_from_delivery_id: Optional[int] = None
    segment_kind: PostalSegmentKind = "formal"
    link_status: Optional[str] = None
    link_message: Optional[str] = None

    model_config = {"from_attributes": True}


class PostalDeliveryReplaceIn(BaseModel):
    recipient_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    recipient_phone: Optional[str] = Field(default=None, max_length=64)
    recipient_address: Optional[str] = None
    recipient_postal_code: Optional[str] = Field(default=None, max_length=20)
    copies: Optional[int] = Field(default=None, gt=0)
    new_order_id: Optional[int] = Field(default=None, gt=0)
    new_order_item_id: Optional[int] = Field(default=None, gt=0)
    new_fulfillment_target_id: Optional[int] = Field(default=None, gt=0)
    external_order_no: Optional[str] = Field(default=None, max_length=128)
    handover_start_date: date
    handover_end_date: Optional[date] = None
    formal_start_date: Optional[date] = None
    formal_end_date: Optional[date] = None
    segment_kind: PostalSegmentKind = "formal"
    confirm_period_mismatch: bool = False
    notes: Optional[str] = None


class PostalDeliveryReplaceOut(BaseModel):
    original: DeliveryOut
    created: list[DeliveryOut]


class DeliverySummary(BaseModel):
    total_copies: int = 0
    unit_count: int = 0
    missing_unit_count: int = 0
    nearest_expiry_date: Optional[date] = None


class DeliveryListOut(BaseModel):
    rows: List[DeliveryOut]
    total: int
    summary: DeliverySummary = DeliverySummary()


class PostalRenewalRow(BaseModel):
    status: Literal["pending", "needs_link"]
    review_reason: Optional[str] = None
    order_id: int
    order_code: Optional[str] = None
    external_order_no: Optional[str] = None
    order_item_id: int
    fulfillment_target_id: int
    recipient_name: str
    recipient_phone: Optional[str] = None
    recipient_address: str
    product: str
    copies: int
    entitlement_start_date: date
    entitlement_end_date: date
    previous_delivery_id: Optional[int] = None
    previous_delivery_no: Optional[str] = None
    previous_end_date: Optional[date] = None
    proposed_start_date: date
    proposed_end_date: date
    proposed_amount: Decimal
    has_period_mismatch: bool = False
    overlap_delivery_id: Optional[int] = None
    overlap_delivery_no: Optional[str] = None


class PostalRenewalSummary(BaseModel):
    candidate_count: int = 0
    pending_order_count: int = 0
    pending_detail_count: int = 0
    pending_copies: int = 0
    covered_count: int = 0
    needs_link_count: int = 0


class PostalRenewalListOut(BaseModel):
    target_month: str
    rows: List[PostalRenewalRow]
    total: int
    summary: PostalRenewalSummary


class PostalRenewalGenerateIn(BaseModel):
    target_month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    fulfillment_target_ids: List[int] = Field(min_length=1)
    confirm_period_mismatch: bool = False


class PostalRenewalSkipped(BaseModel):
    fulfillment_target_id: int
    reason: str


class PostalRenewalGenerateOut(BaseModel):
    created: List[DeliveryOut]
    created_count: int
    skipped: List[PostalRenewalSkipped]
    skipped_count: int
    linked_existing_count: int = 0


class PostalExactLinkOut(BaseModel):
    linked: int
    unresolved: int
    examined: int


class ComplaintOut(BaseModel):
    id: int
    postal_delivery_id: Optional[int] = None
    order_id: Optional[int] = None
    external_order_no: Optional[str] = None
    complaint_date: Optional[date] = None
    complaint_source: Optional[Literal["客服中心", "发行电话接入", "同事反馈"]] = None
    source_platform: Optional[str] = None
    year: Optional[int] = None
    missing_issues: Optional[str] = None
    handling: Optional[str] = None
    routed_label: Optional[str] = None
    routed_unit_id: Optional[int] = None
    routed_unit_name: Optional[str] = None
    follow_up: Optional[str] = None
    handling_count: Optional[int] = None
    status: PostalComplaintStatus
    first_handler: Optional[str] = None
    snap_name: Optional[str] = None
    snap_phone: Optional[str] = None
    snap_address: Optional[str] = None
    snap_postal_code: Optional[str] = None
    notes: Optional[str] = None
    updated_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class ComplaintSummary(BaseModel):
    open: int = 0
    in_progress: int = 0
    resolved: int = 0


class ComplaintListOut(BaseModel):
    rows: List[ComplaintOut]
    total: int
    summary: ComplaintSummary = ComplaintSummary()


class AddressAllocation(BaseModel):
    kind: Literal["changed", "retained", "pending"]
    copies: int = Field(ge=1)
    name: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    start_date: Optional[date] = None


class AddressChangeOut(BaseModel):
    id: int
    postal_delivery_id: Optional[int] = None
    order_id: Optional[int] = None
    external_order_no: Optional[str] = None
    change_date: Optional[datetime] = None
    old_name: Optional[str] = None
    old_phone: Optional[str] = None
    old_address: Optional[str] = None
    old_copies: Optional[int] = None
    new_name: Optional[str] = None
    new_phone: Optional[str] = None
    new_address: Optional[str] = None
    new_copies: Optional[int] = None
    original_start_month: Optional[str] = None
    effective_start_month: Optional[str] = None
    copy_allocations: Optional[List[AddressAllocation]] = None
    unresolved_copies: int = 0
    handling: Optional[str] = None
    routed_label: Optional[str] = None
    applied_to_order: bool
    applied_by: Optional[int] = None
    applied_at: Optional[datetime] = None
    notes: Optional[str] = None

    model_config = {"from_attributes": True}


class AddressChangeSummary(BaseModel):
    pending_apply: int = 0
    unmatched: int = 0
    applied: int = 0


class AddressChangeListOut(BaseModel):
    rows: List[AddressChangeOut]
    total: int
    summary: AddressChangeSummary = AddressChangeSummary()


class FollowUpOut(BaseModel):
    id: int
    postal_delivery_id: Optional[int] = None
    order_id: Optional[int] = None
    external_order_no: Optional[str] = None
    parent_ticket_id: Optional[int] = None
    follow_up_date: Optional[date] = None
    communication_content: Optional[str] = None
    batch_label: Optional[str] = None
    result: Optional[str] = None
    snap_name: Optional[str] = None
    snap_phone: Optional[str] = None

    model_config = {"from_attributes": True}


class FollowUpListOut(BaseModel):
    rows: List[FollowUpOut]
    total: int


class FinanceOut(BaseModel):
    id: int
    order_id: Optional[int] = None
    external_order_no: Optional[str] = None
    link_by: Optional[str] = None
    payer_name: Optional[str] = None
    product: Optional[str] = None
    copies: Optional[int] = None
    amount: Optional[Decimal] = None
    fee_amount: Optional[Decimal] = None
    net_amount: Optional[Decimal] = None
    collected_at: Optional[date] = None
    invoiced_amount: Optional[Decimal] = None
    buyer_title: Optional[str] = None
    tax_no: Optional[str] = None
    invoice_recipient: Optional[str] = None
    tax_category: Optional[str] = None
    platform: Optional[str] = None
    notes: Optional[str] = None

    model_config = {"from_attributes": True}


class FinanceSummary(BaseModel):
    total_amount: float = 0
    total_net: float = 0
    unlinked_count: int = 0


class FinanceListOut(BaseModel):
    rows: List[FinanceOut]
    total: int
    summary: FinanceSummary = FinanceSummary()


# =====================================================================
# 手工 CRUD 入参（Create / Update）+ 投诉处理流程
#
# 手工新增复用导入时的派生逻辑（编号去零关联投递记录、routed_label 归一、挂单、net=金额-手续费）——
# 见各 service 的 create_*。Update 用 exclude_unset 局部更新（缺省字段不动）。
# =====================================================================


# --- 投递明细 ---------------------------------------------------------
class DeliveryCreateIn(BaseModel):
    year: int = Field(ge=2000, le=2100)
    delivery_no: str = Field(min_length=1)
    recipient_name: str = Field(min_length=1)
    recipient_address: str = Field(min_length=1)
    recipient_phone: Optional[str] = None
    recipient_province: Optional[str] = None
    recipient_city: Optional[str] = None
    recipient_district: Optional[str] = None
    recipient_postal_code: Optional[str] = None
    external_order_no: Optional[str] = None
    product: Optional[str] = None
    copies: int = 1
    amount: Optional[Decimal] = None
    coverage_start_date: Optional[date] = None
    coverage_end_date: Optional[date] = None
    source_channel: Optional[str] = None
    distribution_unit_id: Optional[int] = None
    salesperson: Optional[str] = None
    remittance_name: Optional[str] = None
    remittance_date: Optional[date] = None
    notes: Optional[str] = None


class DeliveryUpdateIn(BaseModel):
    year: Optional[int] = Field(default=None, ge=2000, le=2100)
    delivery_no: Optional[str] = None
    recipient_name: Optional[str] = None
    recipient_address: Optional[str] = None
    recipient_phone: Optional[str] = None
    recipient_province: Optional[str] = None
    recipient_city: Optional[str] = None
    recipient_district: Optional[str] = None
    recipient_postal_code: Optional[str] = None
    external_order_no: Optional[str] = None
    product: Optional[str] = None
    copies: Optional[int] = None
    amount: Optional[Decimal] = None
    coverage_start_date: Optional[date] = None
    coverage_end_date: Optional[date] = None
    source_channel: Optional[str] = None
    distribution_unit_id: Optional[int] = None
    salesperson: Optional[str] = None
    remittance_name: Optional[str] = None
    remittance_date: Optional[date] = None
    notes: Optional[str] = None


# --- 投诉工单 + 处理流程 ---------------------------------------------
class ComplaintCreateIn(BaseModel):
    year: Optional[int] = Field(default=None, ge=2000, le=2100)
    delivery_no: Optional[str] = None          # 与 year 一起关联投递记录（去零编号）
    complaint_date: Optional[date] = None
    complaint_source: Optional[Literal["客服中心", "发行电话接入", "同事反馈"]] = None
    missing_issues: Optional[str] = None       # 投诉情况
    handling: Optional[str] = None             # 处理情况（原文，服务端归一出 routed_label）
    routed_unit_id: Optional[int] = None       # 投递渠道单位
    first_handler: Optional[str] = None
    snap_name: Optional[str] = None
    snap_phone: Optional[str] = None
    snap_address: Optional[str] = None
    snap_postal_code: Optional[str] = None
    status: Optional[PostalComplaintStatus] = None  # 缺省 open
    notes: Optional[str] = None


class ComplaintUpdateIn(BaseModel):
    year: Optional[int] = Field(default=None, ge=2000, le=2100)
    delivery_no: Optional[str] = None
    complaint_date: Optional[date] = None
    complaint_source: Optional[Literal["客服中心", "发行电话接入", "同事反馈"]] = None
    missing_issues: Optional[str] = None
    handling: Optional[str] = None
    routed_unit_id: Optional[int] = None
    first_handler: Optional[str] = None
    follow_up: Optional[str] = None
    snap_name: Optional[str] = None
    snap_phone: Optional[str] = None
    snap_address: Optional[str] = None
    snap_postal_code: Optional[str] = None
    status: Optional[PostalComplaintStatus] = None
    notes: Optional[str] = None


class HandlingCreateIn(BaseModel):
    action: str = Field(min_length=1)                       # 处理过程 / 动作（必填）
    follow_result: Optional[str] = None                     # 回访结果
    result_status: Optional[PostalComplaintStatus] = None   # 本次处理后状态（缺省 in_progress）


class HandlingRecordOut(BaseModel):
    id: int
    complaint_id: int
    event_type: str = "handling"
    source_ticket_id: Optional[int] = None
    handled_at: Optional[datetime] = None
    handled_by: Optional[int] = None
    handled_by_name: Optional[str] = None
    action: str
    follow_result: Optional[str] = None
    result_status: Optional[str] = None

    model_config = {"from_attributes": True}


class ComplaintDetailOut(BaseModel):
    complaint: ComplaintOut
    handlings: List[HandlingRecordOut]


class ComplaintMakeupItemIn(BaseModel):
    issue_number: int = Field(ge=1)
    quantity: int = Field(ge=1)


class ComplaintMakeupCreateIn(BaseModel):
    items: List[ComplaintMakeupItemIn] = Field(min_length=1)
    recipient_name: Optional[str] = Field(default=None, max_length=100)
    recipient_phone: Optional[str] = Field(default=None, max_length=50)
    recipient_address: Optional[str] = None
    responsibility: Literal["zto", "non_zto"] = "non_zto"
    notes: Optional[str] = None


class ComplaintMakeupShipIn(BaseModel):
    tracking_no: str = Field(min_length=1, max_length=64)
    shipped_at: Optional[datetime] = None


class ComplaintMakeupItemOut(BaseModel):
    id: int
    issue_number: int
    quantity: int
    shipping_detail_id: Optional[int] = None
    shipped_at: Optional[datetime] = None
    shipped_quantity: Optional[int] = None
    tracking_no: Optional[str] = None


class ComplaintMakeupTaskOut(BaseModel):
    id: int
    complaint_id: Optional[int] = None
    refund_id: Optional[int] = None
    responsibility: Literal["zto", "non_zto"] = "non_zto"
    freight_exempt: bool = False
    order_id: Optional[int] = None
    postal_delivery_id: Optional[int] = None
    recipient_name: str
    recipient_phone: Optional[str] = None
    recipient_address: str
    status: PostalComplaintMakeupStatus
    tracking_no: Optional[str] = None
    shipped_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_by: Optional[int] = None
    created_at: datetime
    updated_at: datetime
    items: List[ComplaintMakeupItemOut]


class ComplaintMakeupListOut(BaseModel):
    rows: List[ComplaintMakeupTaskOut]
    total: int


# --- 改地址工单 -------------------------------------------------------
class AddressChangeCreateIn(BaseModel):
    year: Optional[int] = Field(default=None, ge=2000, le=2100)
    delivery_no: Optional[str] = None          # 与 year 一起关联投递记录
    change_date: Optional[datetime] = None
    old_name: Optional[str] = None
    old_phone: Optional[str] = None
    old_address: Optional[str] = None
    old_copies: Optional[int] = None
    new_name: Optional[str] = None
    new_phone: Optional[str] = None
    new_address: Optional[str] = None
    new_copies: Optional[int] = None
    original_start_month: Optional[str] = None
    effective_start_month: Optional[str] = None
    copy_allocations: Optional[List[AddressAllocation]] = None
    handling: Optional[str] = None
    notes: Optional[str] = None


class AddressChangeUpdateIn(BaseModel):
    year: Optional[int] = Field(default=None, ge=2000, le=2100)
    delivery_no: Optional[str] = None
    change_date: Optional[datetime] = None
    old_name: Optional[str] = None
    old_phone: Optional[str] = None
    old_address: Optional[str] = None
    old_copies: Optional[int] = None
    new_name: Optional[str] = None
    new_phone: Optional[str] = None
    new_address: Optional[str] = None
    new_copies: Optional[int] = None
    original_start_month: Optional[str] = None
    effective_start_month: Optional[str] = None
    copy_allocations: Optional[List[AddressAllocation]] = None
    handling: Optional[str] = None
    notes: Optional[str] = None


class AddressAllocationResolveIn(BaseModel):
    kind: Literal["changed", "retained"]
    copies: int = Field(ge=1)
    name: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    start_date: Optional[date] = None


class AddressAllocationStartDateIn(BaseModel):
    """仅补齐所选去向的缺失日期；携带查看时的去向快照用于冲突检测。"""

    start_date: date
    expected_allocation: AddressAllocation

    model_config = {"extra": "forbid"}


# --- 回访 -------------------------------------------------------------
class FollowUpCreateIn(BaseModel):
    year: Optional[int] = Field(default=None, ge=2000, le=2100)
    delivery_no: Optional[str] = None          # 与 year 一起关联投递记录
    follow_up_date: Optional[date] = None
    communication_content: Optional[str] = None
    batch_label: Optional[str] = None
    result: Optional[str] = None
    snap_name: Optional[str] = None
    snap_phone: Optional[str] = None


class FollowUpUpdateIn(BaseModel):
    year: Optional[int] = Field(default=None, ge=2000, le=2100)
    delivery_no: Optional[str] = None
    follow_up_date: Optional[date] = None
    communication_content: Optional[str] = None
    batch_label: Optional[str] = None
    result: Optional[str] = None
    snap_name: Optional[str] = None
    snap_phone: Optional[str] = None


# --- 收款 / 发票 ------------------------------------------------------
class FinanceCreateIn(BaseModel):
    external_order_no: Optional[str] = None    # 原始平台订单号（优先挂单）
    payer_name: Optional[str] = None           # 付款人姓名（兜底挂单）
    product: Optional[str] = None
    copies: Optional[int] = None
    amount: Optional[Decimal] = None
    fee_amount: Optional[Decimal] = None
    net_amount: Optional[Decimal] = None       # 空则服务端按 金额-手续费 派生
    collected_at: Optional[date] = None
    invoiced_amount: Optional[Decimal] = None
    buyer_title: Optional[str] = None
    tax_no: Optional[str] = None
    invoice_recipient: Optional[str] = None
    tax_category: Optional[str] = None
    platform: Optional[str] = None
    notes: Optional[str] = None


class FinanceUpdateIn(BaseModel):
    external_order_no: Optional[str] = None
    payer_name: Optional[str] = None
    product: Optional[str] = None
    copies: Optional[int] = None
    amount: Optional[Decimal] = None
    fee_amount: Optional[Decimal] = None
    net_amount: Optional[Decimal] = None
    collected_at: Optional[date] = None
    invoiced_amount: Optional[Decimal] = None
    buyer_title: Optional[str] = None
    tax_no: Optional[str] = None
    invoice_recipient: Optional[str] = None
    tax_category: Optional[str] = None
    platform: Optional[str] = None
    notes: Optional[str] = None


# --- 统一邮局工单写入契约 --------------------------------------------

class ComplaintTicketWriteIn(ComplaintUpdateIn):
    type: Literal["complaint"]


class AddressTicketWriteIn(AddressChangeUpdateIn):
    type: Literal["address"]


class FollowTicketWriteIn(FollowUpUpdateIn):
    type: Literal["follow"]


TicketWriteIn = Annotated[
    Union[ComplaintTicketWriteIn, AddressTicketWriteIn, FollowTicketWriteIn],
    Field(discriminator="type"),
]


class ComplaintTicketOut(ComplaintOut):
    type: Literal["complaint"] = "complaint"


class AddressTicketOut(AddressChangeOut):
    type: Literal["address"] = "address"


class FollowTicketOut(FollowUpOut):
    type: Literal["follow"] = "follow"


class ComplaintTicketDetailOut(ComplaintDetailOut):
    type: Literal["complaint"] = "complaint"


TicketRecordOut = Annotated[
    Union[ComplaintTicketOut, AddressTicketOut, FollowTicketOut],
    Field(discriminator="type"),
]
TicketDetailOut = Annotated[
    Union[ComplaintTicketDetailOut, AddressTicketOut, FollowTicketOut],
    Field(discriminator="type"),
]
