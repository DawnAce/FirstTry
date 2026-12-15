"""经营报分库台账。业务流水随原始核销、实寄记录变更，人工流水只追加。"""

from collections.abc import Iterable
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, raiseload

from app.models import (
    Issue, ShippingDetail, ShippingDetailSourceType, ShippingFulfillmentAdjustment,
    ShippingPackage, ShippingPackageAllocation, User,
)
from app.models.issue_inventory import IssueInventoryMovement
from app.schemas.issue_inventory import (
    InventoryEntry, InventoryMovementIn, InventorySaved, IssueInventoryOut, WarehouseBalance,
)
from app.services.operation_log_service import record_operation
from app.services.shipping_plan import valid_shipping_plan_row


CONFLICT = "本期库存发生变化，请刷新台账并重新核对"


def _get_issue(db: Session, issue_id: int, *, lock: bool = False) -> Issue:
    query = db.query(Issue).filter(Issue.id == issue_id)
    if lock:
        query = query.populate_existing().with_for_update()
    issue = query.one_or_none()
    if issue is None:
        raise HTTPException(404, "刊期不存在")
    return issue


def _automatic_entries(db: Session, issue: Issue, *, lock: bool = False) -> list[InventoryEntry]:
    return _automatic_entries_by_issue(db, [issue], lock=lock)[issue.id]


def _automatic_entries_by_issue(
    db: Session, issues: list[Issue], *, lock: bool = False,
) -> dict[int, list[InventoryEntry]]:
    # 与运单核销共用有效计划，兼容历史上未绑定明细的转库凭证。
    issue_ids = {issue.issue_number: issue.id for issue in issues}
    adjustment = ShippingFulfillmentAdjustment
    transfers = db.query(adjustment).outerjoin(
        ShippingDetail, ShippingDetail.id == adjustment.shipping_detail_id,
    ).filter(
        adjustment.issue_id.in_(issue_ids.values()),
        adjustment.adjustment_type == "warehouse_stock_in",
        adjustment.quantity > 0,
        or_(adjustment.shipping_detail_id.is_(None), valid_shipping_plan_row()),
    )
    makeups = db.query(ShippingDetail).options(
        raiseload("*"),
        joinedload(ShippingDetail.packages).joinedload(ShippingPackage.allocations),
        joinedload(ShippingDetail.package_allocations).joinedload(ShippingPackageAllocation.package),
    ).filter(
        ShippingDetail.issue_number.in_(issue_ids),
        ShippingDetail.source_type == ShippingDetailSourceType.complaint_makeup,
    )
    if lock:
        # 盘点按当前读重算，避免沿用鉴权请求开启的 MySQL 旧快照。
        transfers = transfers.populate_existing().with_for_update()
        makeups = makeups.populate_existing().with_for_update()
    entries: dict[int, list[InventoryEntry]] = {issue.id: [] for issue in issues}
    for row in transfers:
        entries[row.issue_id].append(InventoryEntry(
            id=row.id, warehouse="zto", kind="transfer", quantity=row.quantity, delta=row.quantity,
            reason=row.reason, reference=f"转库核销 #{row.id}", created_at=row.created_at,
            shipping_detail_id=row.shipping_detail_id,
        ))
    for detail in makeups:
        quantity = detail.physical_shipped_quantity
        if quantity <= 0:
            continue
        shipped_at = max((package.shipped_at for package in detail.fulfillment_packages), default=None)
        entries[issue_ids[detail.issue_number]].append(InventoryEntry(
            id=detail.id, warehouse="zto", kind="makeup", quantity=quantity, delta=-quantity,
            reason=f"售后补发 · {detail.makeup_responsibility_label}", shipping_detail_id=detail.id,
            created_at=shipped_at or detail.shipped_at or detail.updated_at,
        ))
    return entries


def _balances(
    manual: Iterable[tuple[str, str, int, int]], automatic: list[InventoryEntry],
) -> list[WarehouseBalance]:
    rows = {"office": WarehouseBalance(warehouse="office"), "zto": WarehouseBalance(warehouse="zto")}
    for warehouse, kind, delta, version in manual:
        row = rows[warehouse]
        row.version = max(row.version, version)
        row.balance += delta
        if kind == "opening":
            row.opening = delta
        elif kind in ("receipt", "revise_receipt"):
            row.received += delta
        elif kind == "withdrawal":
            row.issued -= delta
        elif kind == "loss":
            row.lost -= delta
        elif kind == "stocktake":
            row.stocktaken = True
            row.adjustment += delta
    for entry in automatic:
        row = rows[entry.warehouse]
        row.balance += entry.delta
        if entry.kind == "transfer":
            row.transferred += entry.quantity
        else:
            row.makeup += entry.quantity
    return list(rows.values())


def inventory_summary(db: Session, issue: Issue) -> list[WarehouseBalance]:
    return inventory_summaries(db, [issue])[issue.id]


def inventory_summaries(db: Session, issues: list[Issue]) -> dict[int, list[WarehouseBalance]]:
    """发行工作台只读两库汇总，手工流水按类别在库内聚合。"""
    movement = IssueInventoryMovement
    manual: dict[int, list[tuple[str, str, int, int]]] = {issue.id: [] for issue in issues}
    totals = db.query(
        movement.issue_id, movement.warehouse, movement.kind, func.sum(movement.delta), func.max(movement.version),
    ).filter(movement.issue_id.in_(manual)).group_by(movement.issue_id, movement.warehouse, movement.kind)
    for issue_id, warehouse, kind, delta, version in totals:
        manual[issue_id].append((warehouse, kind, int(delta), version))
    automatic = _automatic_entries_by_issue(db, issues)
    return {issue_id: _balances(rows, automatic[issue_id]) for issue_id, rows in manual.items()}


def get_inventory(db: Session, issue_id: int) -> IssueInventoryOut:
    issue = _get_issue(db, issue_id)
    manual = db.query(IssueInventoryMovement, User.username).join(
        User, User.id == IssueInventoryMovement.created_by,
    ).filter(IssueInventoryMovement.issue_id == issue.id).all()
    entries = _automatic_entries(db, issue)
    balances = _balances(
        ((row.warehouse, row.kind, row.delta, row.version) for row, _ in manual), entries,
    )
    entries.extend(InventoryEntry(
        id=row.id, warehouse=row.warehouse, kind=row.kind, quantity=row.quantity, delta=row.delta,
        reference=row.reference, reason=row.reason, destination=row.destination, correction_of=row.correction_of,
        user_name=username, created_at=row.created_at,
    ) for row, username in manual)
    entries.sort(key=lambda entry: (entry.created_at or datetime.min, entry.id), reverse=True)
    return IssueInventoryOut(issue_number=issue.issue_number, balances=balances, entries=entries)


def _movement_delta(
    body: InventoryMovementIn, balance: WarehouseBalance, rows: list[IssueInventoryMovement],
) -> int:
    if body.version != balance.version or body.balance_before != balance.balance:
        raise HTTPException(409, CONFLICT)
    if body.kind == "opening" and (balance.opening is not None or balance.stocktaken):
        raise HTTPException(409, "已登记期初或盘点，请用盘点调整更正实存")
    if body.kind == "stocktake":
        return body.quantity - balance.balance
    if body.kind == "revise_receipt":
        original = next((row for row in rows if row.id == body.correction_of), None)
        if original is None or original.kind not in ("receipt", "revise_receipt"):
            raise HTTPException(409, "请选择本期该库房的印厂直入流水")
        if any(row.correction_of == original.id for row in rows):
            raise HTTPException(409, "这笔直入已更正，请选择最新流水")
        if body.quantity == original.quantity:
            raise HTTPException(422, "更正后的数量与原流水相同")
        return body.quantity - original.quantity
    if body.kind in ("loss", "withdrawal"):
        if body.quantity > balance.balance:
            raise HTTPException(409, "库存不足，请核对该库房期初、入库与实际库存")
        return -body.quantity
    return body.quantity


def record_movement(db: Session, issue_id: int, body: InventoryMovementIn, user: User) -> InventorySaved:
    """同一库房每个版本最多追加一笔，原样重试返回上次凭证编号。"""
    try:
        issue = _get_issue(db, issue_id, lock=True)
        rows = db.query(IssueInventoryMovement).filter(
            IssueInventoryMovement.issue_id == issue_id,
            IssueInventoryMovement.warehouse == body.warehouse,
        ).populate_existing().with_for_update().all()
        fields = body.model_dump(exclude={"version"})
        for row in rows:
            if row.version == body.version + 1:
                if row.created_by == user.id and all(getattr(row, key) == value for key, value in fields.items()):
                    result = InventorySaved(id=row.id)
                    db.rollback()
                    return result
                raise HTTPException(409, CONFLICT)
            if body.reference and row.reference == body.reference:
                raise HTTPException(409, "本期该库房已使用该凭据编号，请核对库存流水")
        automatic = _automatic_entries(db, issue, lock=True) if body.warehouse == "zto" else []
        balances = _balances(((row.warehouse, row.kind, row.delta, row.version) for row in rows), automatic)
        balance = next(row for row in balances if row.warehouse == body.warehouse)
        delta = _movement_delta(body, balance, rows)
        movement = IssueInventoryMovement(
            **fields, version=body.version + 1, issue_id=issue_id, delta=delta, created_by=user.id,
        )
        db.add(movement)
        db.flush()
        record_operation(
            db, user=user, table_name=IssueInventoryMovement.__tablename__, record_id=movement.id,
            action="record_issue_inventory", issue_number=issue.issue_number,
            changes={**fields, "delta": delta, "balance_after": balance.balance + delta},
        )
        result = InventorySaved(id=movement.id)
        db.commit()
        return result
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "库存版本或凭据编号冲突，请刷新台账并核对") from exc
    except Exception:
        db.rollback()
        raise
