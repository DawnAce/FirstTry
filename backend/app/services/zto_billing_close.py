"""月结锁内复验，并将核实后的两刊费用各自关联到报社应付。"""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import ChannelSettlement, Partner, User, ZtoBillBatch, ZtoBillLine
from app.schemas.finance import SettlementCreate
from app.schemas.zto_billing import Batch, ConfirmRequest
from app.services import zto_billing_query as query
from app.services.channel_billing_service import billing_batch_id
from app.services.settlement_ledger_service import log_operation
from app.services.zto_billing_service import (
    audit, check_version, partner_for_update, read_document, recompute, transaction,
)
from app.services.zto_freight_service import FreightLine


def _check_charges(items: list[ZtoBillLine], current: list[FreightLine]) -> None:
    """同一包裹按正向运费和已扣项净额核销，独立送货、退回费用不抵扣补发款。"""
    if [FreightLine.model_validate(item.snapshot) for item in items] != current:
        raise HTTPException(409, "实发、克重、责任或已结运单已变化，请刷新复算并重新核实变动项")
    groups = defaultdict(list)
    for item, row in zip(items, current):
        if row.source and row.source.kind not in {"freight", "deduction"}:
            continue
        groups[row.tracking_no or item.id].append((item, row))

    for rows in groups.values():
        charges = [item for item, _ in rows if item.final_amount > 0]
        if len(charges) > 1:
            raise HTTPException(422, f"明细 #{charges[0].id} 同号重复收费，同一包裹只能保留一笔运费")
        first = rows[0][0]
        net = sum(item.final_amount for item, _ in rows)
        responsibilities = {row.responsibility for _, row in rows}
        if "mixed" in responsibilities:
            # 剔除重复收费与责任扣费是两次核对，按保留的那笔原运费验证净额。
            original = charges[0].original_amount if charges else None
            if net < 0 or (net > 0 and net >= (original or 0)):
                raise HTTPException(422, f"明细 #{first.id} 合寄含中通责任，请核实扣减后金额")
        elif "zto" in responsibilities and net != 0:
            raise HTTPException(422, f"明细 #{first.id} 属中通责任，同号运费与已扣项合计须为零")
        if charges and net > 0:
            charges[0].charged_tracking = charges[0].tracking_no


def _payable(
    db: Session, user: User, batch: ZtoBillBatch, publication: str, amount: Decimal,
    existing: ChannelSettlement | None,
) -> int | None:
    from app.api.settlements import _new_settlement

    title = "中国经营报" if publication == "cbj" else "商学院"
    start, end = query.period(batch.month)
    if not amount and not existing:
        return None
    if amount <= 0 or amount >= Decimal("10000000000"):
        raise HTTPException(422, f"请核实《{title}》应付金额，零元无需关联结算单，负数或超限不能开票")
    if existing:
        if (existing.entity_code != "press" or existing.amount_due != amount
                or existing.settlement_start_date != start or existing.settlement_end_date != end
                or existing.return_deduction_amount or billing_batch_id(db, existing.id) is not None
                or query.settlement_source(db, existing.id, lock=True)):
            raise HTTPException(409, f"请核对《{title}》原单是否为报社当月同额、未关联的中通应付单")
        statement = existing
    else:
        statement = _new_settlement(SettlementCreate(
            partner_id=batch.partner_id, entity_code="press", gross_amount=amount,
            settlement_start_date=start, settlement_end_date=end,
            notes=f"{batch.month} 中通《{title}》寄费", invoice_unit_price=None,
        ), db, user)
    log_operation(db, statement, user, "link_zto_billing", {
        "month": batch.month, "batch_id": batch.id, "publication": publication, "amount": amount,
    })
    return statement.id


def confirm(db: Session, user: User, month: str, request: ConfirmRequest) -> Batch:
    with transaction(db):
        # 与上传、关联渠道单据保持机构 → 批次 → 结算单的锁顺序。锁内再核对实际所属机构。
        partner_id = db.query(ZtoBillBatch.partner_id).filter_by(month=month).scalar_subquery()
        db.query(Partner.id).filter(Partner.id == partner_id).with_for_update().first()
        batch = query.require_batch(db, month, lock=True)
        payload = request.model_dump(mode="json")
        if batch.status == "confirmed" and batch.confirm_request == payload:
            return query.summary(db, batch)
        check_version(batch, request.version)
        if batch.warnings and not request.warning_reason:
            raise HTTPException(422, "请先与中通核实月汇总标签的账期，填写核实依据")
        partner = partner_for_update(db, batch.partner_id)
        if partner.name != batch.partner_name:
            raise HTTPException(409, "合作机构名称已变化，请重新上传并核对机构")
        preview = query.summary(db, batch)
        if preview.pending or not preview.total:
            raise HTTPException(409, f"尚有 {preview.pending} 条待核实费用，请逐笔处理后再月结")
        if preview.final_amount != preview.cbj_amount + preview.bs_amount or (
            preview.final_amount != preview.cbj_cost + preview.bs_cost + preview.mixed_cost
        ):
            raise HTTPException(409, "开票刊别或成本归属不完整，请核实明细")
        docs = query.documents(db, batch)
        if not docs:
            raise HTTPException(409, "缺少账单原件")
        for doc in docs:
            read_document(doc)
            doc.confirmed_digest = doc.digest
        _check_charges(*recompute(db, batch, lock=True))

        existing = {row.id: row for row in query.existing_payables(db, batch, lock=True)}
        chosen = [value for value in (request.cbj_settlement_id, request.bs_settlement_id) if value]
        if len(chosen) != len(set(chosen)) or set(chosen) != set(existing):
            raise HTTPException(409, "请逐一关联本月已有应付单，核查重复单据和未补齐周期的历史单据")
        batch.cbj_settlement_id = _payable(
            db, user, batch, "cbj", preview.cbj_amount, existing.get(request.cbj_settlement_id),
        )
        batch.bs_settlement_id = _payable(
            db, user, batch, "bs", preview.bs_amount, existing.get(request.bs_settlement_id),
        )
        batch.status = "confirmed"
        batch.confirmed_by = user.id
        batch.confirmed_at = datetime.now().replace(microsecond=0)
        batch.confirm_request = payload
        batch.version += 1
        audit(db, user, batch, "zto_confirm", cbj_settlement_id=batch.cbj_settlement_id,
              bs_settlement_id=batch.bs_settlement_id, amount=str(preview.final_amount),
              warning_reason=request.warning_reason)
        db.flush()
        return query.summary(db, batch)
