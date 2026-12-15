"""Pydantic schemas for 合同管理（合作渠道 + 渠道合同）。

``Partner*`` / ``Contract*`` 是 admin CRUD 载荷；``*Out`` 用于响应。``ContractOut`` 含
派生字段 ``partner_name`` / ``partner_type`` / ``has_attachment`` / ``is_expiring``，由 api 组装。
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field

from app.models.financial_entity import EntityCode
from app.models.contract import ContractStatus
from app.models.partner import PartnerType, SalesModePolicy


# --------------------------------------------------------------------------- #
# 合作渠道 Partner
# --------------------------------------------------------------------------- #
class PartnerBase(BaseModel):
    entity_code: EntityCode | None = None
    name: str = Field(min_length=1, max_length=128)
    partner_type: PartnerType = PartnerType.other
    contact_person: Optional[str] = Field(default=None, max_length=64)
    contact_phone: Optional[str] = Field(default=None, max_length=64)
    settlement_account: Optional[str] = Field(default=None, max_length=255)
    sales_mode_policy: SalesModePolicy = SalesModePolicy.not_applicable
    invoice_title: Optional[str] = Field(default=None, max_length=255)
    tax_no: Optional[str] = Field(default=None, max_length=64)
    taxpayer_type: Optional[str] = Field(default=None, max_length=32)
    default_invoice_type: Optional[str] = Field(default=None, max_length=32)
    default_tax_rate: Optional[Decimal] = Field(default=None, ge=0, le=1)
    default_invoice_content: Optional[str] = Field(default=None, max_length=255)
    default_invoice_unit: Optional[str] = Field(default=None, max_length=32)
    default_invoice_unit_price: Optional[Decimal] = Field(default=None, ge=0)
    notes: Optional[str] = None
    active: bool = True
    has_return_business: bool = False


class PartnerCreate(PartnerBase):
    pass


class PartnerUpdate(BaseModel):
    entity_code: EntityCode | None = None
    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    partner_type: Optional[PartnerType] = None
    contact_person: Optional[str] = Field(default=None, max_length=64)
    contact_phone: Optional[str] = Field(default=None, max_length=64)
    settlement_account: Optional[str] = Field(default=None, max_length=255)
    sales_mode_policy: Optional[SalesModePolicy] = None
    invoice_title: Optional[str] = Field(default=None, max_length=255)
    tax_no: Optional[str] = Field(default=None, max_length=64)
    taxpayer_type: Optional[str] = Field(default=None, max_length=32)
    default_invoice_type: Optional[str] = Field(default=None, max_length=32)
    default_tax_rate: Optional[Decimal] = Field(default=None, ge=0, le=1)
    default_invoice_content: Optional[str] = Field(default=None, max_length=255)
    default_invoice_unit: Optional[str] = Field(default=None, max_length=32)
    default_invoice_unit_price: Optional[Decimal] = Field(default=None, ge=0)
    notes: Optional[str] = None
    active: Optional[bool] = None
    has_return_business: bool = False


class PartnerOut(PartnerBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# --------------------------------------------------------------------------- #
# 渠道合同 Contract
# --------------------------------------------------------------------------- #
class ContractBase(BaseModel):
    entity_code: EntityCode | None = None
    partner_id: int
    contract_no: Optional[str] = Field(default=None, max_length=128)
    title: str = Field(min_length=1, max_length=255)
    sign_year: Optional[int] = Field(default=None, ge=1900, le=2999)
    sign_date: Optional[date] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    amount: Optional[Decimal] = Field(default=None, ge=0)
    status: ContractStatus = ContractStatus.active
    notes: Optional[str] = None


class ContractCreate(ContractBase):
    pass


class ContractUpdate(BaseModel):
    entity_code: EntityCode | None = None
    partner_id: Optional[int] = None
    contract_no: Optional[str] = Field(default=None, max_length=128)
    title: Optional[str] = Field(default=None, min_length=1, max_length=255)
    sign_year: Optional[int] = Field(default=None, ge=1900, le=2999)
    sign_date: Optional[date] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    amount: Optional[Decimal] = Field(default=None, ge=0)
    status: Optional[ContractStatus] = None
    notes: Optional[str] = None


class ContractOut(ContractBase):
    id: int
    partner_name: str = ""
    # 正常一定有值；仅当外键悬空（异常数据）时为 None —— 优雅降级，不让整页 500。
    partner_type: Optional[PartnerType] = None
    attachment_filename: Optional[str] = None
    has_attachment: bool = False
    # 派生提示：状态为生效且 end_date 在今天起 30 天内（含已过期为负不算）。
    is_expiring: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
