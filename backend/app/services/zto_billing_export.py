"""按筛选导出中通核对表；不输出收件资料、原件名称和自由文本。"""
from collections import Counter
from collections.abc import Iterable
from decimal import Decimal
from io import BytesIO
import re

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from app.schemas.zto_billing import Batch, Line


_PUBLICATIONS = {"cbj": "中国经营报", "bs": "商学院", "mixed": "混寄"}
_KINDS = {"freight": "运费", "special": "特殊送货", "return": "退回到付", "other": "其他费用", "deduction": "账单扣减"}
_STATUS = {"normal": "一致", "pending": "待核实", "reviewed": "已核实"}
_DECISIONS = {"accept": "认可原值", "adjust": "调整金额", "deduct": "扣减运费"}
_RESPONSIBILITY = {"zto": "中通责任免运费", "non_zto": "非中通责任", "mixed": "混合责任"}
_METRICS = {
    "total": "核对条数", "pending": "待核实条数", "reviewed": "已核实条数",
    "original_amount": "原账金额", "calculated_amount": "复算金额", "expected_amount": "预计金额",
    "exempt_amount": "中通责任应扣减", "final_amount": "确认金额",
    "cbj_amount": "经营报开票金额", "bs_amount": "商学院开票金额",
    "cbj_cost": "经营报成本", "bs_cost": "商学院成本", "mixed_cost": "混寄成本",
}
_HEADERS = (
    "明细编号", "文件序号", "原工作表", "原表行号", "运单号（脱敏）", "核对状态", "费用类型", "实发日期",
    "原账金额", "复算金额", "差额", "预计金额", "中通责任应扣减", "确认金额",
    "开票刊物", "成本归属", "核实处理", "补发责任", "账单份本数", "实发份本数", "账单重量（克）", "预计重量（克）",
)
_NUMBER_FORMAT = '#,##0.00;[Red]-#,##0.00;0.00'
_HEADER_FILL = PatternFill("solid", fgColor="20476A")
_HEADER_FONT = Font(bold=True, color="FFFFFF")


def _tracking(value: str | None) -> str | None:
    if not value:
        return None
    if not re.fullmatch(r"[A-Za-z0-9]{10,}", value):
        return "****"
    return f"{value[:3]}****{value[-4:]}"


def _append(sheet: Worksheet, values: tuple, *, header: bool = False) -> None:
    cells = []
    for value in values:
        # 账单汇总可能超出 Excel 的 15 位有效数字，超出时按精确文本保留。
        if isinstance(value, Decimal) and len(value.normalize().as_tuple().digits) > 15:
            value = format(value, "f")
        cell = WriteOnlyCell(sheet, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
        elif isinstance(value, Decimal):
            cell.number_format = _NUMBER_FORMAT
        if header:
            cell.font = _HEADER_FONT
            cell.fill = _HEADER_FILL
            cell.alignment = Alignment(horizontal="center", vertical="center")
        cells.append(cell)
    sheet.append(cells)


def export_billing(batch: Batch, rows: Iterable[Line]) -> bytes:
    """全月数取批次快照，筛选数随明细只累计一次，未核实金额保持空白。"""
    workbook = Workbook(write_only=True)
    summary = workbook.create_sheet("对账汇总")
    details = workbook.create_sheet("核对明细")
    summary.freeze_panes = "B3"
    for column in "ABC":
        summary.column_dimensions[column].width = 25
    details.freeze_panes = "F2"
    for index, label in enumerate(_HEADERS, 1):
        details.column_dimensions[get_column_letter(index)].width = max(15, 2 * len(label) + 5)
    _append(details, _HEADERS, header=True)
    selected = Counter()
    for row in rows:
        source = row.source
        publication = row.review.publication if row.review else source.publication if source else None
        cost = row.review.cost_publication if row.review else row.cost_publication
        selected["total"] += 1
        selected[row.status] += 1
        if source:
            selected["original_amount"] += source.amount
        for field in ("calculated_amount", "expected_amount", "exempt_amount", "final_amount"):
            selected[field] += getattr(row, field) or 0
        if row.final_amount is not None:
            if publication:
                selected[f"{publication}_amount"] += row.final_amount
            if cost:
                selected[f"{cost}_cost"] += row.final_amount
        # 只使用模板已知的表名和受控枚举。来源外的运单仅留内部明细编号。
        sheet = source.sheet if source and source.sheet in {"经营报", "中国经营报", "商学院"} else None
        _append(details, (
            row.id, source.file_index + 1 if source else None, sheet, source.row if source else None,
            _tracking(row.tracking_no or (source.tracking_no if source else None)), _STATUS[row.status],
            _KINDS[source.kind] if source else "账单缺行", row.shipped_date,
            source.amount if source else None, row.calculated_amount, row.difference, row.expected_amount,
            row.exempt_amount, row.final_amount, _PUBLICATIONS.get(publication), _PUBLICATIONS.get(cost),
            _DECISIONS[row.review.decision] if row.review else None, _RESPONSIBILITY.get(row.responsibility),
            source.quantity if source else None, sum(item.quantity for item in row.contents) if row.contents else None,
            source.weight_g if source else None, row.expected_weight_g,
        ))
    details.auto_filter.ref = f"A1:{get_column_letter(len(_HEADERS))}{selected['total'] + 1}"
    status = "已确认" if batch.status == "confirmed" else "核对中"
    _append(summary, ("中通运费核对", batch.month, status), header=True)
    _append(summary, ("核对项目（金额为元）", "全月", "本次筛选"), header=True)
    for key, label in _METRICS.items():
        monthly = getattr(batch, key)
        filtered = Decimal(selected[key]) if isinstance(monthly, Decimal) else selected[key]
        _append(summary, (label, monthly, filtered))
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
