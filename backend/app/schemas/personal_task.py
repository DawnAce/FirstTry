from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

Publication = Literal["general", "cbj", "bmr"]
Frequency = Literal["once", "daily", "weekly", "monthly", "print"]
TaskView = Literal["open", "today", "recurring", "done"]
MAX_DUE = date(9998, 12, 31)


class TaskFields(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    publication: Publication
    due: date | None = Field(ge=date(1000, 1, 1), le=MAX_DUE)
    urgent: bool
    frequency: Frequency

    @model_validator(mode="after")
    def validate_recurring_due(self) -> "TaskFields":
        if self.due is None and self.frequency != "once":
            raise ValueError("周期待办需要截止日期")
        return self


class TaskCreate(TaskFields):
    request_id: UUID


class TaskEdit(TaskFields):
    version: int = Field(ge=1)


class TaskState(BaseModel):
    version: int = Field(ge=1)
    done: bool


class TaskOut(TaskFields):
    id: int
    version: int
    done: bool


class TaskList(BaseModel):
    rows: list[TaskOut]
    total: int


class TaskSummary(BaseModel):
    pending: int
    undated: int
    today: date
    more: bool
