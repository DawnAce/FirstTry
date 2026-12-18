"""订报转投 → 投递明细(PostalDelivery) 汇入（方向 B）。

版本「设为有效」时，把该版有效明细写进 PostalDelivery，成为该月起投名单的真源。

* 投递单位：省→集订分送映射，**北京兜底**（查不到本省专属单位即归「北京集订分送」）。
* 编号：订报无天然编号 → 年内流水自增（max 现有数字编号 +1）。
* 幂等：同批次仍可维护的订户原位更新，保留 ``PostalDelivery.id / delivery_no``；新版
  已移除的订户只归档。已经截断或归档的历史不由名单重传恢复。
"""

import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import (
    Partner,
    PartnerType,
    OrderItem,
    PostalAddressChange,
    PostalDelivery,
    PostalDeliverySourceType,
    SubscriptionBatch,
    SubscriptionImportVersion,
    SubscriptionRecord,
)
from app.services.postal_delivery_service import next_delivery_number, postal_recipient_on
from app.services.postal_renewal_service import generate_renewals, list_renewals, verified_last_issues
from app.services.subscription_validation_service import record_key
from app.services.subscription_calc_service import postal_end
from app.services.subscription_parser import province_to_region

FALLBACK_UNIT_NAME = "北京集订分送"   # 全国兜底：无本省专属集订分送时归此


def _distribution_map(db: Session) -> dict:
    rows = (
        db.query(Partner.name, Partner.id)
        .filter(Partner.partner_type == PartnerType.distribution)
        .all()
    )
    return {name: pid for name, pid in rows}


def resolve_distribution_unit(db: Session, province: Optional[str], _cache: Optional[dict] = None) -> Optional[int]:
    """省份 → 集订分送单位 id：本省有专属单位则用之，否则归「北京集订分送」（全国兜底）。"""
    dist_map = _cache if _cache is not None else _distribution_map(db)
    region = province_to_region(province)
    if region and f"{region}集订分送" in dist_map:
        return dist_map[f"{region}集订分送"]
    return dist_map.get(FALLBACK_UNIT_NAME)


def _parse_remittance_date(raw: Optional[str]) -> Optional[date]:
    """从「20260316到账9860.48」这类原文里取前导 8 位日期；取不出返回 None。"""
    if not raw:
        return None
    m = re.match(r"\s*(\d{8})", raw)
    if not m:
        return None
    s = m.group(1)
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except ValueError:
        return None


def _renewal_plan(
    db: Session, rec: SubscriptionRecord, start: date, end: date, cache: dict,
) -> list[dict]:
    """只接续同一收件人、地址、份数且逐月无缝的订单。按起始月批量复用待续投结果。"""
    plan = []
    cursor = start
    while cursor <= end:
        month = cursor.strftime("%Y-%m")
        if month not in cache:
            candidates = defaultdict(list)
            for row in list_renewals(db, month)["rows"]:
                if row["product"] == "中国经营报":
                    candidates[record_key(row["recipient_name"], row["recipient_phone"])].append(row)
            cache[month] = candidates
        matches = cache[month].get(record_key(rec.name, rec.phone), [])
        if not matches:
            if plan:
                raise ValueError("续订不能完整覆盖报订范围")
            return []
        if len(matches) != 1:
            raise ValueError("存在多个可能的续投目标")
        row = matches[0]
        if (row["status"] != "pending" or not rec.phone or row["copies"] != rec.copies
                or row["proposed_start_date"] != cursor or cursor.day != 1
                or not cursor <= row["proposed_end_date"] <= end
                or "".join((row["recipient_address"] or "").split()) != "".join((rec.address or "").split())):
            raise ValueError("待续投订单的收件信息、份数或订期不一致")
        plan.append({
            "record_id": rec.id, "source_row": rec.source_row, "target_id": row["fulfillment_target_id"],
            "order_id": row["order_id"], "order_code": row["order_code"],
            "order_start": str(row["entitlement_start_date"]), "order_end": str(row["entitlement_end_date"]),
            "start": str(cursor), "end": str(row["proposed_end_date"]), "copies": row["copies"],
        })
        cursor = row["proposed_end_date"] + timedelta(days=1)
    return plan


def _apply_renewals(db: Session, version: SubscriptionImportVersion, operator_id: Optional[int]) -> int:
    """复用续投的订单锁、状态、刊期及地址版本校验；结果有变化时由激活事务整体回滚。"""
    summary = version.summary_json or {}
    plans = summary.get("renewals", [])
    if not plans or version.batch.active_version_id == version.id:
        return 0
    monthly = defaultdict(dict)
    for plan in plans:
        monthly[plan["start"][:7]][plan["target_id"]] = plan
    expected = {key: list(ids) for key, ids in summary["existing_deliveries"].items()}
    for month, targets in sorted(monthly.items()):
        result = generate_renewals(
            db, target_month=month, fulfillment_target_ids=list(targets), confirm_period_mismatch=True,
            operator_id=operator_id, commit=False,
        )
        if result["skipped"] or len(result["created"]) != len(targets):
            raise HTTPException(409, "待续投记录已变化，请重新上传并核对订期")
        item_ids = [delivery.order_item_id for delivery in result["created"]]
        items = {item.id: item for item in db.query(OrderItem).filter(OrderItem.id.in_(item_ids))
                 .populate_existing().with_for_update()}
        for delivery in result["created"]:
            plan = targets[delivery.fulfillment_target_id]
            item = items[delivery.order_item_id]
            if (str(item.coverage_start_date) != plan["order_start"] or str(item.coverage_end_date) != plan["order_end"]
                    or delivery.order_id != plan["order_id"] or str(delivery.coverage_start_date) != plan["start"]
                    or str(delivery.coverage_end_date) != plan["end"] or delivery.copies != plan["copies"]):
                raise HTTPException(409, "续投范围与预览不一致，请重新上传并核对订期")
            expected.setdefault(str(plan["record_id"]), []).append(delivery.id)
    version.summary_json = {**summary, "existing_deliveries": expected}
    return len(plans)


def existing_coverage(
    db: Session, batch: SubscriptionBatch, records: list[SubscriptionRecord], *,
    lock: bool = False, preview: bool = False,
) -> tuple[dict[str, list[int]], list[dict], list[dict]]:
    """独立台账只读核对。整段已经登记的行保留在文件内，确认后跳过重复建账。"""
    start = date(batch.year, batch.start_month, 1)
    names = {rec.name.strip() for rec in records if not rec.excluded}
    if not names:
        return {}, [], []
    query = db.query(PostalDelivery).filter(
        PostalDelivery.subscription_batch_id.is_(None),
        PostalDelivery.year == batch.year,
        PostalDelivery.is_archived.is_(False),
        PostalDelivery.coverage_end_date >= start,
        PostalDelivery.coverage_start_date <= date(batch.year, 12, 31),
        func.trim(PostalDelivery.recipient_name).in_(names),
    ).order_by(PostalDelivery.coverage_start_date, PostalDelivery.id)
    rows = (query.populate_existing().with_for_update() if lock else query).all()
    last_issues = verified_last_issues(db, rows, batch.year, lock=lock)
    changes = db.query(PostalAddressChange).filter(
        PostalAddressChange.postal_delivery_id.in_([row.id for row in rows]),
        PostalAddressChange.applied_to_order.is_(True),
    )
    by_delivery = defaultdict(list)
    for change in (changes.populate_existing().with_for_update() if lock else changes):
        by_delivery[change.postal_delivery_id].append(change)
    by_reader = defaultdict(list)
    for row in rows:
        if "商学院" in (row.product or ""):
            continue
        name, phone, address, _ = postal_recipient_on(row, row.coverage_start_date, by_delivery[row.id])
        by_reader[record_key(name, phone)].append((row, address))

    matched: dict[str, list[int]] = {}
    issues = []
    renewals = []
    cache = {}
    used: set[int] = set()
    claimed_targets: set[int] = set()
    for rec in records:
        if rec.excluded:
            continue
        end = postal_end(batch.year, batch.start_month, rec.months)
        key = record_key(rec.name, rec.phone)
        candidates = [(row, address) for row, address in by_reader.get(key, [])
                      if row.coverage_start_date <= end]
        cursor = start
        ids = []
        for row, address in candidates:
            if (row.id in used or row.slot_status != "normal" or not row.coverage_end_date
                    or row.coverage_start_date != cursor or row.coverage_end_date < cursor
                    or row.copies != rec.copies or not address
                    or "".join(address.split()) != "".join((rec.address or "").split())):
                break
            ids.append(row.id)
            covered_through = row.coverage_end_date
            item = last_issues.get(row.id)
            if item is not None:
                covered_through = postal_end(batch.year, row.coverage_end_date.month, 1)
                issues.append({
                    "level": "warn", "source": rec.source_file_role, "row_no": rec.source_row,
                    "sheet_or_file": getattr(rec, "source_filename", ""), "code": "last_issue",
                    "range_key": [rec.id, row.id, item.id, str(item.coverage_start_date), str(item.coverage_end_date),
                                  str(row.coverage_start_date), str(covered_through)],
                    "message": (f"订单正式订期 {item.coverage_start_date} 至 {item.coverage_end_date}，"
                                f"邮局拟登记 {row.coverage_start_date} 至 {covered_through}。"
                                "本月最后一期已覆盖，沿用原投递段。"),
                })
            cursor = covered_through + timedelta(days=1)
        detail = "请核对各段订期、份数、地址和停投状态"
        if len(ids) == len(candidates) and preview and cursor <= end and rec.source_file_role == "B":
            try:
                plan = _renewal_plan(db, rec, cursor, end, cache)
                if plan:
                    targets = {row["target_id"] for row in plan}
                    if claimed_targets.intersection(targets):
                        raise ValueError("多行指向同一待续投目标")
                    claimed_targets.update(targets)
                    renewals.extend(plan)
                    cursor = end + timedelta(days=1)
                elif not ids:
                    continue
            except ValueError as exc:
                detail = f"{exc}，请在待续投核对 {cursor:%Y-%m}"
        elif not candidates:
            continue
        if len(ids) == len(candidates) and cursor == end + timedelta(days=1):
            if ids:
                used.update(ids)
                matched[str(rec.id)] = ids
        else:
            numbers = "、".join(f"{row.year}-{row.delivery_no}" for row, _ in candidates[:5])
            issues.append({
                "level": "block", "source": rec.source_file_role, "row_no": rec.source_row,
                "sheet_or_file": getattr(rec, "source_filename", ""), "code": "postal_overlap",
                "message": f"投递核对 {numbers}：{detail}，再上传",
            })
    return matched, issues, renewals


def _verify_existing(
    db: Session, batch: SubscriptionBatch, records: list[SubscriptionRecord], *, lock: bool,
) -> set[int]:
    if not records:
        return set()
    summary = records[0].version.summary_json or {}
    expected = summary.get("existing_deliveries")
    if expected is None:  # 旧版未记录批外台账快照。
        return set()
    current, issues, _ = existing_coverage(db, batch, records, lock=lock)
    actual_ends = sorted(i["range_key"] for i in issues if i["code"] == "last_issue")
    if (current != expected or any(i["level"] == "block" for i in issues)
            or actual_ends != summary.get("last_issue_ranges", [])):
        raise HTTPException(409, "已登记投递与预览不一致，请核对台账并重新上传名单。")
    return {int(key) for key in current}


def _term_key(batch: SubscriptionBatch, rec: SubscriptionRecord) -> tuple[tuple[str, str], date]:
    return record_key(rec.name, rec.phone), postal_end(batch.year, batch.start_month, rec.months)


def check_postal_export(
    db: Session, batch: SubscriptionBatch, records: list[SubscriptionRecord], *, lock: bool = False,
) -> None:
    """按实际截止日逐段校验，避免将正常短订当作停投或恢复已截断的投递。"""
    existing = _verify_existing(db, batch, records, lock=lock)
    planned = (records[0].version.summary_json or {}).get("planned_ends", {}) if records else {}
    query = db.query(PostalDelivery).filter(
        PostalDelivery.subscription_batch_id == batch.id,
    ).order_by(PostalDelivery.id)
    if lock:
        query = query.populate_existing().with_for_update()
    by_reader = defaultdict(list)
    for row in query:
        by_reader[record_key(row.recipient_name, row.recipient_phone)].append(row)
    conflicts = []
    for rec in records:
        if rec.excluded or rec.id in existing:
            continue
        key, end = _term_key(batch, rec)
        candidates = by_reader[key]
        if any(not row.is_archived and row.slot_status in ("normal", "gift_kept")
               and planned.get(str(row.id), end.isoformat()) == end.isoformat()
               and row.coverage_end_date == end and row.copies == rec.copies
               and row.coverage_start_date == date(batch.year, batch.start_month, 1)
               for row in candidates):
            continue
        conflicts.append("、".join(f"{row.year}-{row.delivery_no}" for row in candidates)
                         or f"来源第 {rec.source_row} 行")
    if conflicts:
        examples = "、".join(conflicts[:5])
        title = "投至年底的订报名单" if all(postal_end(batch.year, batch.start_month, r.months).month == 12
                                      for r in records) else "订报名单"
        raise HTTPException(409, f"{title}中有 {len(conflicts)} 条与台账订期、份数或投递状态不符"
                            f"（{examples}）。请核对邮局手续，修正名单后重新上传、设为有效并生成。")


def _apply_record(
    delivery: PostalDelivery,
    rec,
    *,
    batch_id: int,
    year: int,
    coverage_start: date,
    coverage_end: date,
    distribution_unit_id: Optional[int],
) -> None:
    """把当前版本字段写入既有/新建投递记录；身份字段 id、delivery_no 保持不变。"""
    delivery.year = year
    delivery.subscription_batch_id = batch_id
    delivery.is_archived = False
    delivery.source_type = PostalDeliverySourceType.subscription_generated
    delivery.recipient_name = rec.name or "(未填写)"
    delivery.recipient_phone = rec.phone or None
    delivery.recipient_province = rec.province or None
    delivery.recipient_city = rec.city or None
    delivery.recipient_district = rec.district or None
    delivery.recipient_address = rec.address or "(未填写)"
    delivery.recipient_postal_code = rec.postal_code or None
    delivery.product = "中国经营报"
    delivery.copies = int(rec.copies or 0)
    delivery.amount = rec.amount if rec.amount is not None else None
    delivery.coverage_start_date = coverage_start
    delivery.coverage_end_date = coverage_end
    delivery.source_channel = rec.source_channel or None
    delivery.distribution_unit_id = distribution_unit_id
    delivery.remittance_name = rec.remittance_name or None
    delivery.remittance_date = _parse_remittance_date(rec.remittance_date)


def sync_version_to_postal(
    db: Session, version: SubscriptionImportVersion, previous_ends: dict[str, str],
    operator_id: Optional[int] = None,
) -> dict:
    """把有效版本原位同步到 PostalDelivery；不 commit，由调用方掌控事务。"""
    batch = version.batch
    year = batch.year
    month = batch.start_month
    coverage_start = date(year, month, 1)
    renewed = _apply_renewals(db, version, operator_id)
    existing = _verify_existing(db, batch, version.records, lock=True)

    # 锁住本批次旧记录，防止两个激活动作同时分配编号或互相覆盖。
    old = (
        db.query(PostalDelivery)
        .filter(PostalDelivery.subscription_batch_id == batch.id)
        .order_by(PostalDelivery.id)
        .populate_existing()
        .with_for_update()
        .all()
    )
    # 按上次激活时的计划止日识别后来的人工作废/截断。旧版本统一投至年底。
    by_term = {}
    by_reader = defaultdict(list)
    protected_ids = set()
    protected_keys = set()
    planned = {}
    for delivery in old:
        key = record_key(delivery.recipient_name, delivery.recipient_phone)
        end = date.fromisoformat(previous_ends.get(str(delivery.id), f"{year}-12-31"))
        planned[str(delivery.id)] = end.isoformat()
        if (delivery.is_archived or delivery.slot_status != "normal"
                or (delivery.coverage_end_date and delivery.coverage_end_date != end)):
            protected_ids.add(delivery.id)
            protected_keys.add(key)
        else:
            by_term[key, end] = delivery
            by_reader[key].append(delivery)

    dist_cache = _distribution_map(db)
    seq = next_delivery_number(db, year)
    created = 0
    updated = 0
    skipped_protected = 0
    matched_ids: set[int] = set()
    synced = []
    pending = [rec for rec in version.records if not rec.excluded and rec.id not in existing]
    # 先保留截止日相同的分订，防止重传换序或新增一段时串用原有投递编号。
    reserved = {_term_key(batch, rec) for rec in pending}
    for rec in pending:
        key, coverage_end = _term_key(batch, rec)
        delivery = by_term.get((key, coverage_end))
        if delivery is None:
            if key in protected_keys:
                skipped_protected += 1
                continue
            delivery = next((row for row in by_reader[key] if row.id not in matched_ids
                             and (key, row.coverage_end_date) not in reserved), None)
        if delivery is None:
            delivery = PostalDelivery(
                year=year,
                delivery_no=str(seq),
                created_by=operator_id,
            )
            db.add(delivery)
            seq += 1
            created += 1
        else:
            matched_ids.add(delivery.id)
            updated += 1
        synced.append(delivery)
        _apply_record(
            delivery,
            rec,
            batch_id=batch.id,
            year=year,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            distribution_unit_id=resolve_distribution_unit(db, rec.province, dist_cache),
        )

    for delivery in old:
        if delivery.id not in matched_ids and delivery.id not in protected_ids:
            delivery.is_archived = True

    db.flush()
    for delivery in synced:
        planned[str(delivery.id)] = delivery.coverage_end_date.isoformat()
    version.summary_json = {**(version.summary_json or {}), "planned_ends": planned}

    # skipped_sent 恒为 0：月度批次冻结层已移除，保留字段仅为响应结构兼容。
    result = {
        "created": created,
        "updated": updated,
        "archived": sum(1 for delivery in old if delivery.is_archived),
        "replaced": len(old),  # 兼容既有调用方：本次处理的上一版记录数。
        "skipped_sent": 0,
    }
    if renewed:
        result["renewed"] = renewed
    if existing:
        result["existing"] = len(existing)
    if skipped_protected:
        result["skipped_protected"] = skipped_protected
        result["warnings"] = [f"本批次有 {skipped_protected} 条台账已转投、停投、顶替或归档，未被重传名单覆盖。"]
    return result
