"""合成的两刊中通原表，使用缓存值模拟 Excel 保存后的公式。"""
from datetime import date
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile
from xml.etree import ElementTree

import pytest
from fastapi import HTTPException
from openpyxl import Workbook

from app.services.zto_bill_parser import parse_bill, province_from_address


def _content(wb: Workbook, caches: dict[str, str] | None = None) -> bytes:
    original = BytesIO()
    wb.save(original)
    if not caches:
        return original.getvalue()
    result = BytesIO()
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(original) as source, ZipFile(result, "w") as output:
        for name in source.namelist():
            data = source.read(name)
            if name == "xl/worksheets/sheet1.xml":
                sheet = ElementTree.fromstring(data)
                for cell in sheet.iter(namespace + "c"):
                    if cell.get("r") in caches:
                        cell.find(namespace + "v").text = caches[cell.get("r")]
                data = ElementTree.tostring(sheet)
            output.writestr(name, data)
    return result.getvalue()


def _cbj() -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "经营报"
    ws.append(["2026年11月3日9001期《中国经营报》发货表"])
    ws.append(["运单号", "姓名", "地址", "份数", "重量", "金额"])
    ws.append(["0010 0000 0000 01", "合成收件", "北京测试路", 5, 1234, 7])
    ws.append(["送货", "合成机构", "北京测试路", 90, None, 50])
    ws.append(["合计", None, None, None, None, 57])
    ws.append([])
    ws.append(["2026年11月《中国经营报》整月赠报发货表"])
    ws.append(["运单号", "姓名", "地址", "份数", "重量", "金额"])
    ws.append(["SC000000001234", "合成收件", "新疆测试路", 4, 1800, 30, "经营报及商学院合寄"])
    ws.append(["合计", None, None, None, None, 30])
    ws.append([None, "9001期", 57])
    ws.append([None, "11月整月", 30])
    ws.append([None, "合计：", 87])
    return wb


def _bs(wb: Workbook) -> None:
    ws = wb.create_sheet("商学院")
    ws.append(["商学院26年11月刊邮寄费明细"])
    ws.append(["运单号", "姓名", "地址", "本数", "重量", "金额"])
    ws.append([10000000000001, "合成收件", "广东省测试路", 3, 1200, 8.5])
    ws.append(["SF000000001234", "合成收件", "青海省测试路", "1+1", 800, 20])
    ws.append(["合计", None, None, None, None, 28.5])
    ws.append(["补寄"])
    ws.append([None, "合成收件", "虚构地", 1, None, 12.5, "退回到付，经营报"])
    ws.append(["扣减", None, None, None, None, -1.5])
    ws.append(["合计", None, None, None, None, 11])
    ws.append([])
    ws.append([None, "11月刊", 28.5])
    ws.append([None, "补寄", 11])
    ws.append([None, "合计：", 39.5])


def test_sections_month_totals_exceptions_and_privacy() -> None:
    wb = _cbj()
    _bs(wb)
    rows = parse_bill(_content(wb), "2026-11")
    assert [r.row for r in rows] == [3, 4, 9, 3, 4, 7, 8]
    assert [r.kind for r in rows] == ["freight", "special", "freight", "freight", "freight", "return", "deduction"]
    assert rows[0].tracking_no == "00100000000001"
    assert rows[0].issue_no == "9001" and rows[0].date_from_heading
    assert rows[0].shipped_date == date(2026, 11, 3)
    assert rows[1].tracking_no is None and rows[1].flags
    assert rows[2].publication_hint == "mixed" and rows[2].shipped_date is None
    assert rows[2].province == "新疆维吾尔自治区" and rows[2].tracking_no == "SC000000001234"
    assert rows[3].tracking_no == "10000000000001" and rows[3].amount == Decimal("8.50")
    assert rows[3].issue_no == "2026-11" and rows[5].issue_no is None
    assert rows[4].tracking_no == "SF000000001234" and rows[4].quantity == 2 and rows[4].flags
    assert rows[5].publication == "bs" and rows[5].publication_hint == "cbj"
    assert rows[5].tracking_no is rows[5].weight_g is rows[5].province is None
    assert rows[6].amount == Decimal("-1.50")
    assert all(word not in str(rows) for word in ["合成收件", "合成机构", "测试路", "退回到付，经营报"])
    assert province_from_address(" 北京 市") == "北京市" and province_from_address("未知") is None


def test_cached_weight_and_subtotals_are_verified() -> None:
    wb = Workbook()
    del wb["Sheet"]
    _bs(wb)
    ws = wb.active
    ws["E3"] = "=400*D3"
    ws["F5"] = "=SUM(F3:F4)"
    ws["F9"] = "=SUM(F7:F8)"
    ws["C11"] = "=F5"
    ws["C12"] = "=F9"
    ws["C13"] = "=SUM(C7:C12)"
    caches = {"E3": "1200", "F5": "28.50", "F9": "11", "C11": "28.5", "C12": "11", "C13": "39.50"}
    assert parse_bill(_content(wb, caches), "2026-11")[0].weight_g == 1200
    for cell in caches:
        for override in ["", "123"]:
            with pytest.raises(HTTPException) as error:
                parse_bill(_content(wb, {**caches, cell: override}), "2026-11")
            assert error.value.status_code == 422
    ws["F5"] = "=SUM(F3:F3)"
    with pytest.raises(HTTPException):
        parse_bill(_content(wb, caches), "2026-11")


@pytest.mark.parametrize("cell,value", [
    ("A1", "2026年10月3日9001期《中国经营报》发货表"), ("A1", "随意标题"), ("B2", "错位"),
    ("A3", 1234567890123456), ("A3", "1.12345678E+13"), ("F3", None), ("F3", "未知金额"),
    ("F3", "=1+6"), ("F3", 7.001), ("E3", 1200.003), ("F3", 10000000000), ("H3", 5),
    ("F5", 99), ("C11", 99), ("C13", 99), ("B11", "9999期"), ("B12", "10月刊"),
    ("F14", 5), ("A14", "未核对明细"), ("B6", "合成收件"), ("A8", None),
])
def test_malformed_or_incomplete_workbooks_blocked(cell: str, value: object) -> None:
    wb = _cbj()
    wb.active[cell] = value
    with pytest.raises(HTTPException) as error:
        parse_bill(_content(wb), "2026-11")
    assert error.value.status_code == 422 and "合成收件" not in error.value.detail


def test_unknown_sheet_and_invalid_input() -> None:
    wb = _cbj()
    wb.create_sheet("陌生工作表")
    for content, month in [(_content(wb), "2026-11"), (b"bad", "2026-11"), (_content(_cbj()), "2026-13")]:
        with pytest.raises(HTTPException) as error:
            parse_bill(content, month)
        assert error.value.status_code == 422


def test_stale_month_labels_require_review_but_do_not_relax_totals() -> None:
    wb = _cbj()
    _bs(wb)
    wb["经营报"]["B12"] = "10月整月"
    wb["商学院"]["B11"] = "10月刊"
    rows = parse_bill(_content(wb), "2026-11")
    assert [r.row for r in rows if r.billing_warning] == [9, 3, 4]
    wb["商学院"]["C11"] = 0
    with pytest.raises(HTTPException):
        parse_bill(_content(wb), "2026-11")


def test_publication_abbreviation_is_only_a_hint() -> None:
    wb = _cbj()
    wb["经营报"]["G3"] = "中经报"
    wb["经营报"]["G9"] = "商学院、中经报"
    rows = parse_bill(_content(wb), "2026-11")
    assert rows[0].publication_hint == "cbj" and rows[2].publication_hint == "mixed"
    assert rows[2].publication == "cbj"


@pytest.mark.parametrize("address,expected", [
    ("广州市合成区", "广东省"), ("乌鲁木齐市合成区", "新疆维吾尔自治区"),
    ("西宁城西区合成路", "青海省"), ("收件地：拉萨市合成路", "西藏自治区"),
    ("100000 北京市合成区", "北京市"), ("朝阳区合成路", None),
    ("合成大学资料室", None), ("北京大学资料室", None), ("北京路合成大楼", None),
])
def test_province_requires_unambiguous_administrative_evidence(address: str, expected: str | None) -> None:
    assert province_from_address(address) == expected


def test_numeric_display_formats_cannot_change_tracking_or_amount() -> None:
    wb = _cbj()
    ws = wb.active
    ws["A3"] = 123456789012
    ws["A3"].number_format = "00000000000000"
    with pytest.raises(HTTPException, match="文本格式"):
        parse_bill(_content(wb), "2026-11")
    ws["A3"] = "00123456789012"
    ws["F3"].number_format = "0.00%"
    with pytest.raises(HTTPException, match="百分比"):
        parse_bill(_content(wb), "2026-11")


def test_duplicate_known_sheet_and_unclosed_segment_are_not_ignored() -> None:
    wb = _cbj()
    wb.copy_worksheet(wb.active).title = "中国经营报"
    with pytest.raises(HTTPException, match="重复"):
        parse_bill(_content(wb), "2026-11")
    del wb["中国经营报"]
    wb.active.delete_rows(10, 4)
    with pytest.raises(HTTPException, match="合计"):
        parse_bill(_content(wb), "2026-11")
