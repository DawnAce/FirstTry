"""单期渠道采用、排发、交付、实物退报和出刊后数量调整。"""
from collections import defaultdict
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Query, Session

from app.models import (
    ChannelDemand, ChannelDemandAdoption, Issue, IssueStatus, ReportEntry, ReportSourceItem,
    ShippingDetail, ShippingDetailSourceType, User,
)
from app.models.channel_delivery import ChannelDeliveryEvent
from app.schemas.channel_delivery import (
    ChannelDeliveryOut, ChannelDeliveryRow, DeliveryApply, DeliveryCandidate, DeliveryEventOut,
    DeliveryPreview, DeliveryRequest, DeliveryResult,
)
from app.services.channel_demand_service import digest
from app.services.issue_service import PRINT_TOTAL_EXCLUDED_SUBS
from app.services.operation_log_service import record_operation
from app.services.report_destination_service import DESTINATION_ZTO, resolve_report_destination
from app.services.report_source_ocr import CHANNEL_LABELS
from app.services.report_source_service import _adjustment_deltas
from app.services.shipping_plan import valid_shipping_plan_row

ADJUSTMENTS = ("billable_addition", "replacement", "reduction")
CHENGDU_ITEMS = {"杂志铺", "成都杂志铺"}


def _current(query: Query, lock: bool) -> Query:
    return query.with_for_update().populate_existing() if lock else query


def _issue(db: Session, issue_id: int, *, lock: bool = False) -> Issue:
    issue = _current(db.query(Issue).filter_by(id=issue_id), lock).first()
    if issue is None:
        raise HTTPException(404, "刊期不存在")
    return issue


def _key(category: str, sub_category: str, line_id: int | None) -> str:
    return f"{category}/{sub_category}/{line_id or 0}"


def _is_candidate(detail: ShippingDetail) -> bool:
    return (
        detail.source_type in (ShippingDetailSourceType.manual, ShippingDetailSourceType.historical_import)
        and not detail.order_id and not detail.order_item_id and not detail.fulfillment_target_id
        and not detail.complaint_makeup_item_id and not detail.is_mafei_warehouse_retention
        and detail.channel.strip() not in {"库房留存", "报社留存"} and not detail.warehouse_stock_in_quantity
    )


def _shipping_evidence(detail: ShippingDetail) -> str:
    """实寄总数相同时也核对运单、合寄分摊、停发和收件信息是否已更正。"""
    return digest([
        detail.id, detail.quantity, detail.status, detail.shipping_requirement,
        detail.physical_shipped_quantity, detail.shipped_at, detail.shipped_quantity, detail.tracking_no,
        detail.actual_name, detail.actual_address, detail.actual_phone, detail.actual_adjusted_at,
        [(p.id, p.tracking_no, p.shipped_at, p.quantity) for p in detail.packages],
        [(a.id, a.shipping_package_id, a.quantity) for a in detail.package_allocations],
        [(a.id, a.adjustment_type, a.quantity, a.reason) for a in detail.fulfillment_adjustments],
        [(d.id, d.quantity, d.status, d.fulfilled_package_id) for d in detail.deferrals],
    ])


@dataclass
class _CombinedLink:
    owner_id: int
    detail_id: int | None
    quantity: int
    voided: bool


def _combined_links(events: list[ChannelDeliveryEvent]) -> dict[int, _CombinedLink]:
    """广州两项共一条发货。主记录持有唯一明细编号，另一项只指向主记录。"""
    by_id = {e.id: e for e in events}
    voided = {e.related_id for e in events if e.action == "void"}
    groups = {}
    for part in events:
        if part.action == "link" and part.related_id:
            owner = by_id[part.related_id]
            groups[owner.id] = groups[part.id] = _CombinedLink(
                owner.id, owner.shipping_detail_id, owner.quantity + part.quantity,
                owner.id in voided or part.id in voided,
            )
    return groups


def _fully_shipped(detail: ShippingDetail, quantity: int) -> bool:
    return (detail.quantity == detail.physical_shipped_quantity == quantity
            and not detail.fulfillment_adjustment_quantity and not detail.deferred_quantity)


def _apply_events(
    row: ChannelDeliveryRow, events: list[ChannelDeliveryEvent],
    details: dict[int, ShippingDetail], sources: list[ReportSourceItem],
    combined: dict[int, _CombinedLink],
) -> None:
    """仅凭证产生渠道实交，中通只计有效明细的实寄。历史调整直接读取原件。"""
    row.source_item_ids = [s.id for s in sources]
    adjustments = [s for s in sources if s.item_kind == "adjustment"]
    delta = sum(s.settlement_delta for s in adjustments)
    row.supplement_quantity = sum(s.shipping_delta for s in adjustments)
    row.supplement_shipped_quantity = sum(s.shipped_quantity for s in adjustments)
    voided = {e.related_id for e in events if e.action == "void"}
    sent: dict[int, int] = defaultdict(int)
    for event in events:
        item = DeliveryEventOut.model_validate(event)
        row.events.append(item)
        group = combined.get(item.id)
        item.voided = group.voided if group else item.id in voided
        if group:
            item.combined_id = group.owner_id
            item.shipping_detail_id = group.detail_id
        if item.voided or item.action == "void":
            continue
        if item.action in ("link", "dispatch"):
            detail = details.get(item.shipping_detail_id)
            if detail is None or not _is_candidate(detail):
                row.errors.append(f"关联记录 #{item.id} 对应的中通明细已失效，请撤销关联后重新核对")
                continue
            if group:
                if not _fully_shipped(detail, group.quantity):
                    # 保留整条中通实寄进入未关联统计，避免部分寄出时猜测两个分项。
                    row.errors.append(f"合并明细 #{detail.id} 已非完整实寄，两项均待核对，请复核运单或撤销关联")
                    continue
                row.shipping_detail_ids.append(detail.id)
                row.planned_quantity = row.delivered_quantity = item.quantity
                continue
            row.shipping_detail_ids.append(detail.id)
            row.planned_quantity = (row.planned_quantity or 0) + detail.quantity
            row.delivered_quantity = (row.delivered_quantity or 0) + detail.physical_shipped_quantity
            if detail.quantity != item.quantity:
                row.errors.append(f"明细 #{detail.id} 的计划已从 {item.quantity} 变为 {detail.quantity} 份")
        elif item.action == "deliver":
            row.delivered_quantity = (row.delivered_quantity or 0) + item.quantity
        elif item.action == "return":
            row.return_quantity += item.quantity
        elif item.action == "settlement":
            row.settlement_quantity = item.quantity
        elif item.action == "supplement":
            row.supplement_shipped_quantity += item.quantity
            sent[item.related_id] += item.quantity
        elif item.action in ADJUSTMENTS:
            settlement, supplement = _adjustment_deltas(item.action, item.quantity)
            delta += settlement
            row.supplement_quantity += supplement
            item.pending = supplement
    for item in row.events:
        item.pending -= sent[item.id]
    if row.category == "chengdu":
        row.settlement_quantity = row.quantity + delta
    elif row.is_retail and (row.delivered_quantity is not None or row.return_quantity):
        row.settlement_quantity = (row.delivered_quantity or 0) - row.return_quantity


@dataclass
class _State:
    rows: list[ChannelDeliveryRow]
    demands: dict[int, ChannelDemand]
    candidates: dict[int, ShippingDetail]
    zto_gap: int
    entries: list[ReportEntry]
    snapshots: dict


def _load(
    db: Session, issue: Issue, *, lock: bool = False,
    shipping_details: list[ShippingDetail] | None = None,
) -> _State:
    return _load_issues(db, [issue], lock=lock, shipping_details=shipping_details)[issue.id]


def _load_issues(
    db: Session, issues: list[Issue], *, lock: bool, shipping_details: list[ShippingDetail] | None = None,
    linked_only: bool = False,
) -> dict[int, _State]:
    """按期批量查凭证与交付，结算仅取已关联的中通明细。"""
    if not issues:
        return {}
    numbers = [i.issue_number for i in issues]
    ids = [i.id for i in issues]
    entries = defaultdict(list)
    for entry in _current(db.query(ReportEntry).filter(ReportEntry.issue_id.in_(ids)).order_by(ReportEntry.id), lock):
        entries[entry.issue_id].append(entry)
    snapshots = defaultdict(dict)
    demand_ids = set()
    for adoption in _current(db.query(ChannelDemandAdoption).filter(
        ChannelDemandAdoption.issue_number.in_(numbers),
    ), lock):
        snapshots[adoption.issue_number][(adoption.category, adoption.sub_category)] = adoption.source_snapshot
        demand_ids.update(s["demand_id"] for s in adoption.source_snapshot)
    demands = {d.id: d for d in _current(db.query(ChannelDemand).filter(ChannelDemand.id.in_(demand_ids)), lock)}
    items = defaultdict(list)
    for item in _current(db.query(ReportSourceItem).filter(
        ReportSourceItem.issue_number.in_(numbers), ReportSourceItem.source_status == "confirmed",
        ReportSourceItem.effect_status == "active",
    ).order_by(ReportSourceItem.id), lock):
        items[item.issue_number].append(item)

    # 与原计划修改和导入替换保持一致，先锁明细，再查渠道关联。
    history = db.query(ChannelDeliveryEvent).filter(ChannelDeliveryEvent.issue_id.in_(ids))
    if shipping_details is None:
        query = db.query(ShippingDetail).filter(ShippingDetail.issue_number.in_(numbers), valid_shipping_plan_row())
        if linked_only:
            query = query.filter(ShippingDetail.id.in_(history.with_entities(ChannelDeliveryEvent.shipping_detail_id)))
        shipping_details = _current(query.order_by(ShippingDetail.id), lock).all()
    by_issue = defaultdict(list)
    for detail in shipping_details:
        by_issue[detail.issue_number].append(detail)
    events = defaultdict(list)
    for event in _current(history.order_by(ChannelDeliveryEvent.id), lock):
        events[event.issue_id].append(event)
    return {
        issue.id: _compose(
            issue, entries[issue.id], snapshots[issue.issue_number], demands, items[issue.issue_number],
            by_issue[issue.issue_number], events[issue.id],
        ) for issue in issues
    }


def _compose(
    issue: Issue, entries: list[ReportEntry], snapshots: dict, demands: dict[int, ChannelDemand],
    items: list[ReportSourceItem], shipping_details: list[ShippingDetail], history: list[ChannelDeliveryEvent],
) -> _State:
    chengdu_entries = [(e.category, e.sub_category) for e in entries
                       if e.category == "chengdu" or (e.category == "other" and e.sub_category in CHENGDU_ITEMS)]
    sources = defaultdict(list)
    for item in items:
        key = (item.category, item.sub_category)
        # 旧模板将成都归在“其他”下，调整凭证已使用新分项名称。
        if len(chengdu_entries) == 1 and item.category in ("other", "chengdu") and item.sub_category in CHENGDU_ITEMS:
            key = chengdu_entries[0]
        sources[key].append(item)

    events = defaultdict(list)
    assigned = set()
    combined = _combined_links(history)
    for event in history:
        events[_key(event.category, event.sub_category, event.line_id)].append(event)
        if event.shipping_detail_id:
            assigned.add(event.shipping_detail_id)
    details = {d.id: d for d in shipping_details}
    candidates = {d.id: d for d in shipping_details if d.id not in assigned and _is_candidate(d)}
    zto_report = 0
    rows = []
    for entry in entries:
        if entry.sub_category in PRINT_TOTAL_EXCLUDED_SUBS:
            continue
        destination = resolve_report_destination(entry.category, entry.sub_category, entry.destination)
        zto = destination == DESTINATION_ZTO
        if zto:
            zto_report += entry.value or 0
        category = entry.category
        if category == "other" and entry.sub_category in CHENGDU_ITEMS:
            category = "chengdu"
        if category not in CHANNEL_LABELS:
            continue
        key = (entry.category, entry.sub_category)
        contributions = snapshots.get(key) or [{}]
        for source in contributions:
            line_id = source.get("line_id")
            row_key = _key(category, entry.sub_category, line_id)
            doc = demands.get(source.get("demand_id"))
            transport = "zto" if zto else "channel"
            row = ChannelDeliveryRow(
                row_key=row_key, category=category, sub_category=entry.sub_category,
                display_name=source.get("display_name") or CHANNEL_LABELS[category],
                demand_id=source.get("demand_id"), line_id=line_id,
                transport=transport, destination=destination, quantity=source.get("quantity", entry.value) or 0,
                is_retail=category == "retail" or (category == "guangzhou" and entry.sub_category == "零售"),
            )
            if doc and doc.transport == "pending":
                row.transport = "pending"
            elif doc and doc.transport != transport:
                row.errors.append(f"需求运输方式与报数去向「{destination}」不一致，请核对")
            if source and sum(s.get("quantity") or 0 for s in contributions) != entry.value:
                row.errors.append("报数与已采用需求数量不同，请核对")
            if not zto and row.transport != "pending":
                row.planned_quantity = row.quantity
            if len(contributions) > 1 and sources[key]:
                row.errors.append("历史调整涉及多个机构，请按原件核对归属")
            _apply_events(row, events.pop(row_key, []), details,
                          sources[key] if len(contributions) == 1 else [], combined)
            if row.transport == "pending" and row.delivered_quantity is not None:
                row.transport = transport
                if not zto:
                    row.planned_quantity = row.quantity
            if issue.status != IssueStatus.draft and not row.errors:
                if not zto:
                    row.actions.append("deliver")
                elif (row.planned_quantity or 0) < row.quantity:
                    row.actions.append("link")
                    if doc and doc.transport == "zto":
                        row.actions.append("dispatch")
                if row.is_retail:
                    row.actions.append("return")
                elif category != "chengdu" and row.settlement_quantity is None:
                    row.actions.append("settlement")
                if category == "chengdu":
                    row.actions.extend(ADJUSTMENTS)
                    if any(e.pending > 0 for e in row.events):
                        row.actions.append("supplement")
            if zto and not row.errors and (row.planned_quantity or 0) < row.quantity:
                row.errors.append(f"待关联本期中通明细 {row.quantity - (row.planned_quantity or 0)} 份")
            row.unresolved_source = bool(row.errors)
            if row.delivered_quantity is not None and row.delivered_quantity != row.quantity:
                row.errors.append(f"交付与需求相差 {row.delivered_quantity - row.quantity:+d} 份")
            rows.append(row)

    # 报数作废后重新采用另一版本时，独立列示旧履约，不把它默认为新版本所发。
    for key, history in events.items():
        first = history[0]
        row = ChannelDeliveryRow(
            row_key=key, category=first.category, sub_category=first.sub_category,
            display_name="原交付记录", line_id=first.line_id, transport="pending", destination="待核对",
            quantity=0, is_retail=first.category == "retail" or first.sub_category == "零售",
        )
        _apply_events(row, history, details, [], combined)
        if any(e.action != "void" and not e.voided for e in row.events):
            row.errors.append("原报数来源已变更，请先核对原交付记录")
            rows.append(row)
            for current in rows:
                if (current.category, current.sub_category) == (row.category, row.sub_category) and current is not row:
                    current.actions.clear()
                    current.unresolved_source = True
                    current.errors.append("原来源已有交付记录，请核对后再处理")
    return _State(rows, demands, candidates, zto_report - sum(d.quantity for d in shipping_details),
                  entries, snapshots)


def channel_delivery_rows(
    db: Session, issue: Issue, *, shipping_details: list[ShippingDetail] | None = None,
) -> list[ChannelDeliveryRow]:
    """供发行统计复用。调用方按 shipping_detail_ids 排除已经计入渠道交付的实寄。"""
    return _load(db, issue, shipping_details=shipping_details).rows


def get_channel_delivery(db: Session, issue_id: int, *, include_candidates: bool) -> ChannelDeliveryOut:
    issue = _issue(db, issue_id)
    state = _load(db, issue)
    candidates = [
        DeliveryCandidate(id=d.id, label=f"#{d.id} · {d.channel} {d.company or d.sub_channel or ''} · {d.name} · {d.quantity} 份",
                          quantity=d.quantity)
        for d in state.candidates.values()
    ] if include_candidates else []
    return ChannelDeliveryOut(issue_number=issue.issue_number, publish_date=issue.publish_date,
                              confirmed=issue.status != IssueStatus.draft,
                              rows=state.rows, candidates=candidates)


def _dispatch_data(state: _State, row: ChannelDeliveryRow, issue: Issue) -> dict:
    doc = state.demands[row.demand_id]
    name = (doc.recipient_name or "").strip()
    phone = (doc.recipient_phone or "").strip()
    address = (doc.recipient_address or "").strip()
    if not name or not address or not phone or len(name) > 100 or len(phone) > 50:
        raise HTTPException(422, "需求缺少完整有效的收件信息，请在单期发货明细核对建行后再关联")
    label = CHANNEL_LABELS[row.category]
    for d in state.candidates.values():
        labels = {d.channel, d.sub_channel, d.company}
        matches_company = label in labels or (row.category == "chengdu" and not labels.isdisjoint(CHENGDU_ITEMS))
        if d.name.strip() == name or matches_company or d.phone == phone:
            raise HTTPException(409, f"发现可能重复的明细 #{d.id}，请先核对并关联已有明细")
    quantity = row.quantity - (row.planned_quantity or 0)
    if quantity > state.zto_gap:
        raise HTTPException(409, f"本期中通报数与有效计划仅差 {state.zto_gap} 份，请核对已有计划后再排发")
    return dict(
        issue_number=issue.issue_number, sheet_name="ZTO-MF", channel="渠道订阅", company=label, sub_channel=row.sub_category,
        name=name, address=address, phone=phone, quantity=quantity, source_type=ShippingDetailSourceType.manual,
    )


def _combined_partner(
    state: _State, row: ChannelDeliveryRow, request: DeliveryRequest,
) -> ChannelDeliveryRow | None:
    detail = state.candidates.get(request.shipping_detail_id)
    if (request.action != "link" or not detail or row.category != "guangzhou"
            or detail.quantity <= row.quantity):
        return None
    rows = [r for r in state.rows if r.category == "guangzhou"]
    if (len(rows) != 2 or detail.company != CHANNEL_LABELS["guangzhou"]
            or not all(r.quantity > 0 and r.demand_id == row.demand_id and "link" in r.actions
                       and not r.shipping_detail_ids for r in rows)
            or {r.sub_category for r in rows} not in ({"零售", "订阅"}, {"零售", "订户"})
            or not _fully_shipped(detail, sum(r.quantity for r in rows))):
        raise HTTPException(409, "广州合并明细须核对签约公司、同来源且未关联的零售和订阅两项，计划及完整实寄须等于两项合计")
    return next(r for r in rows if r.row_key != row.row_key)


def _validate_action(
    issue: Issue, state: _State, row: ChannelDeliveryRow, request: DeliveryRequest,
    partner: ChannelDeliveryRow | None,
) -> tuple[int, str, dict | None]:
    action = request.action
    if action != "void" and (issue.status == IssueStatus.draft or action not in row.actions):
        raise HTTPException(409, "请核对报数锁定状态、交付方式和已有记录后再办理")
    if (action == "link") != (request.shipping_detail_id is not None):
        raise HTTPException(422, "关联中通时须选择本期有效明细，其他操作请清空明细编号")
    if (action in ("supplement", "void")) != (request.related_id is not None):
        raise HTTPException(422, "请核对所选补发依据或撤销记录")
    active = [e for e in row.events if not e.voided and e.action != "void"]
    original = next((e for e in active if e.id == request.related_id), None)
    if action in ("supplement", "void") and original is None:
        raise HTTPException(409, "原记录已撤销或不属于本分项，请刷新")
    if action in ("void", "dispatch", "link"):
        if request.quantity is not None or request.reference:
            raise HTTPException(422, "此操作的数量和来源由系统从原记录读取")
    if action == "void":
        if any(e.related_id == original.id for e in active):
            raise HTTPException(409, "已有补发执行记录，请先核实该次补发")
        impact = f"撤销记录 #{original.id}（{original.quantity} 份）"
        if original.combined_id:
            impact += "，广州零售与订阅两项一并解除关联"
        if original.shipping_detail_id:
            impact += f"，解除与明细 #{original.shipping_detail_id} 的关联，发货计划与实寄记录继续保留"
        return original.quantity, impact, None
    if action == "link":
        detail = state.candidates.get(request.shipping_detail_id)
        if detail is None:
            raise HTTPException(409, "该明细已关联或不属于本期可用的渠道计划")
        known_companies = set(CHANNEL_LABELS.values()) | CHENGDU_ITEMS
        valid_companies = CHENGDU_ITEMS if row.category == "chengdu" else {CHANNEL_LABELS[row.category]}
        if detail.company in known_companies and detail.company not in valid_companies:
            raise HTTPException(409, "发货明细已标注其他渠道，请核对签约公司")
        if not partner and (row.planned_quantity or 0) + detail.quantity > row.quantity:
            raise HTTPException(409, "关联后超出本分项数量，请先核对是否合并了多个分项")
        impact = (
            f"关联明细 #{detail.id} · {detail.channel} {detail.company or ''} {detail.sub_channel or ''} · "
            f"{detail.name} · {detail.phone or ''} · {detail.address or ''}，"
            f"计划 {detail.quantity} 份，实寄 {detail.physical_shipped_quantity} 份"
        )
        if partner:
            impact += f"。同时关联广州两项，{row.sub_category} {row.quantity} 份，{partner.sub_category} {partner.quantity} 份"
        return detail.quantity, impact, None
    if action == "dispatch":
        data = _dispatch_data(state, row, issue)
        return data["quantity"], (
            f"新增中通计划 {data['quantity']} 份，收件人 {data['name']} · {data['phone']} · {data['address']}，"
            f"新增后本期中通计划差额 {state.zto_gap - data['quantity']} 份"
        ), data

    quantity = request.quantity
    if quantity is None or not request.reference:
        raise HTTPException(422, "请填写本次份数和凭证编号")
    if action != "settlement" and quantity < (0 if action == "deliver" else 1):
        raise HTTPException(422, "交付不能为负数，退报、调整和补发须大于零")
    if any(e.action == action and e.reference.casefold() == request.reference.casefold()
           and e.related_id == request.related_id for e in active):
        raise HTTPException(409, "该分项已有相同类型和凭证编号的记录，请先核对")
    if action == "deliver":
        impact = f"本次凭证交付 {quantity} 份，累计 {(row.delivered_quantity or 0) + quantity} 份"
    elif action == "settlement":
        impact = f"按凭证确认本分项结算数量 {quantity} 份"
    elif action == "return":
        net = (row.delivered_quantity or 0) - row.return_quantity - quantity
        impact = f"本次退报 {quantity} 份，累计 {row.return_quantity + quantity} 份，实销 {net} 份"
    elif action == "supplement":
        if quantity > original.pending:
            raise HTTPException(409, f"该调整剩余待补 {original.pending} 份，请核对实际寄出数量")
        impact = f"登记调整 #{original.id} 的实寄 {quantity} 份，该笔剩余待补 {original.pending - quantity} 份"
    else:
        settlement, supplement = _adjustment_deltas(action, quantity)
        impact = f"结算数量 {settlement:+d} 份，调整后 {row.settlement_quantity + settlement} 份，应补发 {supplement:+d} 份"
    return quantity, impact, None


def _preview(
    db: Session, issue: Issue, request: DeliveryRequest, *, lock: bool,
) -> tuple[DeliveryPreview, ChannelDeliveryRow, dict | None, ChannelDeliveryRow | None]:
    state = _load(db, issue, lock=lock)
    row = next((r for r in state.rows if r.row_key == request.row_key), None)
    if row is None:
        raise HTTPException(409, "报数分项或需求来源已变更，请重新核对")
    partner = _combined_partner(state, row, request)
    quantity, impact, dispatch = _validate_action(issue, state, row, request, partner)
    evidence = _shipping_evidence(state.candidates[request.shipping_detail_id]) if request.action == "link" else None
    token = digest([issue.id, issue.status, request.model_dump(), row.model_dump(), quantity, impact,
                    dispatch, evidence, partner.model_dump() if partner else None])
    return DeliveryPreview(token=token, impact=impact, quantity=quantity), row, dispatch, partner


def preview_delivery(db: Session, issue_id: int, request: DeliveryRequest) -> DeliveryPreview:
    return _preview(db, _issue(db, issue_id), request, lock=False)[0]


def apply_delivery(db: Session, issue_id: int, body: DeliveryApply, user: User) -> DeliveryResult:
    issue = _issue(db, issue_id, lock=True)
    request = body.request
    request_hash = digest([issue_id, request.model_dump()])
    existing = db.query(ChannelDeliveryEvent).filter_by(token=body.token).with_for_update().first()
    if existing:
        if existing.request_hash != request_hash:
            raise HTTPException(409, "提交内容与原预览不符，请重新预览")
        return DeliveryResult(event_id=existing.id)
    preview, row, dispatch, partner = _preview(db, issue, request, lock=True)
    if preview.token != body.token:
        raise HTTPException(409, "报数、发货或交付依据已变化，请重新预览")

    detail_id = request.shipping_detail_id
    reference = request.reference
    try:
        if dispatch:
            detail = ShippingDetail(**dispatch)
            db.add(detail)
            db.flush()
            detail_id = detail.id
            record_operation(db, user=user, table_name="shipping_details", record_id=detail_id, action="create",
                             issue_number=issue.issue_number, channel=detail.channel,
                             changes={"line_id": row.line_id, "quantity": detail.quantity})
        if detail_id:
            reference = f"广州合并明细 #{detail_id}" if partner else f"中通明细 #{detail_id}"
        if request.action == "void":
            item = next(e for e in row.events if e.id == request.related_id)
            original = db.get(ChannelDeliveryEvent, item.combined_id or item.id, with_for_update=True)
            original.shipping_detail_id = None
            reference = f"撤销记录 #{item.id}" if not item.combined_id else f"撤销广州两项关联 #{item.combined_id}"
        shared = dict(
            issue_id=issue.id, category=row.category, action=request.action, event_date=request.event_date,
            reference=reference, reason=request.reason, request_hash=request_hash, created_by=user.id,
        )
        event = ChannelDeliveryEvent(
            **shared, sub_category=row.sub_category, line_id=row.line_id, token=body.token,
            quantity=row.quantity if partner else preview.quantity, shipping_detail_id=detail_id,
            related_id=request.related_id,
        )
        db.add(event)
        db.flush()
        if partner:
            db.add(ChannelDeliveryEvent(
                **shared, sub_category=partner.sub_category, line_id=partner.line_id,
                quantity=partner.quantity, related_id=event.id, token=digest([body.token, partner.row_key]),
            ))
        record_operation(
            db, user=user, table_name=event.__tablename__, record_id=event.id, action=f"channel_{event.action}",
            record_name=f"{row.display_name} · {row.sub_category}", issue_number=issue.issue_number,
            channel=row.category, changes={"line_id": row.line_id, "demand_id": row.demand_id,
                "quantity": event.quantity, "reference": reference, "event_date": event.event_date,
                "reason": event.reason, "shipping_detail_id": detail_id, "related_id": request.related_id,
                "combined": {"sub_category": partner.sub_category, "line_id": partner.line_id,
                             "quantity": partner.quantity} if partner else None},
        )
        result = DeliveryResult(event_id=event.id)
        db.commit()
        return result
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "该次登记或关联已发生变化，请刷新核对") from exc
    except Exception:
        db.rollback()
        raise
