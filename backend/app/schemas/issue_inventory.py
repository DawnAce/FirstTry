from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


Warehouse = Literal["office", "zto"]
MovementKind = Literal["opening", "receipt", "revise_receipt", "withdrawal", "loss", "stocktake"]


class InventoryMovementIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    warehouse: Warehouse
    version: int = Field(ge=0, strict=True)
    balance_before: int = Field(strict=True)
    kind: MovementKind
    quantity: int = Field(ge=0, le=10_000_000, strict=True)
    reason: str = Field(min_length=1, max_length=255)
    correction_of: int | None = Field(default=None, gt=0, strict=True)
    reference: str | None = Field(default=None, max_length=80)
    destination: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def validate_movement(self) -> "InventoryMovementIn":
        if self.quantity == 0 and self.kind in ("receipt", "withdrawal", "loss"):
            raise ValueError("印厂直入、领用和损耗份数须大于零")
        if (self.kind == "revise_receipt") != (self.correction_of is not None):
            raise ValueError("仅更正印厂直入时需要指定原流水")
        self.reference = self.reference or None
        self.destination = self.destination or None
        if self.destination and self.kind != "withdrawal":
            raise ValueError("只有领用单可填写领用去向")
        return self


class WarehouseBalance(BaseModel):
    warehouse: Warehouse
    version: int = 0
    opening: int | None = None
    received: int = 0
    transferred: int = 0
    makeup: int = 0
    issued: int = 0
    lost: int = 0
    adjustment: int = 0
    stocktaken: bool = False
    balance: int = 0


class InventoryEntry(BaseModel):
    id: int
    warehouse: Warehouse
    kind: MovementKind | Literal["transfer", "makeup"]
    delta: int
    quantity: int
    reason: str
    correction_of: int | None = None
    reference: str | None = None
    destination: str | None = None
    user_name: str | None = None
    shipping_detail_id: int | None = None
    created_at: datetime | None


class IssueInventoryOut(BaseModel):
    issue_number: int
    balances: list[WarehouseBalance]
    entries: list[InventoryEntry]


class InventorySaved(BaseModel):
    id: int
