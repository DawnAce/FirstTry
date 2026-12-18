from calendar import monthrange
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.models import PersonalTask, User
from app.schemas.personal_task import (
    MAX_DUE, Publication, TaskCreate, TaskEdit, TaskFields, TaskList, TaskState, TaskSummary, TaskView,
)
from app.services.operation_log_service import record_operation


def today() -> date:
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def normalize_due(day: date, frequency: str) -> date:
    if frequency not in ("monthly", "print"):
        return day
    # 二月不单独出刊，跳过一月底，二月底确认合刊。
    if frequency == "print" and day.month == 1:
        day = day.replace(month=2, day=1)
    return day.replace(day=monthrange(day.year, day.month)[1])


def next_due(day: date, frequency: str) -> date:
    step = 7 if frequency == "weekly" else 1
    due = normalize_due(day + timedelta(days=step), frequency)
    if due > MAX_DUE:
        raise HTTPException(409, "下一次截止日期超出范围，请调整日期或改为不重复后再完成")
    return due


def fields(data: TaskFields) -> dict:
    values = data.model_dump(include=set(TaskFields.model_fields))
    if data.due is not None:
        values["due"] = normalize_due(data.due, data.frequency)
    if data.frequency == "print":
        values["publication"] = "bmr"
    return values


def save(db: Session, user: User, task: PersonalTask, action: str) -> None:
    try:
        db.flush()
        record_operation(db, user=user, table_name="personal_tasks", record_id=task.id, action=action)
        db.commit()
    except StaleDataError:
        db.rollback()
        raise HTTPException(409, "待办已更新，请刷新后重试") from None


def create(db: Session, user: User, data: TaskCreate) -> PersonalTask:
    request_id = str(data.request_id)
    existing = db.query(PersonalTask).filter_by(owner_id=user.id, request_id=request_id)
    previous = existing.first()
    if previous:
        return previous
    task = PersonalTask(owner_id=user.id, request_id=request_id, **fields(data))
    db.add(task)
    try:
        save(db, user, task, "create")
    except IntegrityError:
        db.rollback()
        previous = existing.first()
        if previous:
            return previous
        raise
    return task


def advance(db: Session, task: PersonalTask) -> PersonalTask:
    # 只有最新一条持有重复规则。恢复历史待办时不会再次派生下一条。
    successor = PersonalTask(
        owner_id=task.owner_id, request_id=str(uuid4()), title=task.title,
        publication=task.publication, urgent=task.urgent, frequency=task.frequency,
        due=next_due(task.due, task.frequency),
    )
    db.add(successor)
    task.frequency = "once"
    return successor


def update(db: Session, user: User, task_id: int, data: TaskEdit | TaskState) -> PersonalTask:
    task = db.query(PersonalTask).filter_by(owner_id=user.id, id=task_id).with_for_update().first()
    if not task:
        raise HTTPException(404, "未找到待办")
    if task.version != data.version:
        raise HTTPException(409, "待办已更新，请刷新后重试")
    if isinstance(data, TaskState):
        if task.done == data.done:
            return task
        if data.done and task.frequency != "once":
            advance(db, task)
        task.done = data.done
    else:
        if task.done:
            raise HTTPException(409, "请先恢复待办")
        for name, value in fields(data).items():
            setattr(task, name, value)
    save(db, user, task, "update")
    return task


def summary(db: Session, user: User, refresh: bool = False) -> TaskSummary:
    day = today()
    pending = db.query(PersonalTask).filter_by(owner_id=user.id, done=False)
    overdue = pending.filter(PersonalTask.frequency != "once", PersonalTask.due < day)
    if refresh:
        batch = overdue.order_by(PersonalTask.id).limit(100).with_for_update().all()
        remaining = 100
        for task in batch:
            current = task
            while current.due < day and remaining:
                current = advance(db, current)
                remaining -= 1
            record_operation(db, user=user, table_name="personal_tasks", record_id=task.id, action="update")
            if not remaining:
                break
        if batch:
            try:
                db.commit()
            except StaleDataError:
                db.rollback()
                raise HTTPException(409, "待办已更新，请刷新后重试") from None
    total, dated = pending.with_entities(func.count(PersonalTask.id), func.count(PersonalTask.due)).one()
    return TaskSummary(pending=total, undated=total - dated, today=day, more=overdue.first() is not None)


def list_tasks(db: Session, user: User, view: TaskView, publication: Publication | None,
               page: int, page_size: int) -> TaskList:
    day = today()
    due = PersonalTask.due
    query = db.query(PersonalTask).filter_by(owner_id=user.id, done=view == "done")
    if publication:
        query = query.filter_by(publication=publication)
    if view == "today":
        query = query.filter(due <= day)
    if view == "recurring":
        query = query.filter(PersonalTask.frequency != "once")
    priority = case((due < day, 0), (PersonalTask.urgent, 1), else_=2)
    ordered = query.order_by(priority, due.is_(None), due, PersonalTask.id)
    if view == "done":
        ordered = query.order_by(due.desc(), PersonalTask.id.desc())
    rows = ordered.offset((page - 1) * page_size).limit(page_size).all()
    return TaskList.model_validate({"rows": rows, "total": query.count()}, from_attributes=True)
