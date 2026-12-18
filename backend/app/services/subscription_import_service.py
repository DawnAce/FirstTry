"""邮局订报数据生成模块 · 导入版本流水（上传→解析→合并→校验→落库，不可变）。

一次上传一组来源文件即建一个新版本 V_n：
1. 原样落盘全部来源文件（含 SHA-256）。
2. 解析来源 A 和/或来源 B（1 月含仍有效的跨年邮局订阅）。
3. 合并（A 在前、B 追加），识别重复及分订。
4. 逐行拆地址、按当年实际订期计算月数、金额。
5. 三级校验；有 block → validation_failed，否则 validation_passed。
旧版不覆盖；激活新版时旧 active 置 superseded（见 subscription_service.activate_version）。
"""

from datetime import date
from typing import List, Optional, Tuple

import cpca
from sqlalchemy.orm import Session

from app.models import (
    SubscriptionBatch,
    SubscriptionBatchStatus,
    SubscriptionImportStatus,
    SubscriptionImportVersion,
    SubscriptionIssueLevel,
    SubscriptionRecord,
    SubscriptionSourceFile,
    SubscriptionValidationIssue,
)
from app.services import attachment_service
from app.services import subscription_calc_service as calc
from app.services import subscription_parser as parser
from app.services import subscription_service as batch_svc
from app.services import subscription_validation_service as validator
from app.services.subscription_postal_sync_service import existing_coverage

DEFAULT_REASON = "来源数据修正后重新导入"


def _cpca_split(addresses: List[str]) -> List[Tuple[Optional[str], Optional[str], Optional[str]]]:
    """批量拆 省/市/区（保留全名；直辖市 市=省），与黄金样本明细列一致。"""
    if not addresses:
        return []
    df = cpca.transform(addresses)
    out = []
    for i in range(len(addresses)):
        prov = df.iloc[i]["省"] or None
        city = df.iloc[i]["市"] or None
        dist = df.iloc[i]["区"] or None
        if city == "市辖区" and prov:
            city = prov
        out.append((prov, city, dist))
    return out


def _merge_rows(rows_a: List[parser.ParsedRow], rows_b: List[parser.ParsedRow]) -> List[parser.ParsedRow]:
    """A 全量在前 + B 追加（不静默去重；重复由校验层按 §6 阻断，操作员修源后重导）。"""
    return list(rows_a) + list(rows_b)


def _parse_source_files(
    files: List[Tuple[str, bytes]], role: str, batch: SubscriptionBatch
) -> parser.ParseResult:
    """按上传顺序解析同一来源的多份文件，并保留文件名用于问题定位。"""
    combined = parser.ParseResult()
    for filename, content in files:
        if role == "A":
            current = parser.parse_source_a(content, filename, batch.year, batch.start_month)
        else:
            current = parser.parse_source_b(content, filename, batch.year, batch.start_month)
        for row in current.rows:
            row.source_filename = filename
        for issue in current.issues:
            issue.sheet_or_file = (
                f"{filename} / {issue.sheet_or_file}" if issue.sheet_or_file else filename
            )
        combined.rows.extend(current.rows)
        combined.issues.extend(current.issues)
    return combined


def create_version(
    db: Session,
    batch: SubscriptionBatch,
    files: List[Tuple[str, str, bytes]],
    *,
    reason: Optional[str] = None,
    operator_id: Optional[int] = None,
) -> SubscriptionImportVersion:
    version = SubscriptionImportVersion(
        batch_id=batch.id,
        version_no=batch_svc.next_version_no(db, batch.id),
        status=SubscriptionImportStatus.parsing,
        reason=(reason or DEFAULT_REASON),
        uploaded_by=operator_id,
    )
    db.add(version)
    db.flush()

    source_files: dict[str, List[Tuple[str, bytes]]] = {"A": [], "B": []}
    for role, filename, content in files:
        stored = attachment_service.store_file(
            f"subscription/{batch.year}-{batch.start_month:02d}", filename, content
        )
        db.add(SubscriptionSourceFile(
            version_id=version.id, file_role=role,
            file_type=(filename.rsplit(".", 1)[-1].lower() if "." in filename else None),
            original_filename=filename, stored_path=stored,
            size=len(content), sha256=attachment_service.sha256_hex(content),
        ))
        if role in source_files:
            source_files[role].append((filename, content))

    all_issues: List[dict] = []

    pr_a = _parse_source_files(source_files["A"], "A", batch)
    pr_b = _parse_source_files(source_files["B"], "B", batch)
    all_issues.extend(_pi(i) for i in pr_a.issues + pr_b.issues)

    merged = _merge_rows(pr_a.rows, pr_b.rows)
    if not merged:
        all_issues.append({"level": "block", "code": "no_records",
                           "message": "本批次没有符合起投条件的邮局记录，请检查来源及订期"})
    year_end = date(batch.year, 12, 31)
    monthly_copies = [0] * 12
    terms: dict[tuple[str, str], dict] = {}

    # 批量拆地址。
    provs = _cpca_split([r.address or "" for r in merged])
    records: List[SubscriptionRecord] = []
    for row, (prov, city, dist) in zip(merged, provs):
        end = min(row.end_date or year_end, year_end)
        months = end.month - batch.start_month + 1
        amount = calc.compute_amount(row.copies, months, batch.unit_price)
        for index in range(batch.start_month - 1, end.month):
            monthly_copies[index] += row.copies or 0
        start_label = str(row.start_date)
        end_label = str(row.end_date) if row.end_date else row.term_label or "旧表无截止列"
        term = terms.setdefault((start_label, end_label), {
            "source_start": start_label, "source_end": end_label, "postal_end": str(end), "copies": 0,
        })
        term["copies"] += row.copies or 0
        if row.term_label == "-":
            all_issues.append({"level": "warn", "source": row.source_file_role, "row_no": row.source_row,
                               "sheet_or_file": row.source_filename, "code": "open_end",
                               "message": "终止日期为“-”，请确认长期投递，本次只报至本年 12 月 31 日"})
        record = SubscriptionRecord(
            version_id=version.id,
            name=row.name or "(未填写)", phone=row.phone or None,
            province=prov, city=city, district=dist,
            address=row.address or None, postal_code=row.postal_code or None,
            copies=int(row.copies) if row.copies else 0, months=months, amount=amount,
            region_name=parser.province_to_region(prov),
            source_channel=row.channel or None,
            remittance_name=row.remittance_name or None,
            remittance_date=row.remittance_date or None,
            source_file_role=row.source_file_role, source_row=row.source_row,
        )
        # 仅用于本轮校验生成可定位的文件名；原始文件关系由 source_files 持久化。
        record.source_filename = row.source_filename
        records.append(record)

    all_issues.extend(validator.validate_rows(records))

    db.add_all(records)
    db.flush()
    existing, conflicts, renewals = existing_coverage(db, batch, records, preview=True)
    all_issues.extend(conflicts)
    for it in all_issues:
        db.add(SubscriptionValidationIssue(
            version_id=version.id,
            level=SubscriptionIssueLevel(it["level"]),
            source=it.get("source"), sheet_or_file=it.get("sheet_or_file"),
            row_no=it.get("row_no"), field=it.get("field"), code=it.get("code"),
            message=it["message"],
        ))

    has_block = any(it["level"] == "block" for it in all_issues)
    version.status = (
        SubscriptionImportStatus.validation_failed if has_block
        else SubscriptionImportStatus.validation_passed
    )
    summary = calc.summarize(records)
    version.summary_json = {
        "total_count": summary["total_count"],
        "total_copies": summary["total_copies"],
        "total_amount": str(summary["total_amount"]),
        "region_count": summary["region_count"],
        "months": max((rec.months for rec in records), default=0),
        "monthly_copies": monthly_copies,
        "copy_months": sum(monthly_copies),
        "existing_deliveries": existing,
        "renewals": renewals,
        "last_issue_ranges": sorted(i["range_key"] for i in conflicts if i["code"] == "last_issue"),
        "existing_copies": sum(rec.copies for rec in records if str(rec.id) in existing),
        "terms": list(terms.values()),
        "review_notes": [
            f"{it['sheet_or_file']} 第 {it['row_no']} 行：{it['message']}"
            for it in all_issues if it["code"] in {"open_end", "split_subscription", "last_issue"}
        ],
        "from_a": len(pr_a.rows), "from_b": len(pr_b.rows),
        "issue_block": sum(1 for it in all_issues if it["level"] == "block"),
        "issue_warn": sum(1 for it in all_issues if it["level"] == "warn"),
        "issue_info": sum(1 for it in all_issues if it["level"] == "info"),
    }

    if batch.status == SubscriptionBatchStatus.draft:
        batch.status = SubscriptionBatchStatus.pending_validation

    db.commit()
    db.refresh(version)
    return version


def _pi(pi: parser.ParseIssue) -> dict:
    return {
        "level": pi.level, "source": pi.source, "sheet_or_file": pi.sheet_or_file,
        "row_no": pi.row_no, "field": pi.field_name, "code": pi.code, "message": pi.message,
    }
