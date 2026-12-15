"""渠道数量核对、结算单生成和来源追溯。"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    ChannelDemand, ChannelDemandProfile, ChannelSettlement, Contract, ContractStatus,
    Issue, IssueStatus, ZtoBillBatch, Partner, SalesModePolicy, SettlementDirection, SettlementPartyType, User,
)
from app.models.channel_billing import ChannelBillingBatch, ChannelBillingLine
from app.models.channel_delivery import ChannelDeliveryEvent
from app.schemas.channel_billing import (
    BillingApply, BillingCandidate, BillingDetail, BillingHistory, BillingLineOut, BillingPartner,
    BillingPreview, BillingRequest, BillingScope, BillingSource, BillingSources, BillingSummary,
    ExistingSettlement,
)
from app.schemas.channel_delivery import ChannelDeliveryRow, DeliveryEventOut
from app.schemas.finance import SettlementCreate
from app.services.channel_delivery_service import _current, _load_issues
from app.services.channel_demand_service import digest
from app.services.operation_log_service import record_operation

MONTHS = {"postal": 1, "retail": 1, "guangzhou": 3, "chengdu": 6}
FULL_PERIOD = {"guangzhou", "chengdu"}


def billing_batch_id(db: Session, settlement_id: int) -> int | None:
    """调用方持有结算单锁，用当前读保护已关联的财务依据。"""
    return db.query(ChannelBillingBatch.id).filter(or_(
        ChannelBillingBatch.settlement_id == settlement_id,
        ChannelBillingBatch.fee_settlement_id == settlement_id,
    )).with_for_update().scalar()


def _period(scope: BillingScope) -> tuple[date, date]:
    months = MONTHS[scope.category]
    year = scope.period.year
    if year < 1900 or year > 9998:
        raise HTTPException(422, "请核对结算年度")
    month = (scope.period.month - 1) // months * months + 1
    end = date(year + 1, 1, 1) if month + months > 12 else date(year, month + months, 1)
    return date(year, month, 1), end - timedelta(days=1)


def billing_partners(db: Session) -> list[BillingPartner]:
    """仅用稳定档案和已确认需求确定机构，不用相似名称推测历史归属。"""
    mapped = db.query(ChannelDemandProfile.partner_id.label("partner_id"),
                      ChannelDemandProfile.category.label("category")).union(
        db.query(ChannelDemand.partner_id, ChannelDemand.category).filter(ChannelDemand.status == "confirmed"),
    ).subquery()
    rows = db.query(Partner, mapped.c.category).join(mapped, Partner.id == mapped.c.partner_id).filter(
        Partner.active.is_(True), mapped.c.category.in_(MONTHS),
    ).order_by(mapped.c.category, Partner.id)
    return [BillingPartner(partner_id=p.id, name=p.name, category=c, entity_code=p.entity_code) for p, c in rows]


def _source(
    issue: Issue, row: ChannelDeliveryRow, contract_id: int | None, partner_id: int | None,
    event: DeliveryEventOut | None = None,
) -> BillingSource:
    quantity = row.delivered_quantity if row.is_retail else row.settlement_quantity
    # 跨月退报按实际业务日单列。正常交付永远取毛数，不再扣一次历史退报。
    active = [e for e in row.events if not e.voided and e.action not in ("void", "return")]
    blocked = None
    if issue.status == IssueStatus.draft:
        blocked = "本期报数尚未确认"
    elif row.line_id is not None and partner_id is None:
        blocked = "原采用版本已变化，请核对渠道交付"
    elif row.transport == "pending" or row.unresolved_source:
        blocked = "请核实交付依据和渠道归属"
    elif row.delivered_quantity is None and not event:
        blocked = "缺少交付凭证，请在发行工作台核对"
    elif quantity is None and not event:
        blocked = "请在渠道交付核对结算数量"
    event_id = event.id if event else None
    return BillingSource(
        source_key=digest([issue.id, row.category, row.sub_category, partner_id, event_id]),
        issue_id=issue.id, issue_number=issue.issue_number, publish_date=issue.publish_date,
        sub_category=row.sub_category, demand_id=row.demand_id, line_id=row.line_id, contract_id=contract_id,
        return_id=event_id, event_date=event.event_date if event else None,
        source_ids=row.source_item_ids, event_ids=[event.id] if event else [e.id for e in active],
        detail_ids=row.shipping_detail_ids, reported=row.quantity, delivered=row.delivered_quantity,
        returned=event.quantity if event else 0, supplement=row.supplement_quantity,
        supplement_shipped=row.supplement_shipped_quantity, quantity=-event.quantity if event else quantity,
        warnings=row.errors, blocked=blocked,
    )


def _period_sources(
    db: Session, scope: BillingScope, *, lock: bool = False, include_legacy: bool = True,
) -> list[BillingSource]:
    start, end = _period(scope)
    returns = db.query(ChannelDeliveryEvent.issue_id).filter(
        ChannelDeliveryEvent.category == scope.category, ChannelDeliveryEvent.action == "return",
        ChannelDeliveryEvent.event_date.between(start, end),
    )
    issues = _current(db.query(Issue).filter(or_(
        Issue.publish_date.between(start, end), Issue.id.in_(returns),
    )).order_by(Issue.id), lock).all()
    states = _load_issues(db, issues, lock=lock, linked_only=True)
    rows = []
    for issue in issues:
        state = states[issue.id]
        for row in state.rows:
            if row.category != scope.category:
                continue
            doc = state.demands.get(row.demand_id)
            if (doc and doc.partner_id != scope.partner_id) or (not doc and not include_legacy):
                continue
            if doc and doc.status != "confirmed":
                row.unresolved_source = True
            contract = doc.contract_id if doc else None
            partner = doc.partner_id if doc else None
            if start <= issue.publish_date <= end and (row.quantity or row.delivered_quantity or row.settlement_quantity):
                rows.append(_source(issue, row, contract, partner))
            for event in row.events:
                if event.action == "return" and not event.voided and start <= event.event_date <= end:
                    rows.append(_source(issue, row, contract, partner, event))
    return sorted(rows, key=lambda r: (r.publish_date, r.sub_category, r.return_id or 0))


def _candidates(
    db: Session, scope: BillingScope, *, lock: bool, include_legacy: bool,
) -> list[BillingCandidate]:
    rows = _period_sources(db, scope, lock=lock, include_legacy=include_legacy)
    keys = {row.source_key for row in rows}
    if len(keys) != len(rows):
        raise HTTPException(409, "同一来源存在多个版本，请在发行工作台核对原交付记录")
    # 旧来源与正式需求的键不同，按同一期、同分项、同退报凭证核查历史变更。
    used = defaultdict(list)
    prior_lines = db.query(ChannelBillingLine, ChannelBillingBatch.partner_id).join(
        ChannelBillingBatch, ChannelBillingBatch.id == ChannelBillingLine.batch_id,
    ).filter(
        ChannelBillingLine.issue_id.in_({r.issue_id for r in rows}),
        ChannelBillingBatch.category == scope.category,
    ).order_by(ChannelBillingLine.id)
    for line, owner in _current(prior_lines, lock):
        item = line.snapshot
        used[(line.issue_id, item["sub_category"], item["return_id"])].append((line, owner))
    result = []
    for row in rows:
        prior = [line for line, owner in used[(row.issue_id, row.sub_category, row.return_id)]
                 if owner == scope.partner_id or not row.demand_id or not line.snapshot["demand_id"]]
        allocated = sum(line.quantity for line in prior)
        available = None if row.quantity is None else row.quantity - allocated
        if prior and any(line.snapshot != row.model_dump(mode="json") for line in prior):
            row.blocked = "既有结算依据已变化，请先核对原批次"
        elif available == 0 and prior:
            row.blocked = "已全部结算"
        result.append(BillingCandidate(**row.model_dump(), allocated=allocated, available=available,
                                       batch_ids=[line.batch_id for line in prior]))
    return result


def _existing(
    db: Session, scope: BillingScope, start: date, end: date, *, lock: bool,
) -> list[ExistingSettlement]:
    linked = db.query(ChannelBillingBatch.id).filter(or_(
        ChannelBillingBatch.settlement_id == ChannelSettlement.id,
        ChannelBillingBatch.fee_settlement_id == ChannelSettlement.id,
    )).exists()
    zto_linked = db.query(ZtoBillBatch.id).filter(or_(
        ZtoBillBatch.cbj_settlement_id == ChannelSettlement.id,
        ZtoBillBatch.bs_settlement_id == ChannelSettlement.id,
    )).exists()
    query = db.query(ChannelSettlement).filter(
        ~zto_linked,
        ChannelSettlement.partner_id == scope.partner_id, ChannelSettlement.party_type == SettlementPartyType.channel,
        or_(ChannelSettlement.settlement_start_date.is_(None),
            and_(ChannelSettlement.settlement_start_date <= end, ChannelSettlement.settlement_end_date >= start)),
        ~linked,
    )
    if scope.category != "guangzhou":
        query = query.filter(ChannelSettlement.direction == SettlementDirection.receivable)
    if scope.settlement_type:
        query = query.filter(or_(ChannelSettlement.settlement_type == scope.settlement_type,
                                 ChannelSettlement.settlement_type.is_(None)))
    return [ExistingSettlement.model_validate(s) for s in _current(query.order_by(ChannelSettlement.id), lock)]


def _period_key(scope: BillingScope, start: date) -> str | None:
    if scope.category in FULL_PERIOD:
        return f"{scope.partner_id}/{scope.category}/{start}"
    return None


def sources(db: Session, scope: BillingScope, *, lock: bool = False) -> BillingSources:
    partner = _current(db.query(Partner).filter_by(id=scope.partner_id, active=True), lock).first()
    if not partner:
        raise HTTPException(422, "请选择有效合作渠道")
    profile = _current(db.query(ChannelDemandProfile).filter_by(partner_id=scope.partner_id), lock).first()
    if profile and profile.category != scope.category:
        raise HTTPException(422, "机构档案与所选渠道不一致")
    if not profile and not _current(db.query(ChannelDemand.id).filter_by(
        partner_id=scope.partner_id, category=scope.category, status="confirmed",
    ), lock).first():
        raise HTTPException(422, "无该机构对应的渠道档案或已确认需求")
    if scope.category == "retail":
        if not scope.settlement_type:
            raise HTTPException(422, "北京报零请按结算单选择包销或代销")
        if partner.sales_mode_policy == SalesModePolicy.not_applicable:
            raise HTTPException(422, "请先在合作渠道启用北京报零销售模式")
    elif scope.settlement_type:
        raise HTTPException(422, "该渠道不按北京报零销售模式核算")
    contract = None
    if scope.contract_id is not None:
        contract = _current(db.query(Contract).filter(
            Contract.id == scope.contract_id, Contract.partner_id == partner.id, Contract.status != ContractStatus.void,
        ), lock).first()
        if not contract:
            raise HTTPException(422, "合同已作废或不属于所选机构")
    code = scope.entity_code or (contract.entity_code if contract else None) or partner.entity_code
    start, end = _period(scope)
    period_key = _period_key(scope, start)
    batch = None
    if period_key:
        batch = _current(db.query(ChannelBillingBatch.id).filter_by(period_key=period_key), lock).scalar()
    return BillingSources(
        period_start=start, period_end=end, partner_name=partner.name, entity_code=code,
        rows=_candidates(db, scope, lock=lock, include_legacy=profile is not None),
        include_legacy=profile is not None,
        existing=_existing(db, scope, start, end, lock=lock), settled_batch_id=batch,
    )


def _selected(request: BillingRequest, data: BillingSources) -> list[BillingCandidate]:
    by_key = {r.source_key: r for r in data.rows}
    selected = {a.source_key for a in request.lines}
    if len(selected) != len(request.lines) or not selected.issubset(by_key):
        raise HTTPException(409, "来源重复或已变更，请重新核对刊期")
    full = request.scope.category in FULL_PERIOD
    if full and selected != by_key.keys():
        raise HTTPException(409, "广州季度、成都半年需一次核对整个期间的来源")
    rows = []
    for part in request.lines:
        row = by_key[part.source_key]
        if row.blocked or row.available is None:
            raise HTTPException(409, f"第{row.issue_number}期{row.sub_category} · {row.blocked or '待核对'}")
        if row.demand_id is None and not request.confirmed_legacy:
            raise HTTPException(422, "请核实历史报数分项与所选机构的归属")
        if row.contract_id and request.scope.contract_id and row.contract_id != request.scope.contract_id:
            raise HTTPException(409, "所选合同与已采用需求的合同不一致")
        if part.quantity != row.available:
            if full or not part.quantity or part.quantity * row.available <= 0 or abs(part.quantity) > abs(row.available):
                raise HTTPException(409, "本单分摊数量与来源可用数量不符，请核对包销、代销及退报归属")
        rows.append(row)
    return rows


def _binding(
    db: Session, request: BillingRequest, data: BillingSources, rows: list[BillingCandidate], *, lock: bool,
) -> tuple[int | None, str | None]:
    """依次使用所选单据、来源合同、机构档案，多个合同不任选其一写入。"""
    scope = request.scope
    original = next((s for s in data.existing if s.id == request.settlement_id), None)
    explicit = scope.entity_code or (original.entity_code if original else None)
    contracts = {r.contract_id for r in rows if r.contract_id is not None}
    if scope.contract_id:
        return scope.contract_id, explicit or data.entity_code
    if original and original.contract_id:
        contracts.add(original.contract_id)
    if not contracts:
        return None, explicit or data.entity_code
    query = db.query(Contract).filter(
        Contract.id.in_(contracts), Contract.partner_id == scope.partner_id, Contract.status != ContractStatus.void,
    ).order_by(Contract.id)
    available = _current(query, lock).all()
    if len(available) != len(contracts):
        raise HTTPException(409, "请核对来源合同是否有效及其归属机构")
    codes = {c.entity_code or data.entity_code for c in available}
    code = next(iter(codes)) if len(codes) == 1 else None
    return available[0].id if len(available) == 1 else None, explicit or code


def _check_manual(
    request: BillingRequest, data: BillingSources, rows: list[BillingCandidate], contract_id: int | None, *, fee: bool,
) -> None:
    target_id = request.fee_settlement_id if fee else request.settlement_id
    direction = "payable" if fee else "receivable"
    amount = request.fee_amount if fee else request.gross_amount
    deduction = Decimal(0) if fee else request.return_deduction_amount
    options = [s for s in data.existing if s.direction == direction]
    if target_id:
        record = next((s for s in options if s.id == target_id), None)
        if not record or record.entity_code != data.entity_code or record.settlement_type != request.scope.settlement_type:
            raise HTTPException(409, "原结算单不可用，请核对主体、方向、销售模式及是否已关联")
        if record.contract_id != contract_id:
            raise HTTPException(409, "原结算单与所选合同不符")
        if not record.settlement_start_date or not record.settlement_end_date:
            raise HTTPException(409, "请先在原结算单补齐实际起止日期")
        if record.settlement_start_date < data.period_start or record.settlement_end_date > data.period_end:
            raise HTTPException(409, "原结算单超出本结算期间")
        if not fee:
            for row in rows:
                if row.return_id:
                    if (not record.return_start_date or not record.return_end_date
                            or not record.return_start_date <= row.publish_date <= record.return_end_date):
                        raise HTTPException(409, "原结算单的退报周期未覆盖所选退报期次")
                elif not record.settlement_start_date <= row.publish_date <= record.settlement_end_date:
                    raise HTTPException(409, "原结算单的结算周期未覆盖所选期次")
        if (record.amount_due != amount - deduction or record.return_deduction_amount != deduction
                or (record.gross_amount is not None and record.gross_amount != amount)):
            raise HTTPException(409, "原结算单金额与本次核对不一致，请核实原单")
        if not fee and request.external_no and record.external_no != request.external_no:
            raise HTTPException(409, "原结算单的外部单号与本次核对不一致")
    elif options:
        if request.scope.category in FULL_PERIOD and any(s.settlement_start_date for s in options):
            raise HTTPException(409, "该期间已有手工结算，请选取原单关联，避免重复入账")
        if not request.confirmed_existing:
            raise HTTPException(422, "请先逐张核实已有结算单，确认本次为其他单据")


def preview(db: Session, request: BillingRequest, *, lock: bool = False) -> tuple[BillingPreview, BillingSources]:
    scope = request.scope
    data = sources(db, scope, lock=lock)
    if data.settled_batch_id:
        raise HTTPException(409, f"本期间已生成结算批次 #{data.settled_batch_id}，请核对原单")
    rows = _selected(request, data)
    contract_id, data.entity_code = _binding(db, request, data, rows, lock=lock)
    if not data.entity_code:
        raise HTTPException(422, "请明确本次结算的我方主体")
    if scope.category == "guangzhou":
        if data.entity_code != "media" or request.fee_amount is None:
            raise HTTPException(422, "广州日报由营报传媒结算，请分别录入报款和上摊服务费")
        _check_manual(request, data, rows, contract_id, fee=True)
    elif request.fee_amount is not None or request.fee_settlement_id:
        raise HTTPException(422, "只有广州日报需要单列上摊服务费")
    if request.return_deduction_amount and not any(row.return_id for row in rows):
        raise HTTPException(422, "退报扣款须核实对应的实物退报凭证，邮发请填已扣发行费的净额")
    _check_manual(request, data, rows, contract_id, fee=False)
    token = digest([request.model_dump(mode="json"), data.model_dump(mode="json"), contract_id])
    return BillingPreview(
        token=token, period_start=data.period_start, period_end=data.period_end,
        partner_name=data.partner_name, entity_code=data.entity_code, contract_id=contract_id,
        quantity=sum(line.quantity for line in request.lines), rows=rows,
        amount_due=request.gross_amount - request.return_deduction_amount, fee_amount=request.fee_amount,
    ), data


def _settlement(
    db: Session, request: BillingRequest, checked: BillingPreview, user: User, *, fee: bool,
) -> ChannelSettlement:
    # 与现有财务录入共用编号、发票默认资料、校验及日志。由渠道批次统一提交。
    from app.api.settlements import _new_settlement

    existing = request.fee_settlement_id if fee else request.settlement_id
    if existing:
        return db.get(ChannelSettlement, existing, with_for_update=True)
    returns = [row.publish_date for row in checked.rows if row.return_id] if not fee else []
    return _new_settlement(SettlementCreate(
        partner_id=request.scope.partner_id, entity_code=checked.entity_code,
        contract_id=checked.contract_id, settlement_type=request.scope.settlement_type,
        direction=SettlementDirection.payable if fee else SettlementDirection.receivable,
        external_no=request.external_no, settlement_start_date=checked.period_start,
        settlement_end_date=checked.period_end, return_start_date=min(returns) if returns else None,
        return_end_date=max(returns) if returns else None,
        gross_amount=request.fee_amount if fee else request.gross_amount,
        return_deduction_amount=Decimal(0) if fee else request.return_deduction_amount,
        notes=("上摊服务费 · " if fee else "渠道报款 · ") + request.reason,
    ), db, user)


def _snapshot(row: BillingCandidate) -> dict:
    return row.model_dump(mode="json", exclude={"allocated", "available", "batch_ids"})


def _summary(batch: ChannelBillingBatch) -> BillingSummary:
    return BillingSummary(
        id=batch.id, category=batch.category, period_start=batch.period_start, period_end=batch.period_end,
        settlement_id=batch.settlement_id, fee_settlement_id=batch.fee_settlement_id, created_at=batch.created_at,
        **batch.snapshot,
    )


def apply(db: Session, body: BillingApply, user: User) -> BillingSummary:
    if not body.reviewed:
        raise HTTPException(422, "请核对结算单、分摊和我方主体后确认")
    request = body.request
    scope = request.scope
    request_hash = digest(request.model_dump(mode="json"))
    try:
        db.query(Partner.id).filter_by(id=scope.partner_id).with_for_update().first()
        existing = db.query(ChannelBillingBatch).filter_by(token=body.token).with_for_update().first()
        if existing:
            if existing.request_hash != request_hash:
                raise HTTPException(409, "结算确认内容与原预览不符")
            return _summary(existing)
        checked, data = preview(db, request, lock=True)
        if checked.token != body.token:
            raise HTTPException(409, "期间交付、历史结算或单据信息已变化，请重新预览")
        receipt = _settlement(db, request, checked, user, fee=False)
        fee = _settlement(db, request, checked, user, fee=True) if scope.category == "guangzhou" else None
        batch = ChannelBillingBatch(
            partner_id=scope.partner_id, category=scope.category, period_start=data.period_start,
            period_end=data.period_end, settlement_id=receipt.id, fee_settlement_id=fee.id if fee else None,
            token=body.token, request_hash=request_hash, created_by=user.id,
            period_key=_period_key(scope, data.period_start),
            snapshot={
                "system_no": receipt.system_no, "fee_system_no": fee.system_no if fee else None,
                "partner_name": data.partner_name, "entity_code": checked.entity_code,
                "settlement_type": scope.settlement_type, "quantity": checked.quantity,
                "amount_due": str(checked.amount_due), "fee_amount": str(checked.fee_amount) if fee else None,
                "operator": user.username, "request": request.model_dump(mode="json"),
                "external_no": receipt.external_no, "include_legacy": data.include_legacy,
                "source_keys": [r.source_key for r in data.rows],
                "existing": [s.id for s in data.existing],
            },
        )
        db.add(batch)
        db.flush()
        for allocation, row in zip(request.lines, checked.rows, strict=True):
            db.add(ChannelBillingLine(batch_id=batch.id, issue_id=row.issue_id, source_key=row.source_key,
                                      quantity=allocation.quantity, snapshot=_snapshot(row)))
        for settlement in (receipt, fee):
            if settlement:
                record_operation(db, user=user, table_name="channel_settlements", record_id=settlement.id,
                    record_name=settlement.system_no, action="link_channel_billing",
                    changes={"batch_id": batch.id, "quantity": checked.quantity, "entity_code": checked.entity_code,
                             "amount_due": str(settlement.amount_due), "reason": request.reason})
        result = _summary(batch)
        db.commit()
        return result
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "期间或结算单已关联，请刷新核对原记录") from exc
    except Exception:
        db.rollback()
        raise


def history(db: Session, skip: int, limit: int) -> BillingHistory:
    query = db.query(ChannelBillingBatch)
    rows = query.order_by(ChannelBillingBatch.id.desc()).offset(skip).limit(limit).all()
    return BillingHistory(total=query.count(), items=[_summary(row) for row in rows])


def detail(db: Session, batch_id: int) -> BillingDetail:
    batch = db.get(ChannelBillingBatch, batch_id)
    if not batch:
        raise HTTPException(404, "渠道结算批次不存在")
    request = BillingRequest.model_validate(batch.snapshot["request"])
    live = {row.source_key: row for row in _period_sources(
        db, request.scope, include_legacy=batch.snapshot["include_legacy"],
    )}
    lines = []
    for line in db.query(ChannelBillingLine).filter_by(batch_id=batch_id).order_by(ChannelBillingLine.id):
        current = live.get(line.source_key)
        lines.append(BillingLineOut(
            quantity=line.quantity, source=BillingSource.model_validate(line.snapshot), current=current,
            changed=current is None or current.model_dump(mode="json") != line.snapshot,
        ))
    known = set(batch.snapshot["source_keys"])
    return BillingDetail(
        **_summary(batch).model_dump(), lines=lines, reason=request.reason,
        external_no=batch.snapshot["external_no"], gross_amount=request.gross_amount,
        return_deduction_amount=request.return_deduction_amount, operator=batch.snapshot["operator"],
        new_sources=[r for key, r in live.items() if key not in known],
    )
