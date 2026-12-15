from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.financial_entity import EntityCode


EntityFilter = Literal["press", "media", "pending"]


class EntityProfile(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, from_attributes=True)

    tax_no: str | None = Field(None, max_length=64)
    registered_address: str | None = Field(None, max_length=255)
    phone: str | None = Field(None, max_length=64)
    bank_name: str | None = Field(None, max_length=128)
    bank_account: str | None = Field(None, max_length=64)
    version: int = Field(ge=1)


class EntityOut(EntityProfile):
    code: EntityCode
    name: str


class OrderEntityConfirmation(BaseModel):
    entity_code: EntityCode
    expected_code: EntityCode | None
    expected_confirmed: bool
    reason: str | None = Field(None, max_length=500)
