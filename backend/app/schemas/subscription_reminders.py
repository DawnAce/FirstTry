"""正式订期到期提醒。份数和续订依据均对应同一个收件目标。"""
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from app.models.order_item import Publication, PublicationFormat

ReminderWindow = Literal["all", "0-30", "31-60"]
ReminderStatus = Literal["pending", "partial", "renewed", "review"]
ReminderFilter = ReminderStatus | Literal["outstanding"]


class RenewalReference(BaseModel):
    order_id: int
    order_code: str | None
    external_order_no: str | None
    order_item_id: int
    target_id: int
    coverage_start_date: date
    coverage_end_date: date
    quantity: int


class SubscriptionReminder(BaseModel):
    order_id: int
    order_code: str | None
    external_order_no: str | None
    order_item_id: int
    target_id: int | None
    publication: Publication
    publication_format: PublicationFormat
    recipient_name: str | None
    recipient_phone: str | None
    coverage_start_date: date | None
    coverage_end_date: date
    days_remaining: int
    quantity: int
    renewed_quantity: int = 0
    remaining_quantity: int
    status: ReminderStatus
    reason: str
    renewals: list[RenewalReference] = Field(default_factory=list)


class ReminderSummary(BaseModel):
    due_30: int
    due_60: int
    outstanding_30: int
    outstanding_60: int
    pending: int
    partial: int
    renewed: int
    review: int


class SubscriptionRemindersOut(BaseModel):
    as_of: date
    summary: ReminderSummary
    total: int
    rows: list[SubscriptionReminder]
