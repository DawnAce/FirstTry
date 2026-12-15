"""发行成本与经营分析。"""
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.schemas.operations import OperatingFilters, OperatingHome, OperatingReport
from app.services import operations

router = APIRouter(prefix="/api/operations", tags=["经营分析"], dependencies=[Depends(get_current_user)])


@router.get("", response_model=OperatingReport)
def read_report(filters: Annotated[OperatingFilters, Query()], db: Session = Depends(get_db)) -> OperatingReport:
    """按已确认刊期、自然月或自然年汇总。默认上海当前月，渠道及我方主体筛选仅用于金额。"""
    return operations.report(db, filters)


@router.get("/home", response_model=OperatingHome)
def read_home(db: Session = Depends(get_db)) -> OperatingHome:
    """返回最近已出刊的确认期、全部主体累计财务待办与待核实运费。"""
    return operations.home(db)
