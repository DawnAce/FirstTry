"""两刊中通月度寄费明细。只输出核对字段，避免传播原表中的收件资料。"""
import re
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO
from itertools import chain
from typing import Iterator, Literal

import cpca
from fastapi import HTTPException
from openpyxl import load_workbook
from openpyxl.worksheet._read_only import ReadOnlyWorksheet
from pydantic import BaseModel, Field

from app.services.address_service import normalize_address


Publication = Literal["cbj", "bs"]
BillKind = Literal["freight", "special", "return", "other", "deduction"]


class BillRow(BaseModel):
    file_index: int = 0
    sheet: str
    row: int
    publication: Publication
    tracking_no: str | None
    shipped_date: date | None
    date_from_heading: bool = False
    issue_no: str | None = None
    province: str | None
    quantity: int | None = None
    weight_g: Decimal | None
    amount: Decimal
    kind: BillKind
    flags: list[str] = Field(default_factory=list)
    publication_hint: Literal["cbj", "bs", "mixed"] | None = None
    billing_warning: str | None = None


_PROVINCES = {
    re.sub(r"(?:壮族|回族|维吾尔)?自治区$|特别行政区$|[省市]$", "", item.name): item.name
    for item in cpca.ad_2_addr_dict.values() if item.rank == 0
}
_PROVINCES["内蒙"] = "内蒙古自治区"


def _localities() -> dict[str, str | None]:
    """沿用地址服务同一行政区划库。跨省重名的市、区县不能单独证明省份。"""
    provinces = {p.adcode[:2]: p.name for p in cpca.ad_2_addr_dict.values() if p.rank == 0}
    locations: dict[str, str | None] = {}
    for area in cpca.ad_2_addr_dict.values():
        if not area.rank or area.name in {"市辖区", "县"}:
            continue
        province = provinces[area.adcode[:2]]
        short = re.sub(r"(?:市|区|县|盟|地区)$", "", area.name)
        for name in {short, area.name}:
            if len(name) >= 2 and locations.setdefault(name, province) != province:
                locations[name] = None
    return locations


_LOCATIONS = _localities()
_PREFIX_LENGTHS = sorted({len(name) for name in _LOCATIONS}, reverse=True)
_NON_LOCATION_SUFFIX = ("路", "街", "巷", "大道", "大学", "中学")


def province_from_address(address: str | None) -> str | None:
    """优先省级前缀，其次查唯一的市、区县；仅有校名、路名的交人工核对。"""
    clean = re.sub(r"\s+", "", address or "")
    clean = re.sub(r"^(?:[0-9]{6}[，,、：:-]?)?(?:中国)?", "", clean)
    if not clean:
        return None
    for prefix, province in _PROVINCES.items():
        if clean.startswith(prefix):
            if not clean[len(prefix):].startswith((*_NON_LOCATION_SUFFIX, "区", "县")):
                return province
            break
    for length in _PREFIX_LENGTHS:
        name = clean[:length]
        if length <= len(clean) and name in _LOCATIONS and not clean[length:].startswith(_NON_LOCATION_SUFFIX):
            return _LOCATIONS[name]

    # 带有收件说明等前缀时，须能在原文回查地址助手识别的完整城市或区县。
    result = normalize_address(clean)
    province = result["province"]
    if not province or province in clean:
        return province
    city = result["city"] or ""
    city_name = city if city.endswith(("州", "盟", "地区")) else city + "市"
    for name in (city_name, result["district"]):
        if name and name in clean and _LOCATIONS.get(name) == province:
            return province
    return None


_SHEETS: dict[str, Publication] = {"经营报": "cbj", "中国经营报": "cbj", "商学院": "bs"}
_YEAR_MONTH = r"(?P<year>\d{4}|\d{2})年(?P<month>\d{1,2})月"
_CBJ = re.compile(
    _YEAR_MONTH + r"(?:(?P<day>\d{1,2})日)?(?:(?P<issue>\d{1,9})期)?"
    r"(?:中国)?经营报(?:整月赠报)?(?:发货表|邮寄费明细)"
)
_BS = re.compile(r"商学院" + _YEAR_MONTH + r"刊?邮寄费明细")
_TOTALS = {"合计", "小计", "总计", "共计"}


def _text(value: object) -> str:
    return re.sub(r"\s+", "", str(value)) if value is not None else ""


@dataclass
class _Row:
    sheet: str
    number: int
    cells: list
    formulas: dict[int, str]

    def error(self, message: str) -> HTTPException:
        return HTTPException(422, f"{self.sheet}第 {self.number} 行：{message}")

    def money(self, column: int) -> Decimal:
        result = _number(self.cells[column])
        if result is None:
            raise self.error("请核对金额，金额不能为空，最多十位整数、两位小数")
        return result

    def check_sum(self, index: int, column: str, first: int, last: int, after: int) -> None:
        if index not in self.formulas:
            return
        formula = self.formulas[index]
        match = re.fullmatch(rf"=SUM\({column}(\d+):{column}(\d+)\)", formula)
        # 原表月合计有时从末段的地址文本或空行起算，数值必须恰好覆盖本段。
        if not match or not (after < int(match[1]) <= first <= last <= int(match[2]) < self.number):
            raise self.error("合计公式范围未准确覆盖本段，请核对原表")


def _records(sheet: ReadOnlyWorksheet, cached: ReadOnlyWorksheet) -> Iterator[_Row]:
    # 部分编辑器保存的 dimension 已过时，读取到物理末行以免漏掉后录入的费用。
    sheet.reset_dimensions()
    cached.reset_dimensions()
    pairs = zip(sheet.iter_rows(), cached.iter_rows(), strict=True)
    for n, (raw, values) in enumerate(pairs, 1):
        row = _Row(sheet.title, n, [None] * 7, {})
        for i, (original, cell) in enumerate(zip(raw, values, strict=True)):
            if original.data_type == "f":
                if cell.value is None:
                    raise row.error("公式缺少缓存结果，请在 Excel 中重新计算并保存")
                if i not in {2, 4, 5} or not isinstance(original.value, str):
                    raise row.error("请将模板以外的公式转为核实后的值")
                row.formulas[i] = _text(original.value).upper().replace("$", "")
            if cell.data_type == "e":
                raise row.error("存在公式错误，请核对原表后重新保存")
            if not _text(cell.value):
                continue
            if i >= len(row.cells):
                raise row.error("备注栏后存在无法识别的内容，请按原表核对")
            if cell.data_type == "n":
                if i == 0 and cell.number_format.split(";")[0].split(".")[0].count("0") > len(str(cell.value)):
                    raise row.error("运单号使用数字格式补零，请按原始单号以文本格式重新填写")
                if i in (2, 3, 4, 5) and "%" in cell.number_format:
                    raise row.error("份本数、重量及金额不能使用百分比格式，请核对后上传")
            row.cells[i] = cell.value
        if any(value is not None for value in row.cells) or row.formulas:
            yield row


def _number(value: object) -> Decimal | None:
    # 不通过 float 二次运算，不对超精度的值进行四舍五入。
    text = str(value).strip()
    if not re.fullmatch(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", text):
        return None
    number = Decimal(text.replace(",", ""))
    if abs(number) >= 10**10 or number != number.quantize(Decimal("0.01")):
        return None
    return number


@dataclass
class _Section:
    label: str
    day: date | None = None
    issue_no: str | None = None
    total: Decimal = Decimal(0)
    total_row: int = 0
    billing_warning: str | None = None


def _heading(row: _Row, publication: Publication, month: str) -> _Section:
    title = _text(row.cells[0]).replace("《", "").replace("》", "")
    if any(x is not None for x in row.cells[1:]) or row.formulas:
        raise row.error("分段标题存在额外内容，请核对模板")
    if publication == "bs" and title == "补寄":
        return _Section("补寄")
    match = (_CBJ if publication == "cbj" else _BS).fullmatch(title)
    if not match:
        raise row.error("未识别刊名及账期，请保留原表分段标题")
    year = int(match["year"]) + (2000 if len(match["year"]) == 2 else 0)
    month_no = int(match["month"])
    if f"{year:04d}-{month_no:02d}" != month:
        raise row.error("账单月份与选定月份不符，请分月核对")
    if publication == "bs":
        return _Section(f"{month_no}月刊", issue_no=month)
    try:
        day = date(year, month_no, int(match["day"])) if match["day"] else None
    except ValueError:
        raise row.error("分段日期无效，请核对刊期") from None
    issue = match["issue"]
    return _Section(f"{issue}期" if issue else f"{month_no}月整月", day, issue)


def _tracking(value: object, row: _Row) -> str | None:
    if isinstance(value, (int, float)):
        if isinstance(value, bool) or not float(value).is_integer() or not 0 <= value < 10**15:
            raise row.error("数值型运单号可能已丢失精度，请按原始单号以文本格式重新填写")
        value = int(value)
    text = _text(value).upper()
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?E[+-]?[0-9]+", text):
        raise row.error("运单号为科学计数法，请按原始单号以文本格式重新填写")
    return text if re.fullmatch(r"(?:[A-Z]{1,4})?[0-9]{10,24}", text) else None


def _quantity(value: object, flags: list[str]) -> int | None:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,9}(?:\s*[+＋]\s*[0-9]{1,9})*", text):
        return None
    parts = re.split(r"[+＋]", text)
    if len(parts) > 1:
        flags.append("份本数含多个分项，请核对合寄内容")
    total = sum(int(v) for v in parts)
    return total if 0 < total <= 2_147_483_647 else None


def _weight(row: _Row, quantity: int | None) -> Decimal | None:
    weight = _number(row.cells[4])
    if row.cells[4] is not None and weight is None:
        raise row.error("重量须以克填写，最多十位整数、两位小数")
    if 4 in row.formulas:
        multiplier = re.fullmatch(rf"=([0-9]{{1,10}}(?:\.[0-9]{{1,2}})?)\*D{row.number}", row.formulas[4])
        if not multiplier or not quantity or weight != Decimal(multiplier[1]) * quantity:
            raise row.error("重量公式或缓存值与本行数量不符，请核对后重新保存")
    return weight if weight and weight > 0 else None


def _publication_hint(note: str) -> Literal["cbj", "bs", "mixed"] | None:
    cbj = "经营报" in note or "中经报" in note or "报纸" in note
    bs = "商学院" in note
    if cbj and bs:
        return "mixed"
    if cbj:
        return "cbj"
    return "bs" if bs else None


def _detail(row: _Row, publication: Publication, section: _Section) -> BillRow:
    if row.formulas.keys() - {4}:
        raise row.error("明细行只支持原表重量公式，请逐项核对金额及地址")
    number, _, address, count, _, _, note = row.cells
    if address is not None and not isinstance(address, str):
        raise row.error("地址列存在非文本值，请核对表头和分段位置")
    amount = row.money(5)
    tracking = _tracking(number, row)
    flags: list[str] = []
    quantity = _quantity(count, flags)
    weight = _weight(row, quantity)
    province = province_from_address(address)
    label, remarks = _text(number), _text(note)
    kind: BillKind = "freight"
    if amount < 0 or re.search(r"扣减|减免|扣款", label + remarks):
        kind = "deduction"
    elif re.search(r"退回|退件|到付", label + remarks):
        kind = "return"
    elif re.search(r"送货|专车|专送", label + remarks):
        kind = "special"
    elif not tracking:
        kind = "other"
    if not tracking:
        flags.append("运单号缺失或格式不明")
    if not province:
        flags.append("目的省份待核对")
    if weight is None:
        flags.append("账单重量缺失或非正数")
    if quantity is None:
        flags.append("份本数缺失或不明")
    if not amount or (kind == "deduction" and amount > 0):
        flags.append("请核对费用金额和收扣方向")
    return BillRow(
        sheet=row.sheet, row=row.number, publication=publication, tracking_no=tracking,
        shipped_date=section.day, date_from_heading=section.day is not None, issue_no=section.issue_no,
        province=province, quantity=quantity, weight_g=weight, amount=amount, kind=kind,
        flags=flags, publication_hint=_publication_hint(remarks),
    )


def _read_section(
    records: Iterator[_Row], heading: _Row, publication: Publication, section: _Section,
) -> list[BillRow]:
    header = next(records, None)
    if not header:
        raise heading.error("分段缺少明细及合计")
    data = records
    if section.label == "补寄" and _text(header.cells[0]) != "运单号":
        # 商学院补寄沿用上一段的列顺序，标题下方第一行就是费用。
        data = chain([header], records)
    else:
        count_name = "份数" if publication == "cbj" else "本数"
        expected = ["运单号", "姓名", "地址", count_name, "重量", "金额"]
        names = [_text(v) for v in header.cells]
        if header.formulas or names[:6] != expected or names[6] not in {"", "备注"}:
            raise header.error("请按原表保留运单号、姓名、地址、" + count_name + "、重量、金额及可选备注")
    rows = []
    for row in data:
        if _text(row.cells[0]).rstrip("：:") in _TOTALS:
            if not rows or any(row.cells[i] is not None for i in (1, 2, 3, 4, 6)) or row.formulas.keys() - {5}:
                raise row.error("分段合计位置异常，请核对明细和金额列")
            row.check_sum(5, "F", rows[0].row, rows[-1].row, heading.number)
            section.total = sum((r.amount for r in rows), Decimal(0))
            section.total_row = row.number
            if row.money(5) != section.total:
                raise row.error("分段合计与逐行金额之和不符，请核对金额和公式")
            return rows
        rows.append(_detail(row, publication, section))
    raise heading.error("缺少本段的合计行，请核对原表")


def _check_summary(records: Iterator[_Row], sections: list[_Section]) -> None:
    first = last = 0
    count = 0
    finished = False
    for row in records:
        if finished or any(row.cells[i] is not None for i in (0, 3, 4, 5, 6)) or row.formulas.keys() - {2}:
            raise row.error("月汇总区存在未识别内容，请检查是否漏列费用")
        label = _text(row.cells[1]).rstrip("：:")
        value = row.money(2)
        if label in _TOTALS:
            if count != len(sections) or value != sum(s.total for s in sections):
                raise row.error("月合计与已核对分段不符")
            row.check_sum(2, "C", first, last, 0)
            finished = True
        else:
            if count >= len(sections):
                raise row.error("月汇总区有多余分段")
            section = sections[count]
            month_label = re.fullmatch(r"(?:0?[1-9]|1[0-2])(月整月|月刊)", label)
            if month_label and section.label.endswith(month_label[1]) and label.lstrip("0") != section.label:
                # 原表有沿用上月页尾文案的情况。主标题月份、分段顺序、全部金额仍须一致。
                section.billing_warning = "月汇总月份与分段标题不一致，请核对账期"
            elif (label.lstrip("0") if month_label else label) != section.label:
                raise row.error("月汇总的分段名称或顺序与上方合计不符")
            if value != section.total:
                raise row.error("月汇总的分段金额与上方合计不符")
            if 2 in row.formulas and row.formulas[2] != f"=F{section.total_row}":
                raise row.error("月汇总公式未引用对应分段的合计")
            count += 1
            first = first or row.number
            last = row.number
    if not finished:
        raise HTTPException(422, "月汇总区缺少最终合计，请核对原表")


def _parse_sheet(records: Iterator[_Row], publication: Publication, month: str) -> list[BillRow]:
    sections = []
    groups = []
    for record in records:
        if sections and record.cells[0] is None:
            _check_summary(chain([record], records), sections)
            break
        section = _heading(record, publication, month)
        if section.label == "补寄" and not sections:
            raise record.error("补寄段之前须有同月商学院原表及表头")
        if any(s.label == section.label for s in sections):
            raise record.error("同一分段重复，请核对是否重复粘贴")
        sections.append(section)
        groups.append(_read_section(records, record, publication, section))
    if not groups:
        raise HTTPException(422, "中通账单包含空工作表，请核对后上传")
    rows = []
    for section, group in zip(sections, groups, strict=True):
        for row in group:
            row.billing_warning = section.billing_warning
        rows.extend(group)
    return rows


def parse_bill(content: bytes, month: str) -> list[BillRow]:
    """识别同月一刊或两刊原表，校验每段小计、月汇总、公式和缓存。"""
    if not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", month) or month.startswith("0000"):
        raise HTTPException(422, "请选择有效账期（YYYY-MM）")
    rows = []
    seen: set[Publication] = set()
    try:
        with (
            closing(load_workbook(BytesIO(content), read_only=True, keep_links=False)) as raw,
            closing(load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)) as values,
        ):
            if not 1 <= len(raw.sheetnames) <= 2 or len(raw.worksheets) != len(raw.sheetnames):
                raise HTTPException(422, "请上传同月的经营报、商学院账单，可单刊或两刊同表")
            for sheet in raw.worksheets:
                publication = _SHEETS.get(sheet.title)
                if publication is None or publication in seen:
                    raise HTTPException(422, "未识别或重复的工作表，请保留每刊一张原表（经营报、商学院）")
                seen.add(publication)
                rows.extend(_parse_sheet(_records(sheet, values[sheet.title]), publication, month))
    except HTTPException:
        raise
    except Exception:
        # openpyxl 的异常可能带出单元格原文，统一为可操作的脱敏提示。
        raise HTTPException(422, "无法读取中通月度账单，请核对文件并另存为有效的 .xlsx 后重试") from None
    return rows
