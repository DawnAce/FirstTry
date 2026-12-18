"""邮局订报数据生成模块 REST API（挂 ``/api/subscription``）。

登录用户可查阅批次；下载含收件信息的产物及写操作要求 ``require_admin``。
接口能力边界照文档 §11。关键动作写 operation_log。
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import (
    SubscriptionGenerationRun,
    SubscriptionOutputArtifact,
    User,
)
from app.schemas.subscription import (
    ActivateOut,
    ArtifactOut,
    BatchCreateIn,
    BatchDetailOut,
    BatchOut,
    BatchDeliveryUnitsOut,
    BatchDeliveryUnitsUpdateIn,
    BatchDeliveryUnitsUpdateOut,
    GenerationRunOut,
    ImportStatusOut,
    ImportVersionOut,
    RecordOut,
    ValidationIssueOut,
)
from app.services import attachment_service
from app.services import subscription_generation_service as gen_svc
from app.services import subscription_import_service as import_svc
from app.services import subscription_service as batch_svc
from app.services import subscription_distribution_service as distribution_svc
from app.services.subscription_postal_sync_service import check_postal_export
from app.services.operation_log_service import record_operation
from app.upload import read_upload

router = APIRouter(prefix="/api/subscription", tags=["subscription"])
MAX_FILES_PER_SOURCE = 20


def _log(db: Session, *, table: str, record_id: int, action: str, user: User, name: Optional[str] = None):
    record_operation(db, table_name=table, record_id=record_id, action=action, user=user, record_name=name)
    db.commit()


# --- 批次 --------------------------------------------------------------------

@router.post("/batches", response_model=BatchOut, status_code=201)
def create_batch(body: BatchCreateIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    batch = batch_svc.create_batch(db, body.model_dump(), operator_id=getattr(user, "id", None))
    _log(db, table="subscription_batches", record_id=batch.id, action="create", user=user,
         name=f"{batch.year}年{batch.start_month}月订报批次")
    return batch


@router.get("/batches", response_model=List[BatchOut])
def list_batches(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return batch_svc.list_batches(db)


@router.get("/batches/{batch_id}", response_model=BatchDetailOut)
def get_batch(batch_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return batch_svc.get_batch(db, batch_id)


@router.get("/batches/{batch_id}/distribution-units", response_model=BatchDeliveryUnitsOut)
def list_distribution_units(
    batch_id: int, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db), _user: User = Depends(get_current_user),
):
    """当前有效批次的投递单位：分页明细、全批次汇总及冲突校验快照。"""
    return distribution_svc.list_distribution_units(db, batch_id, page=page, page_size=page_size)


@router.put("/batches/{batch_id}/distribution-units", response_model=BatchDeliveryUnitsUpdateOut)
def update_distribution_units(
    batch_id: int, body: BatchDeliveryUnitsUpdateIn,
    db: Session = Depends(get_db), user: User = Depends(require_admin),
):
    """确认调整当前批次投递单位；支持全批次/逐条覆盖、冲突检测、重试及原子审计。"""
    return distribution_svc.update_distribution_units(db, batch_id, body, user=user)


# --- 导入版本 ----------------------------------------------------------------

@router.post("/batches/{batch_id}/imports", response_model=ImportVersionOut)
async def create_import(
    batch_id: int,
    file_a: Optional[List[UploadFile]] = File(None, description="来源A 订阅明细（可多份）"),
    file_b: Optional[List[UploadFile]] = File(None, description="来源B 读者统计（可多份）"),
    reason: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """至少上传一种来源，1 月读者统计含跨年权益，校验结果包含逐月份数及拟报订期。"""
    batch = batch_svc.get_batch(db, batch_id)
    files_a, files_b = file_a or [], file_b or []
    if not files_a and not files_b:
        raise HTTPException(status_code=400, detail="至少上传一份订阅明细或读者统计表")
    if len(files_a) > MAX_FILES_PER_SOURCE or len(files_b) > MAX_FILES_PER_SOURCE:
        raise HTTPException(status_code=400, detail=f"每个来源最多上传 {MAX_FILES_PER_SOURCE} 个文件")

    files = []
    for upload in files_a:
        files.append(("A", upload.filename, await read_upload(upload, label="来源A文件")))
    for upload in files_b:
        files.append(("B", upload.filename, await read_upload(upload, label="来源B文件")))
    version = import_svc.create_version(db, batch, files, reason=reason, operator_id=getattr(user, "id", None))
    _log(db, table="subscription_import_versions", record_id=version.id, action="create", user=user,
         name=f"批次{batch_id} V{version.version_no}")
    return version


@router.get("/imports/{version_id}", response_model=ImportStatusOut)
def get_import(version_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    version = batch_svc.get_version(db, version_id)
    counts = batch_svc.issue_counts(version)
    return ImportStatusOut(
        version=version, issue_counts=counts,
        can_activate=(counts["block"] == 0 and version.status.value in ("validation_passed", "active")),
    )


@router.get("/imports/{version_id}/issues", response_model=List[ValidationIssueOut])
def get_import_issues(version_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    version = batch_svc.get_version(db, version_id)
    return sorted(version.issues, key=lambda i: (i.level.value, i.row_no or 0))


@router.get("/imports/{version_id}/records", response_model=List[RecordOut])
def get_import_records(version_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    """该版本解析出的全部明细（只读预览）。"""
    version = batch_svc.get_version(db, version_id)
    return sorted(version.records, key=lambda r: r.id)


@router.post("/imports/{version_id}/activate", response_model=ActivateOut)
def activate_import(
    version_id: int, confirm_terms: bool = Query(False, description="已核对分订、长期及既有投递"),
    db: Session = Depends(get_db), user: User = Depends(require_admin),
):
    """明确确认存在分订、无截止日或已登记投递的版本，再原子同步该批次。"""
    summary = batch_svc.get_version(db, version_id).summary_json or {}
    if (summary.get("review_notes") or summary.get("existing_deliveries") or summary.get("renewals")) and not confirm_terms:
        raise HTTPException(409, "请先核对分订、长期投递及已登记的邮局投递段，再确认设为有效")
    version = batch_svc.activate_version(db, version_id, operator_id=user.id, commit=False)
    sync = getattr(
        version,
        "postal_sync",
        {"created": 0, "updated": 0, "archived": 0, "replaced": 0, "skipped_sent": 0},
    )
    _log(db, table="subscription_import_versions", record_id=version.id, action="update", user=user,
         name=(
             f"设为有效 V{version.version_no} · 名册新增 {sync.get('created', 0)} / "
             f"更新 {sync.get('updated', 0)} / 归档 {sync.get('archived', 0)} / "
             f"沿用 {sync.get('existing', 0)} / 续投 {sync.get('renewed', 0)} / 订期确认 {confirm_terms}"
         ))
    return ActivateOut(version=version, postal_sync=sync)


# --- 生成 --------------------------------------------------------------------

@router.post("/batches/{batch_id}/generate", response_model=GenerationRunOut)
def generate(batch_id: int, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """按当前版本整批生成，同批投递已截断或停投时返回核对提示。"""
    batch = batch_svc.get_batch(db, batch_id)
    run = gen_svc.generate(db, batch, operator_id=getattr(user, "id", None))
    _log(db, table="subscription_generation_runs", record_id=run.id, action="create", user=user,
         name=f"批次{batch_id} 生成")
    return run


@router.get("/generation-runs/{run_id}", response_model=GenerationRunOut)
def get_run(run_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    run = db.query(SubscriptionGenerationRun).filter(SubscriptionGenerationRun.id == run_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail=f"生成任务 {run_id} 不存在")
    return run


@router.get("/batches/{batch_id}/artifacts", response_model=List[ArtifactOut])
def list_artifacts(batch_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return (
        db.query(SubscriptionOutputArtifact)
        .filter(SubscriptionOutputArtifact.batch_id == batch_id)
        .order_by(SubscriptionOutputArtifact.is_historical, SubscriptionOutputArtifact.id.desc())
        .all()
    )


@router.get("/artifacts/{artifact_id}/download")
def download_artifact(artifact_id: int, db: Session = Depends(get_db), _user: User = Depends(require_admin)):
    """管理员下载投递文件。当前产物复核生成后的停投，历史版本仍可追溯。"""
    art = db.query(SubscriptionOutputArtifact).filter(SubscriptionOutputArtifact.id == artifact_id).first()
    if art is None:
        raise HTTPException(status_code=404, detail="产物不存在")
    if not art.is_historical:
        batch = batch_svc.get_batch(db, art.batch_id)
        if batch.active_version_id != art.version_id:
            raise HTTPException(409, "订报名单已换版，请按当前有效版本重新生成文件后下载。")
        version = batch_svc.get_version(db, art.version_id)
        check_postal_export(db, batch, version.records)
    try:
        path = attachment_service.resolve_path(art.stored_path)
    except ValueError:
        raise HTTPException(status_code=400, detail="非法的产物路径")
    if not path.exists():
        raise HTTPException(status_code=404, detail="产物文件已丢失")
    return FileResponse(path, filename=art.filename)
