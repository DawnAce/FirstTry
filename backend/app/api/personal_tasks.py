from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models import PersonalTask, User
from app.schemas.personal_task import (
    Publication, TaskCreate, TaskEdit, TaskList, TaskOut, TaskState, TaskSummary, TaskView,
)
from app.services import personal_tasks

router = APIRouter(prefix="/api/tasks", tags=["个人待办"])


@router.get("", response_model=TaskList)
def list_tasks(view: TaskView = "open", publication: Publication | None = None,
               page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
               db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> TaskList:
    """按截止日和紧急程度分页列出本人的待办。"""
    return personal_tasks.list_tasks(db, user, view, publication, page, page_size)


@router.get("/summary", response_model=TaskSummary)
def summary(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> TaskSummary:
    """本人未完成总数、其中无截止日的免提醒数及上海业务日期。"""
    return personal_tasks.summary(db, user)


@router.post("/refresh", response_model=TaskSummary)
def refresh(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> TaskSummary:
    """为逾期周期事项补建下一条，保留原事项。"""
    return personal_tasks.summary(db, user, refresh=True)


@router.post("", response_model=TaskOut)
def create(data: TaskCreate, db: Session = Depends(get_db),
           user: User = Depends(get_current_user)) -> PersonalTask:
    """按本账号请求号幂等新增待办。不重复事项可显式传 due=null 免提醒。"""
    return personal_tasks.create(db, user, data)


@router.put("/{task_id}", response_model=TaskOut)
def edit(task_id: int, data: TaskEdit, db: Session = Depends(get_db),
         user: User = Depends(get_current_user)) -> PersonalTask:
    """修改本人未完成事项及后续重复规则。周期待办必须指定截止日期。"""
    return personal_tasks.update(db, user, task_id, data)


@router.put("/{task_id}/state", response_model=TaskOut)
def change_state(task_id: int, data: TaskState, db: Session = Depends(get_db),
                 user: User = Depends(get_current_user)) -> PersonalTask:
    """完成或恢复本人待办。"""
    return personal_tasks.update(db, user, task_id, data)
