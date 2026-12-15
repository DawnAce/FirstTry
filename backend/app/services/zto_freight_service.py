"""中通按实际包裹核对月账。复算仅提供核对依据，最终金额由财务确认。"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_CEILING
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Row, and_, func, literal, or_, tuple_
from sqlalchemy.orm import Query, Session

from app.models import (
    Issue, OrderItem, Publication, ShippingDetail, ShippingDetailSourceType,
    ShippingFulfillmentAdjustment, ShippingPackage, ShippingPackageAllocation, ShippingWaybillImportRow,
)
from app.models.zto_billing import ZtoIssueWeight
from app.services.issue_label import is_valid_issue_label
from app.services.zto_bill_parser import BillRow, province_from_address

TARIFF_VERSION = "ZTO-v1"
GRAMS_PER_KG = Decimal("1000")
Weights = dict[tuple[str, str], Decimal]
Rate = tuple[Decimal, Decimal]
EXTERNAL_CARRIERS = {"顺丰", "顺丰速运", "顺丰快递", "邮政", "邮政物流", "邮政挂号", "挂号", "ems", "sf"}
ZTO_CARRIERS = {"中通", "中通快递", "中通物流", "中通物流公司", "zto", "zto-mf"}


@dataclass(frozen=True)
class Tariff:
    effective_from: date
    version: str
    beijing: Rate
    inland: Rate
    remote: Rate


# 首版是目前唯一已知的历史基准。将来调价时按生效日追加，实发日决定采用哪个版本。
TARIFFS = (
    Tariff(
        date.min, TARIFF_VERSION, (Decimal("5.00"), Decimal("2.00")),
        (Decimal("5.00"), Decimal("3.50")), (Decimal("20.00"), Decimal("10.00")),
    ),
)


class FreightItem(BaseModel):
    publication: Literal["cbj", "bs"]
    issue_no: str
    quantity: int
    unit_weight_g: Decimal | None = None


class FreightLine(BaseModel):
    source: BillRow | None = None
    tracking_no: str | None = None
    package_id: int | None = None
    carrier: str | None = None
    detail_ids: list[int] = Field(default_factory=list)
    detail_issues: dict[int, int] = Field(default_factory=dict)
    order_ids: list[int] = Field(default_factory=list)
    shipped_date: date | None = None
    province: str | None = None
    contents: list[FreightItem] = Field(default_factory=list)
    cost_publication: Literal["cbj", "bs", "mixed"] | None = None
    responsibility: Literal["zto", "non_zto", "mixed"] | None = None
    tariff: str = TARIFF_VERSION
    expected_weight_g: Decimal | None = None
    calculated_amount: Decimal | None = None
    expected_amount: Decimal | None = None
    difference: Decimal | None = None
    exempt_amount: Decimal | None = None
    flags: list[str] = Field(default_factory=list)


def _month_bounds(month: str) -> tuple[datetime, datetime]:
    try:
        start = datetime.strptime(month, "%Y-%m")
        if start.strftime("%Y-%m") != month:
            raise ValueError
        end = datetime(start.year + 1, 1, 1) if start.month == 12 else datetime(start.year, start.month + 1, 1)
    except ValueError as exc:
        raise HTTPException(422, "请按 YYYY-MM 填写实际发货月") from exc
    return start, end


def _tracking(value: str | None) -> str | None:
    return "".join((value or "").split()).upper() or None


def _current(query: Query, lock: bool) -> Query:
    # 全部查询只取列值，不经过 ORM 实体缓存。确认时对包裹、分摊、旧实发和刊重执行当前读。
    return query.with_for_update() if lock else query


def _shipments(
    db: Session, month: str, tracking: set[str], *, lock: bool,
) -> list[list[Row]]:
    start, end = _month_bounds(month)
    detail, package, allocation = ShippingDetail, ShippingPackage, ShippingPackageAllocation
    warehouse = ShippingFulfillmentAdjustment
    query = db.query(
        detail.id.label("detail_id"), detail.issue_number, detail.order_id, detail.order_item_id,
        detail.source_type, detail.makeup_responsibility, detail.freight_exempt,
        detail.actual_address, detail.address, OrderItem.publication, OrderItem.issue_label, Issue.id.label("issue_id"),
    )
    # 合寄分摊已经包含主明细的份数；没有分摊的普通包裹才直接使用包裹份数。
    packages = query.select_from(package).outerjoin(
        allocation, allocation.shipping_package_id == package.id,
    ).join(
        detail, detail.id == func.coalesce(allocation.shipping_detail_id, package.shipping_detail_id),
    ).outerjoin(
        ShippingWaybillImportRow, ShippingWaybillImportRow.id == package.import_row_id,
    ).add_columns(
        package.id.label("package_id"), package.carrier, package.tracking_no, package.shipped_at,
        package.quantity.label("package_quantity"), func.coalesce(allocation.quantity, package.quantity).label("copies"),
        ShippingWaybillImportRow.address.label("waybill_address"),
    ).filter(or_(
        and_(package.shipped_at >= start, package.shipped_at < end), package.tracking_no.in_(tracking),
    )).order_by(package.id, allocation.id)

    # 旧实发字段也是新包裹的回填摘要。无论包裹在哪个月，只要存在包裹或分摊就不重复计入。
    legacy = query.select_from(detail).outerjoin(
        package, package.shipping_detail_id == detail.id,
    ).outerjoin(
        allocation, allocation.shipping_detail_id == detail.id,
    ).add_columns(
        literal(None).label("package_id"), detail.transport.label("carrier"), detail.tracking_no, detail.shipped_at,
        literal(None).label("package_quantity"), func.coalesce(detail.shipped_quantity, detail.quantity).label("copies"),
        literal(None).label("waybill_address"),
    ).filter(
        package.id.is_(None), allocation.id.is_(None), detail.shipped_at.is_not(None),
        or_(and_(detail.shipped_at >= start, detail.shipped_at < end), detail.tracking_no.in_(tracking)),
    ).order_by(detail.id)

    grouped = defaultdict(list)
    for records in (packages, legacy):
        records = records.outerjoin(OrderItem, OrderItem.id == detail.order_item_id).outerjoin(
            Issue, Issue.issue_number == detail.issue_number,
        ).outerjoin(warehouse, and_(
            warehouse.shipping_detail_id == detail.id, warehouse.adjustment_type == "warehouse_stock_in",
            warehouse.quantity >= detail.quantity,
        )).filter(
            warehouse.id.is_(None), func.coalesce(detail.shipping_requirement, "") != "no_tracking_required",
            func.coalesce(detail.channel, "").notin_(("库房留存", "报社留存")),
            func.coalesce(detail.transport, "") != "库房留存",
        )
        for row in _current(records, lock):
            number = _tracking(row.tracking_no)
            carrier = (row.carrier or "").strip().lower()
            if carrier == "无需运单" or (number not in tracking and carrier in EXTERNAL_CARRIERS):
                continue
            # 投诉任务的多期补发可能只在各明细写同一运单号，无实体包裹。
            key = ("package", row.package_id) if row.package_id else ("legacy", number or row.detail_id)
            grouped[key].append(row)
    return list(grouped.values())


def _issue(row: Row) -> tuple[str, str] | None:
    if row.publication == Publication.business_school:
        return "bs", row.issue_label.strip() if is_valid_issue_label(row.issue_label) else ""
    if row.publication == Publication.other or (row.order_item_id and not row.publication):
        return None
    # 原始 ZTO-MF 是按《中国经营报》数字期号维护的单期明细，和商学院的年月刊标识独立。
    return "cbj", str(row.issue_number)


def _load_weights(db: Session, groups: list[list[Row]], *, lock: bool) -> Weights:
    keys = {key for rows in groups for row in rows if (key := _issue(row)) and key[1]}
    if not keys:
        return {}
    model = ZtoIssueWeight
    query = db.query(model.publication, model.issue_no, model.unit_weight_g).filter(
        tuple_(model.publication, model.issue_no).in_(sorted(keys)),
    ).order_by(model.publication, model.issue_no)
    return {(publication, number): weight for publication, number, weight in _current(query, lock)}


def _parcel(rows: list[Row], weights: Weights, month: str) -> FreightLine:
    first = rows[0]
    line = FreightLine(
        tracking_no=_tracking(first.tracking_no), package_id=first.package_id, carrier=first.carrier,
        detail_ids=sorted({r.detail_id for r in rows}),
        detail_issues={r.detail_id: r.issue_id for r in rows if r.issue_id is not None},
        order_ids=sorted({r.order_id for r in rows if r.order_id is not None}),
    )
    flags = line.flags
    dates = {r.shipped_at.date() for r in rows}
    if len(dates) == 1:
        line.shipped_date = dates.pop()
        if line.shipped_date.strftime("%Y-%m") != month:
            flags.append("跨月收费，实发月与对账月不一致")
    else:
        flags.append("同一运单对应多个实发日期，请核实发货月")
    if not line.tracking_no:
        flags.append("旧实发缺少运单号")
    if any((r.carrier or "").strip().lower() not in ZTO_CARRIERS for r in rows):
        flags.append("承运商不明或非中通，请核实收费依据")
    elif line.tracking_no and line.tracking_no.startswith(("SF", "SC")):
        flags.append("运单前缀与中通承运记录不符")

    provinces = set()
    quantities = defaultdict(int)
    responsibilities = set()
    known_publications = True
    for row in rows:
        province = province_from_address(row.actual_address or row.waybill_address or row.address)
        if province:
            provinces.add(province)
        else:
            flags.append("实发地址省份不明")
        identity = _issue(row)
        if identity:
            quantities[identity] += row.copies
        else:
            known_publications = False
            flags.append("发货明细的刊物归属待核对")
        if row.makeup_responsibility == "zto" or row.freight_exempt:
            responsibilities.add("zto")
            if row.makeup_responsibility != "zto" or not row.freight_exempt:
                flags.append("补发责任与免运费标记不一致")
        elif row.makeup_responsibility == "non_zto":
            responsibilities.add("non_zto")
        elif row.source_type == ShippingDetailSourceType.complaint_makeup:
            responsibilities.add("unknown")
            flags.append("补发责任缺失，请核对原工单")
        else:
            responsibilities.add("normal")
    if len(provinces) == 1:
        line.province = provinces.pop()
    elif provinces:
        flags.append("合寄明细的实发省份不一致")
    if "zto" in responsibilities and len(responsibilities) > 1:
        line.responsibility = "mixed"
        flags.append("合寄包含中通责任和正常计费明细，请核对扣减份额")
    elif "zto" in responsibilities:
        line.responsibility = "zto"
    elif "non_zto" in responsibilities:
        line.responsibility = "non_zto"

    publications = {publication for publication, _ in quantities}
    if len(publications) > 1:
        line.cost_publication = "mixed"
        flags.append("两刊混寄，成本单列核对")
    elif publications and known_publications:
        line.cost_publication = publications.pop()
    valid = known_publications and line.cost_publication is not None
    if any(r.copies <= 0 for r in rows) or (
        first.package_id and sum(r.copies for r in rows) != first.package_quantity
    ):
        valid = False
        flags.append("实发份数或包裹分摊合计异常")
    total = Decimal(0)
    for (publication, issue_no), copies in sorted(quantities.items()):
        weight = weights.get((publication, issue_no)) if issue_no else None
        if not issue_no:
            flags.append("商学院实寄期次待确认")
        if not weight or not weight.is_finite() or weight <= 0:
            valid = False
            weight = None
            flags.append("缺少有效的单份刊重")
        else:
            total += weight * copies
        line.contents.append(FreightItem(
            publication=publication, issue_no=issue_no, quantity=copies, unit_weight_g=weight,
        ))
    if valid:
        line.expected_weight_g = total
    return line


def _rate(tariff: Tariff, province: str) -> tuple[str, Rate]:
    if province == "北京市":
        return "北京", tariff.beijing
    if province in {"新疆维吾尔自治区", "西藏自治区", "青海省"}:
        return "新疆、西藏、青海", tariff.remote
    return "普通外埠", tariff.inland


def _charge(grams: Decimal, first: Decimal, extra: Decimal) -> Decimal:
    kilograms = (grams / GRAMS_PER_KG).to_integral_value(rounding=ROUND_CEILING)
    return first + (kilograms - 1) * extra


def _recalculate(line: FreightLine) -> None:
    row = line.source
    if not line.province:
        line.flags.append("缺少核算省份，无法复算运费")
        return
    day = line.shipped_date or date.min
    tariff = next(t for t in reversed(TARIFFS) if t.effective_from <= day)
    area, (first, extra) = _rate(tariff, line.province)
    line.tariff = f"{tariff.version} · {area} · 首公斤 {first} 元，续公斤 {extra} 元，按公斤向上取整"
    if line.expected_weight_g is not None:
        line.expected_amount = _charge(line.expected_weight_g, first, extra)
    if not row:
        return
    if row.weight_g is None or row.weight_g <= 0:
        line.flags.append("账单缺少有效重量")
        return
    line.calculated_amount = _charge(row.weight_g, first, extra)
    line.difference = row.amount - line.calculated_amount
    if line.difference:
        line.flags.append("账单运费与复算金额不一致")
    if line.expected_weight_g is not None and row.weight_g != line.expected_weight_g:
        line.flags.append("账单重量与预计重量不一致")


def _check_source(line: FreightLine, row: BillRow, month: str) -> None:
    line.source = row
    flags = line.flags
    flags.extend(row.flags)
    if not row.date_from_heading and row.shipped_date:
        if row.shipped_date.strftime("%Y-%m") != month:
            flags.append("账单发货日期跨月")
        if line.shipped_date and row.shipped_date != line.shipped_date:
            flags.append("账单与实发日期不一致")
    province = province_from_address(row.province)
    if province and line.province and province != line.province:
        flags.append("账单省份与实发省份不一致，按实发省份复算")
    if not province and row.kind == "freight":
        flags.append("账单省份不明")
    line.province = line.province or province
    if line.cost_publication and line.cost_publication not in {row.publication, "mixed"}:
        flags.append("账单刊物与实寄刊物不一致")
    if row.publication_hint and row.publication_hint != line.cost_publication:
        flags.append("账单备注与实寄刊物不一致")
    if row.issue_no and line.contents and row.issue_no not in {item.issue_no for item in line.contents}:
        flags.append("账单期次与实寄期次不一致")
    if row.quantity is not None and line.contents and row.quantity != sum(item.quantity for item in line.contents):
        flags.append("账单份数与实发份数不一致")
    if row.kind != "freight":
        labels = {"special": "特殊送货", "return": "退回到付", "other": "其他费用", "deduction": "账单扣减"}
        flags.append(f"{labels[row.kind]}，请单独核实依据和金额")


@dataclass
class _Charges:
    first_freight: int | None = None
    freight_count: int = 0
    total: Decimal = Decimal(0)
    deducted: Decimal = Decimal(0)

    def add(self, index: int, row: BillRow) -> None:
        if row.kind == "freight":
            if self.first_freight is None:
                self.first_freight = index
            self.freight_count += 1
            self.total += row.amount
        elif row.kind == "deduction" and row.amount < 0:
            self.deducted -= row.amount


def _check_charges(line: FreightLine, charges: _Charges, primary: bool) -> None:
    if line.source and line.source.kind == "freight" and charges.freight_count > 1:
        line.flags.append("同号重复收费，请核对各账单行")
    if not primary:
        line.contents = []
        line.expected_weight_g = None
    else:
        _recalculate(line)
    if line.responsibility != "zto":
        return
    line.flags.append("中通责任免运费，请核对扣减")
    if primary:
        line.exempt_amount = max(charges.total - charges.deducted, Decimal(0))
        if charges.deducted > charges.total:
            line.flags.append("账单扣减超过同号运费，请核实原账")
        elif not line.exempt_amount:
            line.flags.append("账单已免或已扣减，请勿重复扣减")
        elif charges.deducted:
            line.flags.append("账单已部分扣减，请核实剩余应扣运费")


def reconcile(
    db: Session, month: str, bill_rows: list[BillRow], weights: Weights | None = None, *, lock: bool = False,
) -> list[FreightLine]:
    """保留账单行的原序，末尾追加当月漏账；同一实物只在主行计算一次重量与运费。"""
    billed: dict[str, _Charges] = defaultdict(_Charges)
    for index, row in enumerate(bill_rows):
        number = _tracking(row.tracking_no)
        if number:
            billed[number].add(index, row)
    groups = _shipments(db, month, set(billed), lock=lock)
    if weights is None:
        weights = _load_weights(db, groups, lock=lock)
    parcels = [_parcel(rows, weights, month) for rows in groups]
    candidates = defaultdict(list)
    for parcel in parcels:
        if parcel.tracking_no:
            candidates[parcel.tracking_no].append(parcel)

    result = []
    for index, row in enumerate(bill_rows):
        number = _tracking(row.tracking_no)
        matches = candidates.get(number, [])
        if len(matches) == 1:
            line = matches[0].model_copy(deep=True)
        else:
            reason = "同号实发记录不唯一，无法自动匹配" if matches else "账单未匹配到实发包裹"
            line = FreightLine(tracking_no=number, flags=[reason])
        _check_source(line, row, month)
        charges = billed[number] if number else _Charges()
        primary = charges.first_freight == index if number else row.kind == "freight"
        _check_charges(line, charges, primary)
        line.flags = list(dict.fromkeys(line.flags))
        result.append(line)

    for line in parcels:
        number = line.tracking_no
        if line.shipped_date and line.shipped_date.strftime("%Y-%m") != month:
            continue
        if number in billed and billed[number].freight_count and len(candidates[number]) == 1:
            continue
        if (line.carrier or "").strip().lower() in EXTERNAL_CARRIERS:
            continue
        if len(candidates.get(number, [])) > 1:
            line.flags.append("同号实发记录不唯一，需核实包裹归属")
        line.flags.append("实发包裹未匹配到账单，请核对漏账")
        if line.responsibility == "zto":
            line.flags.append("中通责任免运费，请核实是否已免")
        _recalculate(line)
        line.flags = list(dict.fromkeys(line.flags))
        result.append(line)
    return result
