"""经营成本只列有核实来源的费用，缺项保持空值。"""
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class CostSource(BaseModel):
    kind: Literal["zto", "guangzhou"]
    period: str
    status: Literal["draft", "confirmed"]
    amount: Decimal | None = None
    shared_amount: Decimal | None = None
    shared_count: int = 0
    pending_lines: int = 0
    settlement_ids: list[int] = Field(default_factory=list)


class OperatingCost(BaseModel):
    verified_amount: Decimal | None = None
    zto_amount: Decimal | None = None
    cbj_amount: Decimal | None = None
    bs_amount: Decimal | None = None
    mixed_amount: Decimal | None = None
    guangzhou_amount: Decimal | None = None
    shared_amount: Decimal | None = None
    shared_count: int = 0
    pending_lines: int = 0
    matched_copies: int = 0
    matched_amount: Decimal | None = None
    freight_per_copy: Decimal | None = None
    missing: list[str] = Field(default_factory=list)
    sources: list[CostSource] = Field(default_factory=list)
