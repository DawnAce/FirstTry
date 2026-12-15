"""以报数、实际交付凭证及有效中通明细核对单期去向。"""
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, load_only, raiseload

from app.models import (
    CirculationRecord, Issue, IssueStatus, ReportEntry, ShippingDeferral, ShippingDetail,
    ShippingFulfillmentAdjustment, ShippingPackage, ShippingPackageAllocation, User,
)
from app.schemas.channel_delivery import ChannelDeliveryRow
from app.schemas.circulation import CirculationInput, CirculationItem, CirculationOut, ReportLine, SceneTotal
from app.schemas.issue_inventory import WarehouseBalance
from app.services.channel_delivery_service import _load_issues as load_channel_issues
from app.services.channel_demand_service import demand_groups_by_issue, digest
from app.services.circulation_classification import (
    Classification, PostalBreakdown, classify_report, classify_shipping, postal_breakdowns,
)
from app.services.issue_inventory_service import inventory_summaries
from app.services.issue_service import PRINT_TOTAL_EXCLUDED_SUBS
from app.services.operation_log_service import record_operation
from app.services.report_destination_service import DESTINATION_ZTO, resolve_report_destination
from app.services.shipping_plan import valid_shipping_plan_row


SCENES = {
    "postal": ("付费发行", "北京邮发订阅"),
    "retail": ("付费发行", "报零及广州零售"),
    "chengdu": ("付费发行", "成都杂志铺订阅"),
    "subscription": ("付费发行", "普通订阅及单期"),
    "institution": ("付费发行", "企业及机构订阅"),
    "regulatory": ("免费发行", "监管缴送"),
    "government": ("免费发行", "单位赠阅"),
    "relationship": ("免费发行", "客情赠阅"),
    "marketing": ("免费发行", "营销赠阅"),
    "promotion": ("免费发行", "促销赠期"),
    "postal_gift": ("免费发行", "退订赠阅"),
    "station": ("内部使用", "记者站用报"),
    "department": ("内部使用", "部门自用"),
    "event": ("免费发行", "活动赠阅"),
    "inventory": ("库存留存", "库房留存"),
    "makeup": ("单列补发", "库存及渠道补发"),
    "pending": ("待核对", "用途待核对"),
}


def _channel_entry(entry: ReportEntry) -> bool:
    return entry.category in {"postal", "retail", "guangzhou", "chengdu"} or (
        entry.category == "other" and entry.sub_category in {"杂志铺", "成都杂志铺"}
    )


def _report_lines(
    issue: Issue, entries: list[ReportEntry], groups: dict,
    records: dict[str, CirculationRecord], operators: dict[int, str],
) -> list[ReportLine]:
    """有渠道需求的分项取需求原数，未采用时也能和印数对比。"""
    values = {(e.category, e.sub_category): e for e in entries}
    lines = []
    for category, sub in sorted(values.keys() | groups.keys()):
        if sub in PRINT_TOTAL_EXCLUDED_SUBS:
            continue
        entry = values.get((category, sub))
        sources = groups.get((category, sub), [])
        reported = (entry.value or 0) if entry else 0
        demand = reported
        source = "报数分项"
        review = None
        if sources:
            source = "、".join(f"需求 #{s['demand_id']}" for s in sources)
            demand = None if any(s.get("review_status") == "pending" for s in sources) else sum(
                s["quantity"] or 0 for s in sources
            )
        elif entry and not _channel_entry(entry):
            review = CirculationItem(
                key=f"demand:{entry.id}", title=f"{sub} · 核对需求", planned=reported,
                basis="按原始申请核对需求份数，印数以已确认报数为准", action="demand",
            )
            _apply_record(issue.id, review, records, operators)
            if review.quantity is not None:
                demand = review.quantity
                source = "原始申请"
        lines.append(ReportLine(
            key=f"{category}/{sub}", title=sub, source=source, demand=demand, reported=reported, review=review,
            destination=resolve_report_destination(category, sub, entry.destination if entry else None),
        ))
    return lines


def _postal_row(rows: list[ChannelDeliveryRow], postal: PostalBreakdown) -> CirculationItem:
    """邮局投递段仅拆分邮发实际交付，外埠/本市两份凭证合并后再算一次。"""
    delivered = [r.delivered_quantity for r in rows if r.delivered_quantity is not None]
    actual = sum(delivered) if delivered else None
    row = CirculationItem(
        key="postal", title="北京邮发", planned=sum(r.planned_quantity or 0 for r in rows),
        quantity=actual, basis=f"台账应投 {postal.expected} 份，按邮发交付凭证拆分",
    )
    if not actual:
        return row
    row.action = "classify"
    row.excluded = min(postal.excluded, actual)
    if actual < postal.expected and (postal.excluded or set(postal.scenes) - {"postal"}):
        row.allocations = {"pending": actual - row.excluded}
        row.basis += "，交付不足以匹配各投递段，请核对"
    else:
        row.allocations = dict(postal.scenes)
        row.allocations["postal"] = actual - row.excluded - sum(
            count for scene, count in postal.scenes.items() if scene != "postal"
        )
    if row.excluded == actual:
        row.action = None
    return row


def _channel_rows(channels: list[ChannelDeliveryRow], postal: PostalBreakdown) -> list[CirculationItem]:
    rows = []
    postal_rows = [r for r in channels if r.category == "postal"]
    if postal_rows or postal.expected:
        rows.append(_postal_row(postal_rows, postal))
    for channel in channels:
        if channel.category == "postal":
            continue
        classification = classify_report(channel.category, channel.sub_category)
        quantity = channel.delivered_quantity
        ids = "、".join(f"#{i}" for i in channel.shipping_detail_ids)
        basis = f"关联中通明细 {ids}" if ids else "渠道交付凭证"
        if channel.errors:
            basis = "；".join(channel.errors)
        rows.append(CirculationItem(
            key=f"channel:{channel.row_key}", title=f"{channel.display_name} · {channel.sub_category}",
            demand_id=channel.demand_id, planned=channel.planned_quantity, quantity=quantity, basis=basis,
            allocations={classification.scene: quantity} if quantity else {},
            action="classify" if quantity and classification.scene == "pending" else None,
        ))
    return rows


def _shipping_rows(details: list[ShippingDetail], classes: dict[int, Classification]) -> list[CirculationItem]:
    rows = []
    for detail in details:
        classification = classes[detail.id]
        actual = detail.physical_shipped_quantity
        excluded = actual if classification.excluded else 0
        basis = classification.basis
        if detail.no_shipment_quantity:
            basis += f" · 停发 {detail.no_shipment_quantity} 份"
        if detail.deferred_quantity:
            basis += f" · 待合寄 {detail.deferred_quantity} 份"
        if detail.warehouse_stock_in_quantity:
            basis += f" · 已转库 {detail.warehouse_stock_in_quantity} 份"
        rows.append(CirculationItem(
            key=f"shipping:{detail.id}", title=f"中通 #{detail.id} · {detail.channel}",
            order_id=detail.order_id, planned=detail.quantity, quantity=actual, excluded=excluded, basis=basis,
            allocations={classification.scene: actual} if actual and not excluded else {},
            action="classify" if actual and not excluded and classification.scene != "makeup" else None,
        ))
    return rows


def _direct_rows(entries: list[ReportEntry]) -> list[CirculationItem]:
    rows = []
    for entry in entries:
        if _channel_entry(entry):
            continue
        destination = resolve_report_destination(entry.category, entry.sub_category, entry.destination)
        if destination == DESTINATION_ZTO or not entry.value:
            continue
        rows.append(CirculationItem(
            key=f"direct:{entry.id}", title=f"{destination} · {entry.sub_category}",
            basis=classify_report(entry.category, entry.sub_category).basis, planned=entry.value,
            action="deliver",
        ))
    return rows


def _latest_records(db: Session, issue_ids: list[int]) -> dict[int, dict[str, CirculationRecord]]:
    latest = db.query(func.max(CirculationRecord.id)).filter(
        CirculationRecord.issue_id.in_(issue_ids),
    ).group_by(CirculationRecord.issue_id, CirculationRecord.source_key)
    records: dict[int, dict[str, CirculationRecord]] = {issue_id: {} for issue_id in issue_ids}
    for record in db.query(CirculationRecord).filter(CirculationRecord.id.in_(latest)):
        records[record.issue_id][record.source_key] = record
    return records


def _apply_record(
    issue_id: int, row: CirculationItem, records: dict[str, CirculationRecord], operators: dict[int, str],
) -> None:
    """只对相同来源和数量沿用人工结论。来源变动保留原凭证，重新提示核对。"""
    record = records.get(row.key)
    fingerprint = _source_fingerprint(issue_id, row)
    row.token = digest([fingerprint, record.version if record else 0])
    if not record:
        return
    row.reason = record.reason
    row.operator = operators.get(record.created_by)
    row.recorded_at = record.created_at
    if record.fingerprint != fingerprint:
        row.stale = True
        return
    if row.action in ("print", "deliver", "demand"):
        row.quantity = record.quantity
    if record.allocations:
        row.allocations = record.allocations


def _source_fingerprint(issue_id: int, row: CirculationItem) -> str:
    return digest([issue_id, row.model_dump(exclude={"token"})])


@dataclass
class CirculationProjection:
    summary: CirculationOut
    channels: list[ChannelDeliveryRow]
    details: list[ShippingDetail]


def _shipping_details(db: Session, numbers: list[int]) -> list[ShippingDetail]:
    """只读取分类和实寄核销需要的字段，避免按明细加载运单附件。"""
    return db.query(ShippingDetail).options(
        raiseload("*"),
        load_only(
            ShippingDetail.issue_number, ShippingDetail.channel, ShippingDetail.sub_channel,
            ShippingDetail.name, ShippingDetail.company, ShippingDetail.notes, ShippingDetail.quantity,
            ShippingDetail.order_id, ShippingDetail.order_item_id, ShippingDetail.fulfillment_target_id,
            ShippingDetail.source_type, ShippingDetail.complaint_makeup_item_id, ShippingDetail.shipping_requirement,
            ShippingDetail.shipped_at, ShippingDetail.shipped_quantity,
        ),
        joinedload(ShippingDetail.packages).load_only(ShippingPackage.quantity)
        .joinedload(ShippingPackage.allocations).load_only(ShippingPackageAllocation.id),
        joinedload(ShippingDetail.package_allocations).load_only(ShippingPackageAllocation.quantity),
        joinedload(ShippingDetail.fulfillment_adjustments).load_only(
            ShippingFulfillmentAdjustment.adjustment_type, ShippingFulfillmentAdjustment.quantity,
        ),
        joinedload(ShippingDetail.deferrals).load_only(ShippingDeferral.status, ShippingDeferral.quantity),
    ).filter(
        ShippingDetail.issue_number.in_(numbers), valid_shipping_plan_row(),
    ).order_by(ShippingDetail.id).all()


def iter_circulation(
    db: Session, issues: list[Issue], *, records: dict[int, dict[str, CirculationRecord]] | None = None,
) -> Iterator[CirculationProjection]:
    """按范围一次取齐各类凭证，逐期复用工作台的计算和人工更正，不累计保存全年工作台。"""
    if not issues:
        return
    numbers = [issue.issue_number for issue in issues]
    if records is None:
        records = _latest_records(db, [issue.id for issue in issues])
    users = {r.created_by for items in records.values() for r in items.values()}
    operators = dict(db.query(User.id, User.username).filter(User.id.in_(users)).all()) if users else {}
    groups = demand_groups_by_issue(db, numbers)
    details = _shipping_details(db, numbers)
    by_number: dict[int, list[ShippingDetail]] = defaultdict(list)
    for detail in details:
        by_number[detail.issue_number].append(detail)
    channels = load_channel_issues(db, issues, shipping_details=details, lock=False)
    classes = classify_shipping(db, details, issues=issues)
    postal = postal_breakdowns(db, issues)
    balances = inventory_summaries(db, issues)
    for issue in issues:
        number = issue.issue_number
        state = channels[issue.id]
        entries = [entry for entry in state.entries if entry.sub_category not in PRINT_TOTAL_EXCLUDED_SUBS]
        if issue.status != IssueStatus.draft:
            groups[number].update(state.snapshots)
        summary = _build(
            issue, records[issue.id], operators, entries, groups[number], state.rows,
            by_number[number], classes, postal[number], balances[issue.id],
        )
        yield CirculationProjection(summary, state.rows, by_number[number])


def _build(
    issue: Issue, records: dict[str, CirculationRecord], operators: dict[int, str],
    entries: list[ReportEntry], groups: dict, channels: list[ChannelDeliveryRow],
    details: list[ShippingDetail], classes: dict[int, Classification], postal: PostalBreakdown,
    balances: list[WarehouseBalance],
) -> CirculationOut:
    report_lines = _report_lines(issue, entries, groups, records, operators)
    reported = sum(line.reported for line in report_lines)
    linked = {i for channel in channels for i in channel.shipping_detail_ids}
    rows = _channel_rows(channels, postal)
    rows.extend(_direct_rows(entries))
    rows.extend(_shipping_rows([detail for detail in details if detail.id not in linked], classes))
    printing = CirculationItem(key="print", title="印厂实印", planned=reported, basis="印厂实印凭证", action="print")
    for row in chain([printing], rows):
        _apply_record(issue.id, row, records, operators)

    # 实物去向用已寄/已交付和印厂直接入库。领用、盘点、往期补发不再消耗当期印数。
    planned = sum(row.planned or 0 for row in rows)
    delivered = sum(row.quantity or 0 for row in rows)
    stored = sum(b.transferred + b.received for b in balances)
    unaccounted = printing.quantity - delivered - stored if printing.quantity is not None else None
    supplement_shipped = sum(r.supplement_shipped_quantity for r in channels)
    counts = Counter({"inventory": stored, "makeup": supplement_shipped + sum(b.makeup for b in balances)})
    for row in rows:
        counts.update(row.allocations)
    retail = [row for row in channels if row.is_retail]
    gross = counts["retail"]
    returned = sum(row.return_quantity for row in retail)
    quantities = [row.settlement_quantity for row in channels if row.settlement_quantity is not None]
    demand = None if any(line.demand is None for line in report_lines) else sum(
        line.demand or 0 for line in report_lines
    )
    reconciliation = CirculationItem(
        key="difference", title="本期差异说明", planned=planned, quantity=delivered, action="explain",
        basis=f"需求 {demand if demand is not None else '待核对'} · 报数 {reported} · "
              f"实印 {printing.quantity if printing.quantity is not None else '待登记'} · 直接入库 {stored} · "
              f"渠道已知结算 {sum(quantities) if quantities else '待核对'}",
    )
    _apply_record(issue.id, reconciliation, records, operators)
    return CirculationOut(
        issue_id=issue.id, issue_number=issue.issue_number, publish_date=issue.publish_date,
        draft=issue.status == IssueStatus.draft, demand=demand, reported=reported, printing=printing,
        planned=planned, delivered=delivered, unaccounted=unaccounted,
        settlement=sum(quantities) if quantities else None,
        unsettled_rows=sum(r.settlement_quantity is None and bool(r.quantity) for r in channels),
        zto_reported=sum(r.reported for r in report_lines if r.destination == DESTINATION_ZTO),
        zto_planned=sum(d.quantity for d in details),
        zto_shipped=sum(d.physical_shipped_quantity for d in details),
        stopped=sum(d.no_shipment_quantity for d in details), deferred=sum(d.deferred_quantity for d in details),
        postal_expected=postal.expected, postal_delivered=next((r.quantity for r in rows if r.key == "postal"), None),
        retail_delivered=gross, retail_returns=returned, retail_sales=gross - returned,
        return_rate=round(returned * 100 / gross, 2) if gross else None,
        supplement=sum(r.supplement_quantity for r in channels), supplement_shipped=supplement_shipped,
        channel_alerts=sum(bool(r.errors) or (bool(r.quantity) and r.delivered_quantity is None)
                           or r.supplement_quantity > r.supplement_shipped_quantity for r in channels),
        totals=[SceneTotal(scene=k, label=label, group=group, quantity=counts[k]) for k, (group, label) in SCENES.items()],
        rows=rows, balances=balances, report_lines=report_lines, reconciliation=reconciliation,
    )


def get_circulation(db: Session, issue_id: int) -> CirculationOut:
    issue = db.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(404, "刊期不存在")
    return next(iter_circulation(db, [issue])).summary


def _validate(row: CirculationItem, data: CirculationInput) -> None:
    if row.action is None:
        raise HTTPException(409, "请从对应的渠道交付或运单凭证办理")
    if (row.action in ("deliver", "print", "demand")) != (data.quantity is not None):
        raise HTTPException(422, "需求、实印和直接交付须填写凭证数量，其他数量由业务记录确定")
    if row.action in ("deliver", "classify"):
        actual = data.quantity if row.action == "deliver" else row.quantity
        if set(data.allocations) - (SCENES.keys() - {"pending", "makeup"}):
            raise HTTPException(422, "请选择有效发行类别，补发需从原业务登记")
        if sum(data.allocations.values()) != (actual or 0) - row.excluded:
            raise HTTPException(422, "分类份数合计须等于实际交付减去已排除份数")
    elif data.allocations:
        raise HTTPException(422, "该核对项目不接受发行分类")


def record_circulation(db: Session, issue_id: int, data: CirculationInput, user: User) -> int:
    try:
        issue = db.query(Issue).filter(Issue.id == issue_id).with_for_update().populate_existing().first()
        if not issue:
            raise HTTPException(404, "刊期不存在")
        if issue.status == IssueStatus.draft:
            raise HTTPException(409, "请先确认本期报数")
        records = _latest_records(db, [issue_id])
        # 从原始数据重算，令牌同时覆盖凭证版本和本次核对的实际去向。
        previous = records[issue_id].pop(data.key, None)
        summary = next(iter_circulation(db, [issue], records=records)).summary
        demands = (line.review for line in summary.report_lines if line.review)
        sources = chain([summary.printing, summary.reconciliation], summary.rows, demands)
        row = next((r for r in sources if r.key == data.key), None)
        if not row:
            raise HTTPException(409, "原始记录已变化，请刷新核对")
        fingerprint = _source_fingerprint(issue.id, row)
        version = previous.version if previous else 0
        if data.token != digest([fingerprint, version]):
            if (previous and previous.fingerprint == fingerprint and data.token == digest([fingerprint, version - 1])
                    and (previous.reason, previous.quantity, previous.allocations)
                    == (data.reason, data.quantity, data.allocations)):
                return previous.id
            raise HTTPException(409, "原始凭证或核对结果已变化，请刷新后重新核对")
        _validate(row, data)
        record = CirculationRecord(
            issue_id=issue_id, source_key=data.key, version=version + 1, fingerprint=fingerprint,
            quantity=data.quantity, allocations=data.allocations, reason=data.reason, created_by=user.id,
        )
        db.add(record)
        db.flush()
        record_operation(
            db, table_name=record.__tablename__, record_id=record.id, record_name=row.title[:200],
            user=user, action="record_circulation", issue_number=issue.issue_number,
            changes={"source": row.key, "basis": row.basis, "planned": row.planned,
                     "before": {"quantity": previous.quantity if previous else row.quantity,
                                "allocations": previous.allocations if previous else row.allocations},
                     "after": data.model_dump(exclude={"token"}), "version": version + 1},
        )
        result = record.id
        db.commit()
        return result
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "已有其他核对记录，请刷新后重试") from exc
    except Exception:
        db.rollback()
        raise
