"""正式订期到期与读者续订，只读查询。"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas.subscription_reminders import ReminderFilter, ReminderWindow, SubscriptionRemindersOut
from app.services.subscription_reminders import list_reminders

router = APIRouter(prefix="/api/subscription-reminders", tags=["orders"])


@router.get("", response_model=SubscriptionRemindersOut)
def subscription_reminders(
    as_of: date | None = Query(None, le=date.max - timedelta(days=61)),
    window: ReminderWindow = "all",
    status: ReminderFilter | None = None,
    search: str | None = Query(None, max_length=128),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> SubscriptionRemindersOut:
    """按订单明细期末有效收件目标列示到期提醒，默认基准日为北京时间今天。

    汇总应用搜索、不应用状态、窗口和分页。due_60 为第 31–60 天；
    outstanding_30 / outstanding_60 分别为未来 30 / 60 天内所有未完全续订目标（含当日）。
    """
    return list_reminders(
        db, as_of=as_of or datetime.now(ZoneInfo("Asia/Shanghai")).date(),
        window=window, status=status, search=search, skip=skip, limit=limit,
    )
