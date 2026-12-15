"""中通月度运费预览、核实与应付确认。"""
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import User, ZtoBillLine
from app.schemas.zto_billing import (
    Batch, BillingPage, ConfirmRequest, Filters, Month, ReviewRequest, Version, Weight, WeightKey, WeightUpdate,
)
from app.services import zto_billing_query as query, zto_billing_service as service
from app.services.attachment_service import sha256_hex
from app.services.zto_billing_close import confirm
from app.services.zto_billing_export import export_billing

router = APIRouter(prefix="/api/zto-billing", tags=["zto-billing"], dependencies=[Depends(get_current_user)])
Admin = Annotated[User, Depends(require_admin)]
WriteDB = Annotated[Session, Depends(get_db, use_cache=False)]
MAX_FILE_SIZE = 20 * 1024 * 1024


@router.get("/{month}", response_model=BillingPage)
def page(month: Month, filters: Annotated[Filters, Query()], db: Session = Depends(get_db)) -> BillingPage:
    """按实际发货月查询账单预览、全月合计、筛选后的分页明细与待关联应付。"""
    return query.page(db, month, filters)


@router.get("/{month}/weights", response_model=Weight | None)
def get_weight(month: Month, key: Annotated[WeightKey, Query()], db: Session = Depends(get_db)) -> Weight | None:
    """按刊物和期号查询跨月共用的单份克重。"""
    value = query.weight_query(db, key).one_or_none()
    return Weight.model_validate(value) if value else None


@router.put("/{month}/weights", response_model=Weight)
def save_weight(month: Month, data: WeightUpdate, user: Admin, db: WriteDB) -> Weight:
    """校验版本并登记刊重。已生成的预览需显式刷新，已确认的快照锁定。"""
    return service.set_weight(db, user, data)


@router.post("/{month}/upload", response_model=Batch)
def upload(
    month: Month, user: Admin, db: WriteDB, files: Annotated[list[UploadFile], File()],
    partner_id: Annotated[int, Form(gt=0)], version: Annotated[int, Form(ge=0)],
    reason: Annotated[str, Form(max_length=500)] = "",
) -> Batch:
    """校验同月一至两份原始工作簿，存档并生成待核实的预览。"""
    if not 1 <= len(files) <= 2:
        raise HTTPException(422, "请选择一至两份同月中通账单")
    books = []
    for file in files:
        name = Path((file.filename or "").strip()).name
        if len(name) > 255 or not name.lower().endswith(".xlsx"):
            raise HTTPException(422, "请上传文件名不超过 255 字的 .xlsx 原件")
        content = file.file.read(MAX_FILE_SIZE + 1)
        if not content or len(content) > MAX_FILE_SIZE:
            raise HTTPException(422, "请核对原件是否为空或超过 20 MB")
        books.append(service.Workbook(name, content, sha256_hex(content)))
    return service.upload(db, user, month, partner_id, version, books, reason)


@router.post("/{month}/refresh", response_model=Batch)
def refresh(month: Month, data: Version, user: Admin, db: WriteDB) -> Batch:
    """按当前实发、责任和克重复算，沿用核对依据一致的人工结论。"""
    return service.refresh(db, user, month, data.version)


@router.post("/{month}/lines/{line_id}/review", response_model=Batch)
def review(month: Month, line_id: int, data: ReviewRequest, user: Admin, db: WriteDB) -> Batch:
    """核实单笔金额、开票刊物、内部成本归属及处理说明。"""
    return service.review(db, user, month, line_id, data)


@router.post("/{month}/confirm", response_model=Batch)
def close(month: Month, data: ConfirmRequest, user: Admin, db: WriteDB) -> Batch:
    """锁内复核所有来源及责任扣减，按两刊分别关联或生成报社应付。"""
    return confirm(db, user, month, data)


def _download(filename: str, content: bytes) -> Response:
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


@router.get("/{month}/export")
def export(month: Month, filters: Annotated[Filters, Query()], db: Session = Depends(get_db)) -> Response:
    """导出全月汇总和所有符合筛选条件的脱敏明细。"""
    batch = query.require_batch(db, month)
    items = query.lines(db, batch, filters).order_by(ZtoBillLine.id)
    content = export_billing(query.summary(db, batch), query.display_rows(items))
    return _download(f"中通对账-{month}.xlsx", content)


@router.get("/{month}/files/{index}")
def download(month: Month, index: int, user: Admin, db: Session = Depends(get_db)) -> Response:
    """管理员下载当前版本的原始账单，读取时检查文件摘要。"""
    docs = query.documents(db, query.require_batch(db, month))
    if not 0 <= index < len(docs):
        raise HTTPException(404, "未找到该账单原件")
    return _download(docs[index].filename, service.read_document(docs[index]))
