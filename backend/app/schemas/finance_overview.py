from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from app.models.financial_entity import EntityCode
from app.models.order import OrderCommercialStatus

FinanceKind = Literal["order", "settlement", "channel_return", "shipping_fee"]
FinanceTask = Literal[
    "receivable", "payable", "invoice", "receive_invoice", "reversal",
    "carry", "review", "collected", "paid", "refunded",
]


class FinanceRow(BaseModel):
    kind: FinanceKind
    source_id: int
    document_no: str | None
    external_no: str | None
    counterparty: str
    entity_code: EntityCode | None
    business_date: date | None
    period: str | None
    related_settlement_id: int | None
    order_voided: bool
    commercial_status: OrderCommercialStatus | None
    direction: Literal["receivable", "payable", "receipt"]
    amount_due: Decimal | None
    cash_amount: Decimal
    refunded_amount: Decimal | None
    net_amount: Decimal | None
    outstanding: Decimal | None
    invoice_state: Literal["not_required", "issued", "pending", "needs_red_reversal", "review"]
    invoice_balance: Decimal
    reversal_balance: Decimal
    review_reason: str | None


class FinanceSummary(BaseModel):
    receivable: Decimal
    payable: Decimal
    outstanding_receivable: Decimal
    outstanding_payable: Decimal
    collected: Decimal
    refunded: Decimal
    net_collected: Decimal
    paid: Decimal
    invoice: Decimal
    receive_invoice: Decimal
    reversal: Decimal
    carry: Decimal
    return_amount: Decimal
    shipping_fee_net: Decimal
    review_count: int
    entity_pending_count: int


class FinanceOverviewOut(BaseModel):
    summary: FinanceSummary
    rows: list[FinanceRow]
    total: int
    page: int
    page_size: int
