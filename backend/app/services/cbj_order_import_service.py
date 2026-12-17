"""CBJ order import — resolution / preview building (Phase 3b-3, core).

Ties the parser + product resolver + status mapping + coverage rules + dedup into
a per-order decision and a ready-to-create OrderCreate payload. The preview/commit
API and session cache wrap this (next slice); commit feeds the importable rows'
OrderCreate to ``order_service.create_imported_order``.

``build_import_preview`` first checks eligibility to create a business order:
* ``import``      — eligible to create; uncertain latest issues require review.
* ``retain``      — paid CBJ digital issue, source only.
* ``skip_status`` — excluded status (待付款 / 已取消), or only ignored products.
* ``duplicate``   — an existing business order in the same platform/store scope.
* ``unresolved``  — missing order/payment date, no product lines, or no match.

``preview_import`` then determines the final, mutually exclusive UI decision:
existing source → ``source_update`` / ``duplicate``; otherwise pure shipping fees,
paid digital issues and legacy business-order duplicates → ``retain``. Unresolved refunds remain unresolved. Remaining
rows keep their initial decision. Only ``import`` creates business orders;
``retain`` saves sources and ``source_update`` requires explicit source review.
Commercial status is separate. See docs/order-import-decision-rules.md.

Coverage is operator-driven per batch: ``BatchSettings`` carries the start month
(邮局/中通 separately) and a cutoff date (payment after it → next month). Historical
mode leaves coverage blank. The preview supports filling missing coverage and
single-issue identity, plus explicit confirmation/correction of uncertain latest
issues. Versioned draft reviews also correct delivery, status, money, date and
product mapping while preserving the original source snapshot.
"""

import calendar
import re
from copy import deepcopy
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Literal, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import or_, func
from sqlalchemy.orm import Session

from app.models import (
    Order,
    OrderCommercialStatus,
    OrderEventType,
    OrderPaymentMethod,
    Product,
    PublicationSchedule,
    ShippingChannel,
)
from app.models.order_item import (
    BillingType,
    DeliveryMethod,
    FulfillmentType,
    Publication,
    PublicationFormat,
    SubscriptionTerm,
)
from app.models.product import CoverageRule
from app.order_import_cache import get_order_import_session, pop_order_import_session, save_order_import_session, serialized_import
from app.schemas.order import FulfillmentTargetIn, OrderCreate, OrderItemIn
from app.schemas.order_import_review import DecemberSplit
from app.services.cbj_order_import_parser import (
    ParsedOrder,
    ProductLine,
    is_cbj_export,
    parse_cbj_orders,
)
from app.services.taobao_order_import_parser import (
    is_taobao_export,
    parse_taobao_orders,
)
from app.services.order_code_service import allocate_order_codes
from app.services.order_delivery_policy import DECEMBER_POSTAL_TERM
from app.services.order_import_status_service import StatusMapping, map_commercial_status
from app.services.issue_label import (
    is_valid_issue_label,
    normalize_business_school_issue_label,
)
from app.services.latest_issue_resolver import resolve_latest_issue
from app.services.order_import_issue_review_service import (
    IssueOption, IssueReview, apply_issue_reviews, issue_review_options, log_import_issue_reviews,
)
from app.services.order_service import create_imported_order
from app.services.order_event_logger import log_event
from app.services.product_resolver_service import (
    ResolvedItem,
    _make_item,
    resolve_product,
)

# Source-platform / store labels written onto imported orders. Kept aligned with
# the frontend OrderEditor dropdown so列表/详情显示一致。``_detect_and_parse`` picks
# the pair per uploaded file; manual orders set these via the editor.
from app.models.order import OrderStatus
from app.services.order_source_identity import (
    identity_filter, normalize_source, serialized_identity,
)

CBJ_PLATFORM = "微信小程序"
CBJ_STORE = "CBJ+"
TAOBAO_PLATFORM = "淘宝"
TAOBAO_STORE = "中国经营报发行部"
_SOURCE_PLATFORM = CBJ_PLATFORM  # default for build_import_preview / existing callers

_PAYMENT_MAP = {
    "微信": OrderPaymentMethod.wechat,
    "支付宝": OrderPaymentMethod.alipay,
    "银行卡": OrderPaymentMethod.bank_card,
}


@dataclass
class BatchSettings:
    mode: str = "recent"  # "recent" | "historical"
    post_office_start_month: Optional[str] = None  # "YYYY-MM"
    zto_start_month: Optional[str] = None
    cutoff_date: Optional[date] = None  # payment strictly after → next month
    # 营销活动标签（如 "2026-618"）：写到每张订单的 ``campaign``，用于追溯 + 按活动统计。
    campaign: Optional[str] = None
    # 赠品·订期延长月数（如 618 送 1 个月）：加到本批订阅明细的覆盖期末（13 个月）。
    bonus_months: int = 0
    # 赠品·赠送刊物：给本批每张"含订阅"的订单加一条免费明细（CBJ 导出无此行，按活动
    # 约定人工补全）。``gift_publication`` 为 Publication 值，``gift_note`` 为说明文案。
    gift_publication: Optional[str] = None
    gift_note: Optional[str] = None


@dataclass
class PreviewRow:
    external_order_no: str
    recipient_name: str
    paid_amount: Decimal
    status_raw: str
    commercial_status: Optional[OrderCommercialStatus]
    decision: str
    order_date: date | None = None
    reason: Optional[str] = None
    status_unknown: bool = False
    delivery_overridden_to_zto: bool = False
    warnings: List[str] = field(default_factory=list)
    issue_reviews: dict[str, IssueReview] = field(default_factory=dict)
    issue_publish_dates: dict[str, str] = field(default_factory=dict)
    reviews: list[dict] = field(default_factory=list)
    money: dict = field(default_factory=dict)
    dual_subscription_splits: list[dict[str, int]] = field(default_factory=list)
    december_splits: list[DecemberSplit] = field(default_factory=list)
    product_signatures: dict[int, str] = field(default_factory=dict)
    order_create: Optional[OrderCreate] = None
    # The raw product-line name that failed to resolve (for the 待确认 queue /
    # quick-add to catalog). Set only when decision == unresolved due to a miss.
    unresolved_product: Optional[str] = None


@dataclass
class ImportPreview:
    rows: List[PreviewRow]
    issue_review_options: list[IssueOption] = field(default_factory=list)

    def by_decision(self, decision: str) -> List[PreviewRow]:
        return [r for r in self.rows if r.decision == decision]

    @property
    def counts(self) -> dict:
        c = {"total": len(self.rows), "import": 0, "skip_status": 0, "duplicate": 0, "unresolved": 0}
        for r in self.rows:
            c[r.decision] = c.get(r.decision, 0) + 1
        return c


def _payment_method(raw: str) -> Optional[OrderPaymentMethod]:
    from app.services.financial_entity_service import is_corporate

    if is_corporate(raw):
        return OrderPaymentMethod.corporate_transfer
    return _PAYMENT_MAP.get((raw or "").strip())


def _add_months(d: date, months: int) -> date:
    idx = d.year * 12 + (d.month - 1) + months
    return date(idx // 12, idx % 12 + 1, 1)


def _start_month_for(settings: BatchSettings, delivery, payment_time) -> Optional[str]:
    base = (
        settings.zto_start_month
        if delivery == DeliveryMethod.zto_mf
        else settings.post_office_start_month
    )
    if not base:
        return None
    if settings.cutoff_date and payment_time and payment_time.date() > settings.cutoff_date:
        nxt = _add_months(date(int(base[:4]), int(base[5:7]), 1), 1)
        return f"{nxt.year:04d}-{nxt.month:02d}"
    return base


def _coverage_for(settings, item, coverage_rule, payment_time):
    """Default coverage for an item (editable later). Blank for historical /
    non-subscription / when no start month is configured."""
    if settings.mode == "historical":
        return None, None
    if coverage_rule != CoverageRule.term_from_month:
        return None, None
    start_month = _start_month_for(settings, item.delivery_method, payment_time)
    if not start_month:
        return None, None
    start = date(int(start_month[:4]), int(start_month[5:7]), 1)
    months = 6 if item.subscription_term == SubscriptionTerm.half_year else 12
    months += max(0, settings.bonus_months or 0)  # 活动赠送的延长月数
    return start, _add_months(start, months) - timedelta(days=1)


def _gift_item(settings: BatchSettings, po) -> OrderItemIn:
    """The campaign gift as a free, recorded order line.

    The CBJ export has no row for the gift (it's an off-platform campaign perk),
    so the operator configures it per batch and we materialize it here for full
    traceability. ``fulfillment_type=gift`` → not auto-synced to shipping and never
    counts toward expected-issue drift; the recipient mirrors the main order.
    """
    return OrderItemIn(
        publication=Publication(settings.gift_publication),
        publication_format=PublicationFormat.paper,
        fulfillment_type=FulfillmentType.gift,
        billing_type=BillingType.free_gift,
        total_quantity=1,
        unit_price=Decimal("0"),
        subtotal=Decimal("0"),
        notes=settings.gift_note,
        targets=[
            FulfillmentTargetIn(
                recipient_name=po.recipient_name or "(未填写)",
                recipient_phone=po.recipient_phone or None,
                recipient_address=po.recipient_address or "(未填写)",
                recipient_postal_code=po.recipient_postal_code,
                quantity=1,
            )
        ],
    )


def _dual_subscription_split(
    product: Product, items: list[ResolvedItem], line_paid: Decimal, offset: int,
) -> dict[str, int] | None:
    """只为同一商品行拆出的全年纸质双刊提供分摊选项，索引指向整单明细。"""
    if (
        not product.is_bundle
        or len(items) != 2
        or product.publication_format != PublicationFormat.paper
        or product.fulfillment_type != FulfillmentType.subscription
        or product.billing_type != BillingType.paid
        or any(ri.item.subscription_term != SubscriptionTerm.one_year for ri in items)
    ):
        return None
    indices = {ri.item.publication: i for i, ri in enumerate(items)}
    if set(indices) != {Publication.cbj, Publication.business_school}:
        return None
    cbj = indices[Publication.cbj]
    school = indices[Publication.business_school]
    quantity = items[cbj].item.total_quantity
    if (
        line_paid != Decimal("576") * quantity
        or items[cbj].item.unit_price != Decimal("240")
        or not product.components[school].get("remainder")
    ):
        return None
    return {"cbj_index": offset + cbj, "business_school_index": offset + school, "quantity": quantity}


def _split_december(
    items: list[OrderItemIn], reviews: list[dict], bonus_months: int, manual_dates: dict,
) -> list[DecemberSplit]:
    """按最终订期拆分报款。邮局沿用原索引，中通追加，保留双刊、单期和运费的索引。"""
    reviewed = {review["item_index"] for review in reviews if review["kind"] == "delivery"}
    splits = []
    for index, item in enumerate(items.copy()):
        start, end = item.coverage_start_date, item.coverage_end_date
        if (
            index in reviewed or item.publication != Publication.cbj
            or item.publication_format != PublicationFormat.paper
            or item.fulfillment_type != FulfillmentType.subscription
            or item.billing_type != BillingType.paid or item.subtotal <= 0
            or item.delivery_method != DeliveryMethod.post_office
            or not start or start.month != 12 or not end or end.year <= start.year
        ):
            continue
        if start.day != 1 or end.day != calendar.monthrange(end.year, end.month)[1]:
            reviews.append({
                "id": f"delivery:{index}", "kind": "delivery", "item_index": index,
                "title": "12 月起订日期待核对", "status": "pending",
                "reason": "订期含非整月，无法按月分摊。请核对完整订期的投递方式，分段寄送需单独处理。",
                "original": item.delivery_method.value, "suggested": item.delivery_method.value,
                "value": item.delivery_method.value,
            })
            continue
        bonus = 0 if str(index) in manual_dates else bonus_months
        months = (end.year - start.year) * 12 + end.month - start.month + 1 - bonus
        first_price = (item.subtotal / (months * item.total_quantity)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        january = date(start.year + 1, 1, 1)
        splits.append(DecemberSplit(postal_index=index, zto_index=len(items), subtotal=str(item.subtotal)))
        item.subscription_term = SubscriptionTerm.custom
        first = item.model_copy(deep=True)
        first.delivery_method = DeliveryMethod.zto_mf
        first.term_start_month = start.strftime("%Y-%m")
        first.coverage_end_date = january - timedelta(days=1)
        first.unit_price = first_price
        first.subtotal = first_price * first.total_quantity
        first.notes = "12 月中通周寄，免收额外快递费，次年 1 月转邮局"
        for target in first.targets:
            target.shipping_channel = ShippingChannel.zto_outsource
        items.append(first)

        item.coverage_start_date = january
        item.term_start_month = january.strftime("%Y-%m")
        item.subtotal -= first.subtotal
        item.unit_price = (item.subtotal / item.total_quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        item.notes = "；".join(filter(None, [item.notes, f"{DECEMBER_POSTAL_TERM}{months - 1}个月"]))
    return splits


def _row(po, status_map, decision, **kw) -> PreviewRow:
    return PreviewRow(
        external_order_no=po.external_order_no,
        recipient_name=po.recipient_name,
        paid_amount=po.paid_amount,
        status_raw=po.status_raw,
        commercial_status=status_map.status,
        decision=decision,
        order_date=po.order_date or (po.payment_time.date() if po.payment_time else None),
        **kw,
    )


# 特殊品优先按忽略规则处理。CBJ 电子刊单独识别，避免与纸质商品别名误匹配。
_IGNORED_PRODUCT_KEYWORDS = ("家族企业", "深潜", "深度系列", "对公专用", "利润薄如刀片", "论坛门票")


def _is_ignored_product(name: str) -> bool:
    return any(key in name for key in _IGNORED_PRODUCT_KEYWORDS)


def _digital_role(line: ProductLine) -> Literal["paid", "gift", "paper_with_gift"] | None:
    """电子刊是否单购，或作为另一商品的赠品。收费的纸刊标题仍须匹配商品库。"""
    if line.is_shipping or "电子刊" not in line.name or _is_ignored_product(line.name):
        return None
    if line.unit_price == 0:
        return "gift"
    prefix = line.name.partition("电子刊")[0]
    if re.search(r"(订阅|纸刊|纸质|全年|半年).*(赠|附送|免费|送$)", prefix):
        return "paper_with_gift"
    if "赠" in line.name or "免费" in line.name or "送电子刊" in line.name:
        return "gift"
    return "paid"


def _digital_only(po: ParsedOrder, platform: str) -> bool:
    if platform != CBJ_PLATFORM:
        return False
    # 忽略的门票等不妨碍保留电子刊，但门票金额也不能把赠刊变成付费交易。
    roles = {
        _digital_role(line) for line in po.product_lines
        if not line.is_shipping and not _is_ignored_product(line.name)
    }
    return "paid" in roles and roles <= {"paid", "gift"}


def _split_products(
    lines: list[ProductLine], platform: str,
) -> tuple[list[tuple[int, ProductLine]], list[str], Decimal]:
    """按原始行号保留纸刊映射；独立购买的电子刊金额仅从纸刊分摊中扣除一次。"""
    regular = []
    digital_notes = []
    excluded = Decimal("0")
    for index, line in enumerate(lines):
        if line.is_shipping:
            continue
        role = _digital_role(line) if platform == CBJ_PLATFORM else None
        if role:
            action = "购买" if role == "paid" else "赠送"
            digital_notes.append(f"{action}电子刊：{line.name} × {line.quantity}")
        if role == "gift":
            continue
        if _is_ignored_product(line.name) or ("电子刊" in line.name and role != "paper_with_gift"):
            excluded += line.unit_price * line.quantity
        else:
            regular.append((index, line))
    return regular, digital_notes, excluded


def build_import_preview(
    db: Session,
    parsed_orders: List[ParsedOrder],
    settings: BatchSettings,
    source_platform: str = _SOURCE_PLATFORM,
    source_store: Optional[str] = None,
    corrections: Optional[dict[str, dict]] = None,
) -> ImportPreview:
    source_platform, source_store = normalize_source(source_platform, source_store, validate=True)
    products = db.query(Product).filter(Product.active.is_(True)).populate_existing().all()
    schedule = db.query(PublicationSchedule).all()
    existing: dict[str, int] = {}
    for number, in db.query(Order.external_order_no).filter(
        Order.external_order_no.in_([p.external_order_no for p in parsed_orders]),
        Order.status != OrderStatus.void,
        identity_filter(Order.source_platform, Order.source_store, source_platform, source_store, legacy_empty=True),
    ).all():
        existing[number] = existing.get(number, 0) + 1

    rows: List[PreviewRow] = []
    for po in parsed_orders:
        correction = (corrections or {}).get(po.external_order_no, {})
        original_po = po
        po = deepcopy(po)
        if correction.get("date"):
            po.order_date = date.fromisoformat(correction["date"])
        sm = map_commercial_status(po.status_raw)
        status_unknown = sm.unknown
        if correction.get("status"):
            status = OrderCommercialStatus(correction["status"])
            sm = StatusMapping(status, status not in {OrderCommercialStatus.pending_payment, OrderCommercialStatus.cancelled})
        elif sm.unknown:
            sm = StatusMapping(None, True, unknown=True)
        if not sm.should_import:
            rows.append(_row(po, sm, "skip_status", reason="人工核对为待付款或取消，本次跳过" if correction.get("status") else f"状态「{po.status_raw}」跳过"))
            continue
        if existing.get(po.external_order_no, 0) > 1:
            rows.append(_row(po, sm, "unresolved", reason="来源身份冲突：同一交易存在多个订单，请先核对重复订单"))
            continue
        if po.external_order_no in existing:
            rows.append(_row(po, sm, "duplicate", reason="订单号已存在，跳过"))
            continue

        order_date = po.order_date or (po.payment_time.date() if po.payment_time else None)
        if order_date is None:
            rows.append(_row(po, sm, "unresolved", reason="缺少下单/支付时间"))
            continue

        real_lines, digital_notes, ignored_total = _split_products(po.product_lines, source_platform)
        shipping_total = sum(
            (pl.unit_price * pl.quantity for pl in po.product_lines if pl.is_shipping),
            Decimal("0"),
        )
        fee_zto = any(pl.mentions_zto for pl in po.product_lines if pl.is_shipping)
        if not real_lines:
            if ignored_total > 0 and _digital_only(po, source_platform):
                if sm.unknown:
                    rows.append(_row(po, sm, "unresolved", status_unknown=True,
                                     reason="电子刊交易状态未知，请核对实际交易状态"))
                elif po.paid_amount > 0 or sm.status in {OrderCommercialStatus.refunded, OrderCommercialStatus.partial_refund}:
                    rows.append(_row(po, sm, "retain", reason="购买电子刊，仅保存交易原件"))
                else:
                    rows.append(_row(po, sm, "skip_status", reason="电子刊无实付金额，按赠品跳过"))
            elif any(not line.is_shipping for line in po.product_lines):
                rows.append(_row(po, sm, "skip_status", reason="已忽略（特殊品或赠送电子刊等）"))
            else:
                rows.append(_row(po, sm, "unresolved", reason="无可识别的商品行"))
            continue

        warnings: List[str] = digital_notes.copy()
        resolved = []
        dual_subscription_splits = []
        product_signatures = {}
        origins: list[str] = []
        miss_reason = None
        miss_product = None
        for source_index, line in real_lines:
            # single real line carries (paid − shipping); rare multi-line keeps own price.
            line_paid = (
                po.paid_amount - shipping_total - ignored_total
                if len(real_lines) == 1
                else line.unit_price * line.quantity
            )
            matching_name = line.name
            matching_products = products
            if str(source_index) in correction.get("products", {}):
                product = next((p for p in products if p.id == correction["products"][str(source_index)]), None)
                if product is None:
                    raise HTTPException(409, "所选商品已停用或删除，请重新选择商品")
                matching_name = product.display_name
                matching_products = [product]
            res = resolve_product(matching_products, matching_name, line.quantity, line_paid)
            if not res.matched:
                # 商学院月刊单期没有稳定的商品库键，按模式直接识别为商学院单期，期次身份落
                # issue_label —— 不在商品库建带年份的行。两种触发：
                #   (a) 标题/分册名含「YYYY年X月刊」→ 解析出具体期次 issue_label；
                #   (b) 淘宝多商品单的「【YYYY单期】《商学院》」行（导出无分册名、无月份）→
                #       仍按商学院单期落库，但期次留空 + 标黄请操作员补。
                # 均要求不含「中国经营报」（镜像前端 guessDefaults 的护栏），否则一条带日期的
                # 中国经营报行会被误记为商学院、且绕过待确认队列。
                issue_label = normalize_business_school_issue_label(line.name)
                # 淘宝多商品单的「【YYYY单期】《商学院》」行（无分册名 → 无月份）。要求带 4 位
                # 年份，避免日后某个含「单期】」的非商学院商品名误命中。
                is_bs_single_issue = (
                    bool(re.search(r"【\d{4}\s*单期】", line.name)) and "商学院" in line.name
                )
                if "中国经营报" not in line.name and (issue_label or is_bs_single_issue):
                    item = _make_item(
                        publication=Publication.business_school,
                        publication_format=PublicationFormat.paper,
                        fulfillment_type=FulfillmentType.single_issue,
                        billing_type=BillingType.paid,
                        subscription_term=None,
                        delivery_method=None,
                        total_quantity=line.quantity,
                        share=Decimal(str(line_paid)),
                    )
                    if issue_label:
                        item.issue_label = issue_label
                    else:
                        msg = "商学院单期：请补该单期次（导出无分册名）"
                        if msg not in warnings:
                            warnings.append(msg)
                    resolved.append(
                        ResolvedItem(item=item, coverage_rule=CoverageRule.custom)
                    )
                    origins.append(line.name)
                    continue
                miss_reason = res.reason
                miss_product = line.name
                break
            # Matched: tag a 商学院 single-issue line (a cataloged monthly issue) with the
            # label parsed from this line. Guard on publication so a 中国经营报 back-issue —
            # identified by 期号, never by a month label — is never mislabeled.
            issue_label = normalize_business_school_issue_label(line.name)
            if issue_label:
                for ri in res.items:
                    if (
                        ri.item.fulfillment_type == FulfillmentType.single_issue
                        and ri.item.publication == Publication.business_school
                        and not ri.item.issue_label
                    ):
                        ri.item.issue_label = issue_label
            # 金额错误统一进入结构化核对，不再用可忽略的字符串警告放行。
            from app.services.order_import_review_service import product_signature
            matched_product = next(p for p in matching_products if p.code == res.product_code)
            product_signatures[matched_product.id] = product_signature(matched_product)
            split = _dual_subscription_split(matched_product, res.items, line_paid, len(resolved))
            if split:
                dual_subscription_splits.append(split)
            resolved.extend(res.items)
            origins.extend([line.name] * len(res.items))
        if miss_reason:
            rows.append(
                _row(po, sm, "unresolved", reason=miss_reason, unresolved_product=miss_product)
            )
            continue

        items = []
        issue_reviews: dict[str, IssueReview] = {}
        issue_publish_dates: dict[str, str] = {}
        reviews = []
        if status_unknown:
            reviews.append({"id": "status", "kind": "status", "title": "平台状态待核对",
                            "reason": f"原始状态：{original_po.status_raw or '未填写'}；请选择实际交易状态",
                            "original": None, "suggested": None, "value": correction.get("status"),
                            "status": "confirmed" if correction.get("status") else "pending"})
        for index, ri in enumerate(resolved):
            item = ri.item
            if item.billing_type == BillingType.free_gift:
                # 原件保留赠品标价，分摊只计付费明细，差额仍须按整单核对。
                item.unit_price = item.subtotal = Decimal("0.00")
            original_delivery = item.delivery_method
            explicit_zto = "中通" in origins[index]
            explicit_post = "邮局" in origins[index] and "转中通" not in origins[index]
            suggested = (DeliveryMethod.zto_mf if explicit_zto or fee_zto else
                         DeliveryMethod.post_office if explicit_post else original_delivery)
            chosen = correction.get("deliveries", {}).get(str(index))
            if original_delivery is not None and (suggested != original_delivery or chosen):
                reviews.append({"id": f"delivery:{index}", "kind": "delivery", "item_index": index,
                                "title": "投递方式待核对", "reason": "同单运费注明中通，请核对本条明细是否转投" if fee_zto else f"商品原文：{origins[index]}，与商品投递配置需核对",
                                "original": original_delivery.value, "suggested": suggested.value,
                                "value": chosen or original_delivery.value,
                                "status": "confirmed" if chosen else "pending"})
            if chosen:
                item.delivery_method = DeliveryMethod(chosen)
            item.coverage_start_date, item.coverage_end_date = _coverage_for(
                settings, item, ri.coverage_rule, po.payment_time
            )
            manual_coverage = correction.get("coverage", {}).get(str(index))
            if settings.bonus_months > 0 and item.coverage_start_date and not manual_coverage:
                # 保留本次实际采用的赠期依据，后续分期统计无需从延长的日期猜测。
                item.notes = "；".join(filter(None, [item.notes, f"促销赠期{settings.bonus_months}个月"]))
            if manual_coverage:
                item.coverage_start_date = date.fromisoformat(manual_coverage[0]) if manual_coverage[0] else None
                item.coverage_end_date = date.fromisoformat(manual_coverage[1]) if manual_coverage[1] else None
                item.term_start_month = item.coverage_start_date.strftime("%Y-%m") if item.coverage_start_date else None
                if chosen:
                    reviews.append({"id": f"coverage:{index}", "kind": "coverage", "item_index": index,
                                    "title": "投递变更后的人工订期待核对", "reason": "已保留人工补录的订期，请核对是否适用于本次投递方式",
                                    "value": " 至 ".join(value or "未填写" for value in manual_coverage),
                                    "status": "confirmed" if str(index) in correction.get("confirmed_coverage", []) else "pending"})
            # 最新一期：按"付款时间 + 刊期表 + 周五~22点翻期(±4h临界)"自动判期号；临界标黄待核。
            if ri.coverage_rule == CoverageRule.latest_issue:
                li = resolve_latest_issue(schedule, po.payment_time)
                item.issue_number = li.issue_number
                if li.publish_date:
                    issue_publish_dates[str(len(items))] = li.publish_date.isoformat()
                if li.note:
                    warnings.append(li.note)
                    issue_reviews[str(len(items))] = {
                        "suggested_issue_number": li.issue_number,
                        "suggested_publish_date": li.publish_date.isoformat() if li.publish_date else None,
                        "reason": li.note,
                    }
            # 往期零售（自定义单期，既无期号也无期次标签）：具体期号靠客服按单告知，
            # 导入留空 + 标黄提醒补，免得漏填导致发货不知发哪期。
            elif (
                ri.coverage_rule == CoverageRule.custom
                and item.fulfillment_type == FulfillmentType.single_issue
                and item.publication == Publication.cbj
                and item.issue_number is None
                and not item.issue_label
            ):
                warnings.append("往期单：请补该单实际期号（客服确认）")
            item.targets = [
                FulfillmentTargetIn(
                    recipient_name=po.recipient_name or "(未填写)",
                    recipient_phone=po.recipient_phone or None,
                    recipient_address=po.recipient_address or "(未填写)",
                    recipient_postal_code=po.recipient_postal_code,
                    quantity=item.total_quantity,
                    shipping_channel=("post_office" if item.delivery_method == DeliveryMethod.post_office else "zto_outsource"),
                )
            ]
            items.append(item)

        expected_items = po.paid_amount - shipping_total - ignored_total
        # 混购折扣归属不清时，商品行的标价不能作为双刊实付依据。
        if dual_subscription_splits and sum(it.subtotal for it in items) != expected_items:
            dual_subscription_splits.clear()
        amounts = correction.get("amounts")
        if amounts is not None:
            # 页面只提交非赠品金额。兼容含商品库赠品占位的旧草稿和全量提交。
            amount_items = items
            if len(amounts) != len(items):
                amount_items = [it for it in items if it.billing_type != BillingType.free_gift]
            if len(amounts) != len(amount_items):
                raise HTTPException(409, "商品明细已变化，请重新核对金额分摊")
            for item, amount in zip(amount_items, amounts, strict=True):
                if item.billing_type == BillingType.free_gift and Decimal(amount) != 0:
                    raise HTTPException(422, "免费赠品的分摊金额必须为零，请核对付费明细")
                item.subtotal = Decimal(amount)
                item.unit_price = (item.subtotal / item.total_quantity).quantize(Decimal("0.01"))
        invalid_money = (expected_items < 0 or any(it.subtotal < 0 for it in items)
                         or sum((it.subtotal for it in items), Decimal("0")) != expected_items)
        if invalid_money or amounts is not None:
            reviews.append({"id": "amount", "kind": "amount", "title": "金额分摊待核对",
                            "reason": "明细不能为负；商品明细＋运费＋已排除商品金额必须等于原实付",
                            "status": "pending" if invalid_money else "confirmed"})
        if amounts is not None and invalid_money:
            raise HTTPException(422, "分摊金额不合法：各项须非负，合计须等于实付减运费及已排除商品金额")

        # Campaign gift (e.g. 618 送《商学院》合刊): one free recorded line per order
        # that contains a subscription. Single-issue-only orders don't get it.
        if settings.gift_publication and any(
            it.fulfillment_type == FulfillmentType.subscription for it in items
        ):
            items.append(_gift_item(settings, po))

        december_splits = []
        if not invalid_money and sm.status in {OrderCommercialStatus.paid, OrderCommercialStatus.shipped}:
            december_splits = _split_december(items, reviews, settings.bonus_months, correction.get("coverage", {}))

        oc = OrderCreate(
            external_order_no=po.external_order_no,
            order_date=order_date,
            source_platform=source_platform,
            source_store=source_store,
            campaign=settings.campaign,
            payer_name=po.recipient_name or "(未填写)",
            payer_contact=po.recipient_phone or None,
            payment_method=_payment_method(po.payment_method_raw),
            total_amount=po.paid_amount,
            paid_amount=po.paid_amount,
            original_amount=po.original_amount,
            invoice_required=bool(po.invoice_raw and po.invoice_raw.strip() not in ("", "\\n")),
            notes="\n".join(filter(None, [po.notes, *digital_notes])) or None,
            items=items,
        )
        rows.append(
            _row(
                po,
                sm,
                "import",
                status_unknown=status_unknown and not correction.get("status"),
                delivery_overridden_to_zto=any(
                    r["kind"] == "delivery" and r["status"] == "pending" and r["suggested"] == "zto_mf"
                    for r in reviews
                ),
                warnings=warnings,
                issue_reviews=issue_reviews,
                issue_publish_dates=issue_publish_dates,
                reviews=reviews,
                dual_subscription_splits=dual_subscription_splits,
                december_splits=december_splits,
                money={"paid": str(po.paid_amount), "shipping": str(shipping_total), "excluded": str(ignored_total), "items": str(expected_items)},
                product_signatures=product_signatures,
                order_create=oc,
            )
        )

    return ImportPreview(rows, issue_review_options(schedule) if any(r.issue_reviews for r in rows) else [])


# ---------------------------------------------------------------------------
# Preview / commit (cached session handoff)
# ---------------------------------------------------------------------------


def _serialize_row(r: PreviewRow) -> dict:
    items = []
    if r.order_create:
        for index, it in enumerate(r.order_create.items):
            items.append(
                {
                    "publication": it.publication.value if it.publication else None,
                    "fulfillment_type": it.fulfillment_type.value,
                    "billing_type": it.billing_type.value,
                    "subscription_term": it.subscription_term.value if it.subscription_term else None,
                    "delivery_method": it.delivery_method.value if it.delivery_method else None,
                    "issue_label": it.issue_label,
                    "issue_number": it.issue_number,
                    "issue_publish_date": r.issue_publish_dates.get(str(index)),
                    "issue_review": r.issue_reviews.get(str(index)),
                    "total_quantity": it.total_quantity,
                    "unit_price": str(it.unit_price),
                    "subtotal": str(it.subtotal),
                    "coverage_start_date": it.coverage_start_date.isoformat() if it.coverage_start_date else None,
                    "coverage_end_date": it.coverage_end_date.isoformat() if it.coverage_end_date else None,
                }
            )
    return {
        "external_order_no": r.external_order_no,
        "recipient_name": r.recipient_name,
        "paid_amount": str(r.paid_amount),
        "order_date": r.order_date.isoformat() if r.order_date else None,
        "status_raw": r.status_raw,
        "commercial_status": r.commercial_status.value if r.commercial_status else None,
        "decision": r.decision,
        "reason": r.reason,
        "status_unknown": r.status_unknown,
        "delivery_overridden_to_zto": r.delivery_overridden_to_zto,
        "warnings": r.warnings,
        "reviews": r.reviews,
        "dual_subscription_splits": r.dual_subscription_splits if r.order_create else [],
        "december_splits": [split.model_dump() for split in r.december_splits] if r.order_create else [],
        "money": r.money,
        "items": items,
        "unresolved_product": r.unresolved_product,
    }


def _detect_and_parse(
    file_bytes: bytes,
) -> Tuple[List[ParsedOrder], str, Optional[str]]:
    """Sniff the export format and parse it.

    Returns ``(orders, source_platform, source_store)``. 淘宝 and CBJ exports have
    disjoint header signatures (订单编号+商品标题 vs 订单号+产品名称), so detection is
    unambiguous; both produce the same ``ParsedOrder`` shape and feed the identical
    downstream (resolver / status map / coverage / dedup / order create).
    """
    if is_taobao_export(file_bytes):
        return parse_taobao_orders(file_bytes), TAOBAO_PLATFORM, TAOBAO_STORE
    if is_cbj_export(file_bytes):
        return parse_cbj_orders(file_bytes), CBJ_PLATFORM, CBJ_STORE
    raise ValueError(
        "无法识别的订单导出格式：表头既不匹配 CBJ（订单号 / 产品名称），"
        "也不匹配淘宝（订单编号 / 商品标题）"
    )


def preview_import(db: Session, file_bytes: bytes, settings: BatchSettings, owner_id: int | None = None,
                   filename: str | None = None) -> Tuple[dict, str]:
    """Parse + resolve the upload, cache the importable rows, return a preview.

    The platform is auto-detected from the file header so a single upload box serves
    both CBJ 小程序 and 淘宝 exports, and each order gets the right source_platform.
    ``retain`` only saves a digital/fee/legacy source; the UI groups it with importable
    orders. Unresolved refunds keep their validation reason until corrected.
    """
    parsed, source_platform, source_store = _detect_and_parse(file_bytes)
    preview = build_import_preview(
        db, parsed, settings, source_platform=source_platform, source_store=source_store
    )
    from app.models.order_source import OrderSource, OrderSourceVersion
    from app.services.order_source_service import source_snapshot, fingerprint
    numbers = [p.external_order_no for p in parsed]
    if len(numbers) != len(set(numbers)):
        raise ValueError("同一文件存在重复来源单号，请核对原表后重新预览")
    sources = {}
    source_conflicts = set()
    for source in db.query(OrderSource).filter(
        identity_filter(OrderSource.platform, OrderSource.store, source_platform, source_store),
        OrderSource.external_order_no.in_(numbers)).all():
        if source.external_order_no in sources:
            source_conflicts.add(source.external_order_no)
        sources[source.external_order_no] = source
    versions = {v.source_id: v for v in db.query(OrderSourceVersion).join(
        OrderSource, (OrderSource.id == OrderSourceVersion.source_id) &
        (OrderSource.revision == OrderSourceVersion.revision)).filter(OrderSource.id.in_(
            [s.id for s in sources.values()])).all()}
    source_records = []
    source_details = {}
    for po, row in zip(parsed, preview.rows):
        snapshot = source_snapshot(po, source_platform, source_store, filename)
        old = sources.get(po.external_order_no)
        pure_fee = bool(po.product_lines) and all(p.is_shipping for p in po.product_lines)
        digital_only = _digital_only(po, source_platform)
        kind = "subscription" if row.order_create else "record"
        if pure_fee:
            kind = "shipping_fee"
        elif digital_only:
            kind = "digital"
        if po.external_order_no in source_conflicts or (row.reason or "").startswith("来源身份冲突"):
            row.decision, row.order_create = "unresolved", None
            row.reason = "来源身份冲突：同一交易存在多个订单或来源原件，请先核对重复记录"
        elif (
            (digital_only and row.decision == "duplicate")
            or (old and old.kind == "digital" and not digital_only)
            or (old and old.kind in {"subscription", "shipping_fee"} and digital_only)
        ):
            row.decision, row.order_create = "unresolved", None
            row.reason = "电子刊与已有交易类型冲突，请核对来源单号和商品原文"
        elif old:
            changed = fingerprint(versions[old.id].snapshot) != fingerprint(snapshot)
            row.decision = "source_update" if changed else "duplicate"
            row.order_create = None
            row.reason = "原始交易有变化，请核对前后信息并确认更新" if changed else "来源交易已留存"
        elif pure_fee:
            row.decision, row.order_create = "retain", None
            row.reason = "纯运费记录：仅保存交易，不新增订阅或发货；可到来源交易关联订阅"
        elif row.decision == "duplicate":
            row.decision = "retain"
            row.reason = "补充订单原件：仅保存交易，不重复建单、不覆盖人工修改"
        if row.decision != "import":
            row.reviews = []
            row.issue_reviews = {}
            row.delivery_overridden_to_zto = False
        if row.decision in {"import", "retain", "source_update", "duplicate"}:
            source_records.append({"snapshot": snapshot, "kind": old.kind if old else kind,
                                   "expected_revision": old.lock_version if old else None, "decision": row.decision})
        source_details[row.external_order_no] = {"source_snapshot": snapshot,
            "source_id": old.id if old else None,
            "is_shipping_fee": pure_fee and row.decision != "unresolved",
            "fee_link_count": 0,
            "previous_snapshot": versions[old.id].snapshot if old and row.decision == "source_update" else None}

    from app.services.order_import_review_service import cache_row, output
    payload = {"mode": settings.mode, "rows": [cache_row(r, settings.mode == "historical") for r in preview.by_decision("import")],
               "owner_id": owner_id, "sources": source_records, "issue_review_options": preview.issue_review_options,
               "preview_rows": [{**_serialize_row(r), **source_details[r.external_order_no]} for r in preview.rows],
               "version": 1, "parsed": {po.external_order_no: po for po in parsed}, "settings": settings,
               "platform": source_platform, "store": source_store}
    session_id = save_order_import_session(payload)
    out = output(payload, session_id)
    return out, session_id


@serialized_import
def _commit_import(
    db: Session,
    session_id: str,
    operator_id: Optional[int] = None,
    issue_overrides: Optional[dict[str, int]] = None,
    issue_label_overrides: Optional[dict[str, str]] = None,
    confirmed_source_updates: Optional[list[str]] = None,
    confirmed_issue_numbers: Optional[dict[str, int]] = None,
    expected_version: int | None = None,
    *,
    can_manage_sources: bool,
) -> dict:
    """Create the previewed importable orders atomically (single commit).

    ``confirmed_issue_numbers`` explicitly selects the actual issue for every
    uncertain latest-issue item in the server preview. Missing review blocks the
    batch; selected issues must still match the cached publication schedule.

    ``issue_overrides`` / ``issue_label_overrides`` (both optional) carry 选填
    per-SKU 补录 for single-issue items whose 期号 / 期次 was blank at preview.
    Keys are ``"{external_order_no}#{item_index}"`` — an order can hold several
    single-issue SKUs each for a **different** issue, so each override targets one
    specific item by its index within that order's ``items`` list (the same order
    used to build the preview rows, so the frontend's item index maps 1:1).

    * ``issue_overrides``: 单号#序号 → numeric 期号, applied to that item iff it is
      single_issue with a blank issue_number (中国经营报 往期单).
    * ``issue_label_overrides``: 单号#序号 → normalised 期次标签 ("YYYY-MM" /
      "YYYY-MM~MM"), applied iff that item is a business_school single_issue with a
      blank issue_label (导出无分册名); malformed labels are silently ignored.

    Subscription rows, already-filled items, out-of-range indexes and unknown 单号
    are all ignored — both are 选填 and never block the commit.
    """
    payload = get_order_import_session(session_id)
    if payload is None:
        raise HTTPException(status_code=400, detail="导入会话不存在或已过期，请重新预览")
    if payload.get("owner_id") is not None and payload["owner_id"] != operator_id:
        raise HTTPException(status_code=403, detail="无权确认其他人的导入会话")
    # 按锁内的服务端草稿复核，避免角色变化后沿用已选的转投或覆盖已核实退款。
    if not can_manage_sources:
        if any(link["allocations"] for link in payload.get("fee_links", {}).values()):
            raise HTTPException(403, "本批包含运费关联或投递变更，请由管理员重新预览并确认")
        if any(record["decision"] == "source_update" for record in payload.get("sources", [])):
            raise HTTPException(403, "本批包含已有来源交易更新，请由管理员重新预览并确认")
    payload = deepcopy(payload)
    from app.services.order_import_review_service import validate_reviews, validate_products, log_reviews
    from app.services.order_import_fee_service import validate_fee_links, apply_fee_links
    validate_reviews(payload, expected_version)
    validate_products(db, payload)
    validate_fee_links(db, payload)
    from app.services.order_source_service import validate_import_sources, save_import_source
    validate_import_sources(db, payload.get("sources", []), confirmed_source_updates or [])

    rows = payload["rows"]
    apply_issue_reviews(db, rows, payload.get("issue_review_options", []), confirmed_issue_numbers or {})

    # 补期号 / 补期次都按 **单个 item** 定位：键为 "订单号#item序号"。一张订单可能有多个
    # 单期 SKU、各是不同期，所以补录必须精确到 item，不能整单套一个值。
    if issue_overrides or issue_label_overrides:
        by_ext: dict[str, dict] = {}
        for r in rows:
            ext = r["order_create"].get("external_order_no")
            if ext is not None:
                by_ext[ext] = r

        def _resolve_item(key: str):
            """"订单号#序号" → 该订单第 idx 个 item（越界/找不到 → None）。"""
            ext, sep, idx_s = key.rpartition("#")
            if not sep or not ext:
                return None
            r = by_ext.get(ext)
            if r is None:
                return None
            try:
                idx = int(idx_s)
            except ValueError:
                return None
            items = r["order_create"].get("items", [])
            if not 0 <= idx < len(items):
                return None
            return items[idx]

        for key, issue_no in (issue_overrides or {}).items():
            item = _resolve_item(key)
            if item is None:
                continue
            if item.get("fulfillment_type") == "single_issue" and not item.get("issue_number"):
                item["issue_number"] = issue_no

        for key, raw_label in (issue_label_overrides or {}).items():
            item = _resolve_item(key)
            if item is None:
                continue
            label = (raw_label or "").strip()
            if not is_valid_issue_label(label):
                continue  # 非法格式 → 忽略，不卡流程（前端已校验，这里再兜一层）
            if (
                item.get("fulfillment_type") == "single_issue"
                and item.get("publication") == "business_school"
                and not item.get("issue_label")
            ):
                item["issue_label"] = label

    # 一次当前读锁定整批候选，避免按订单数增加公网数据库往返。
    numbers = {r["order_create"]["external_order_no"] for r in rows}
    numbers.update(r["snapshot"]["external_order_no"] for r in payload.get("sources", []))
    existing_by_number = {}
    for existing in db.query(Order).filter(Order.external_order_no.in_(numbers), Order.status != OrderStatus.void).populate_existing().with_for_update().all():
        existing_by_number.setdefault(existing.external_order_no, []).append(existing)

    def existing_order(number, platform, store):
        identity = normalize_source(platform, store)
        matches = [o for o in existing_by_number.get(number, []) if
                   normalize_source(o.source_platform, o.source_store) == identity or
                   (o.source_platform is None and not o.source_store)]
        if len(matches) > 1:
            raise HTTPException(409, "来源身份冲突：同一交易存在多个订单，请先核对重复订单")
        return matches[0] if matches else None

    to_create = [row for row in rows if existing_order(row["order_create"]["external_order_no"],
        row["order_create"].get("source_platform"), row["order_create"].get("source_store")) is None]
    # 即使来源已存在、没有待建订单，也不能把重复身份当作无事发生。
    for record in payload.get("sources", []):
        snapshot = record["snapshot"]
        if record["kind"] != "shipping_fee":
            existing = existing_order(snapshot["external_order_no"], snapshot["platform"], snapshot["store"])
            if record["kind"] == "digital" and existing:
                raise HTTPException(409, "电子刊来源单号已被业务订单使用，请重新预览并核对")
    skipped = len(rows) - len(to_create)

    # Block-allocate order codes per order year (historical batches span years).
    by_year: dict[int, list] = defaultdict(list)
    for r in to_create:
        by_year[int(r["order_create"]["order_date"][:4])].append(r)
    for year, group in by_year.items():
        for r, code in zip(group, allocate_order_codes(db, year, len(group))):
            r["_code"] = code

    created = []
    for r in to_create:
        order = create_imported_order(
            db,
            OrderCreate(**r["order_create"]),
            order_code=r["_code"],
            commercial_status=(
                OrderCommercialStatus(r["commercial_status"]) if r["commercial_status"] else None
            ),
            source_status_raw=r["source_status_raw"],
            is_historical_archive=r["is_historical_archive"],
            operator_id=operator_id,
        )
        log_import_issue_reviews(db, order, r, operator_id)
        log_reviews(db, order, r, operator_id)
        if r.get("coverage_fills") or r.get("december_splits"):
            created_items = sorted(order.items, key=lambda item: item.id)
            for fill in r.get("coverage_fills", []):
                log_event(db, order_id=order.id, event_type=OrderEventType.item_modified,
                          operator_id=operator_id, payload={
                              "item_id": created_items[fill["item_index"]].id,
                              "field_diff": fill["field_diff"], "targets_changed": False,
                              "change_reason": fill["change_reason"], "batch_id": fill["batch_id"],
                              "operation": "coverage_fill", "during_import": True,
                          })
            for split in r.get("december_splits", []):
                postal = created_items[split["postal_index"]]
                first = created_items[split["zto_index"]]
                log_event(db, order_id=order.id, event_type=OrderEventType.split, operator_id=operator_id,
                          payload={
                              "operation": "december_delivery", "during_import": True,
                              "zto_item_id": first.id, "postal_item_id": postal.id,
                              "coverage_start": first.coverage_start_date.isoformat(),
                              "coverage_end": postal.coverage_end_date.isoformat(),
                              "subtotal": split["subtotal"], "zto_amount": str(first.subtotal),
                              "postal_amount": str(postal.subtotal), "quantity": first.total_quantity,
                              "change_reason": first.notes,
                          })
        created.append(order)

    created_by_external = {o.external_order_no: o for o in created}
    retained = 0
    source_ids = []
    fee_sources = []
    for record in payload.get("sources", []):
        snapshot = record["snapshot"]
        linked_order = created_by_external.get(snapshot["external_order_no"])
        if linked_order is None and record["kind"] not in {"shipping_fee", "digital"}:
            linked_order = existing_order(snapshot["external_order_no"], snapshot["platform"], snapshot["store"])
        source, changed = save_import_source(db, record, linked_order, operator_id)
        if record["kind"] == "shipping_fee":
            selection = payload.get("fee_links", {}).get(snapshot["external_order_no"])
            if selection:
                apply_fee_links(db, source, selection, created_by_external, operator_id)
            fee_sources.append({"id": source.id, "external_order_no": source.external_order_no})
        source_ids.append(source.id)
        if changed and record["decision"] == "retain":
            retained += 1
    from app.models.order_source import OrderSourceLink
    linked_fee_ids = {source_id for (source_id,) in db.query(OrderSourceLink.source_id).filter(
        OrderSourceLink.source_id.in_([row["id"] for row in fee_sources]), OrderSourceLink.active == 1).distinct()}
    for row in fee_sources:
        row["linked"] = row["id"] in linked_fee_ids
    # Session.commit() 会过期 ORM 对象；先取标量，避免提交后逐单 SELECT，
    # 更不能因这时读取断线而把已经成功保存的整批误报为导入失败。
    result = {
        "created": len(created),
        "order_ids": [o.id for o in created],
        "skipped_duplicates": skipped,
        "retained_sources": retained,
        "source_ids": source_ids,
        "fee_sources": fee_sources,
    }
    db.commit()
    pop_order_import_session(session_id)
    return result


@serialized_identity
def commit_import(db: Session, session_id: str, operator_id: Optional[int] = None,
                  issue_overrides: Optional[dict[str, int]] = None,
                  issue_label_overrides: Optional[dict[str, str]] = None,
                  confirmed_source_updates: Optional[list[str]] = None,
                  confirmed_issue_numbers: Optional[dict[str, int]] = None,
                  expected_version: int | None = None, *, can_manage_sources: bool = True) -> dict:
    """原子创建订单和来源记录；失败保留预览，允许核对后重试。"""
    try:
        return _commit_import(db, session_id, operator_id, issue_overrides,
                              issue_label_overrides, confirmed_source_updates, confirmed_issue_numbers, expected_version,
                              can_manage_sources=can_manage_sources)
    except Exception:
        db.rollback()
        raise
