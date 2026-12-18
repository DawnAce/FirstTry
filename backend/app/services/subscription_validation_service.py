"""邮局订报数据生成模块 · 三级校验 + 对账（文档 §7）。

在解析后的行上跑规则，产出问题（block/warn/info）。有 block → 禁止生成。
对账：来源A 明细汇总与来源B 统计口径交叉核对（不一致给警告）。
"""

import re
from collections import defaultdict
from typing import List, Optional

_PHONE_RE = re.compile(r"^\+?\d[\d\-\s]{5,20}$")
_POSTAL_RE = re.compile(r"^\d{6}$")


def record_key(name: Optional[str], phone: Optional[str]) -> tuple[str, str]:
    """校验和台账同步共用相同的收件人标识。"""
    normalized_name = " ".join((name or "").casefold().split())
    normalized_phone = "".join(ch for ch in (phone or "") if ch.isdigit())
    return normalized_name, normalized_phone


def _issue(level, message, *, source="A", row_no=None, field="", code="", sheet=""):
    return {
        "level": level, "source": source, "sheet_or_file": sheet,
        "row_no": row_no, "field": field, "code": code, "message": message,
    }


def validate_rows(rows: List, summary_b: Optional[dict] = None,
                  dedup_fields=("name", "phone")) -> List[dict]:
    """对解析行做三级校验，返回问题 dict 列表。

    rows: 已补 region_name / months / amount 的行对象（含 source_row / province 等属性）。
    """
    issues: List[dict] = []
    seen = defaultdict(dict)

    for r in rows:
        row_no = getattr(r, "source_row", None)
        src = getattr(r, "source_file_role", None) or "A"
        sheet = getattr(r, "source_filename", "") or ""

        # 阻断：份数非正。
        copies = getattr(r, "copies", None)
        if not copies or int(copies) <= 0:
            issues.append(_issue("block", f"份数非正数：{copies!r}", source=src, row_no=row_no, field="copies", code="copies_non_positive", sheet=sheet))

        # 阻断：订阅月数缺失/非正（金额算不出）。
        months = getattr(r, "months", None)
        if not months or int(months) <= 0:
            issues.append(_issue("block", f"订阅月数缺失或非正：{months!r}", source=src, row_no=row_no, field="months", code="months_invalid", sheet=sheet))

        # 阻断：地址无法识别（规范化后省份仍空）。
        if not (getattr(r, "province", "") or getattr(r, "region_name", "")):
            issues.append(_issue("block", "地址无法识别省/地区", source=src, row_no=row_no, field="address", code="address_unresolved", sheet=sheet))

        # 警告：电话格式可疑。
        phone = getattr(r, "phone", "")
        if phone and not _PHONE_RE.match(phone):
            issues.append(_issue("warn", f"电话格式可疑：{phone}", source=src, row_no=row_no, field="phone", code="phone_suspicious", sheet=sheet))

        # 警告：邮编格式可疑。
        postal = getattr(r, "postal_code", "")
        if postal and not _POSTAL_RE.match(postal):
            issues.append(_issue("warn", f"邮编格式可疑：{postal}", source=src, row_no=row_no, field="postal_code", code="postal_suspicious", sheet=sheet))

        # 同址分订只允许不同的实际报订截止月份。跨文件同一期限仍阻断。
        key = tuple((getattr(r, f, "") or "").strip() for f in dedup_fields)
        if dedup_fields == ("name", "phone"):
            key = record_key(*key)
        if not any(key):
            continue
        entries = seen[key]
        address = (getattr(r, "address", "") or "").strip()
        if entries:
            previous_row, previous_file, previous_address = entries.get(months, next(iter(entries.values())))
            location = f"{previous_file} 第 {previous_row} 行" if previous_file else f"第 {previous_row} 行"
            if months not in entries and phone and address and address == previous_address:
                issues.append(_issue(
                    "warn", f"与{location}同址分订，截止月不同，请确认两行份数相加",
                    source=src, row_no=row_no, field="months", code="split_subscription", sheet=sheet,
                ))
            else:
                issues.append(_issue(
                    "block", f"重复订户（{'+'.join(dedup_fields)}）：与{location}重复",
                    source=src, row_no=row_no, field="+".join(dedup_fields), code="duplicate_subscriber", sheet=sheet,
                ))
        entries.setdefault(months, (row_no, sheet, address))

    # 对账：来源A 份数 vs 来源B 统计份数（B 存在时）。
    if summary_b and summary_b.get("total_copies"):
        a_copies = sum(int(getattr(r, "copies", 0) or 0) for r in rows)
        b_copies = int(summary_b["total_copies"])
        if a_copies != b_copies:
            issues.append(_issue(
                "warn", f"来源A 份数({a_copies}) 与来源B 统计份数({b_copies}) 不一致，请核对",
                source="B", code="cross_source_copies_mismatch",
            ))

    return issues
