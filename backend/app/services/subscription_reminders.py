"""读者续订只取正式订单。邮局交接、续投、转投以及赠期均不能另算一笔续订。"""
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property
from unicodedata import normalize as unicode_normalize

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, contains_eager, joinedload, load_only

from app.models import (
    BillingType, BsIssue, FulfillmentAllocation, FulfillmentTarget, FulfillmentType,
    Order, OrderCommercialStatus, OrderItem, OrderItemStatus, OrderStatus, PostalAddressChange,
    Publication, PublicationSchedule, TargetStatus,
)
from app.schemas.subscription_reminders import (
    ReminderFilter, ReminderSummary, ReminderWindow, RenewalReference,
    SubscriptionReminder, SubscriptionRemindersOut,
)
from app.services.order_delivery_policy import (
    NON_SHIPPABLE_COMMERCIAL_STATUSES, applies_to_issue, december_delivery_pairs, refund_delivery_stops, refund_stops_issue,
)
from app.services.order_source_identity import normalize_source
from app.services.order_source_service import normalize
from app.services.postal_delivery_service import address_effective_date, address_histories, postal_recipient_on

_DAY = timedelta(days=1)
_LIVE_ISSUE = (PublicationSchedule.issue_number.isnot(None), PublicationSchedule.is_suspended.is_(False))


def _load_items(db: Session, today: date, deadline: date) -> list[OrderItem]:
    # 同一条 SQL 读取到期项和可能衔接的订单。第 60 天后遇到休刊，查至下一正式期。
    next_issue = select(func.min(PublicationSchedule.publish_date)).where(
        *_LIVE_ISSUE, PublicationSchedule.publish_date > deadline,
    ).scalar_subquery()
    return db.query(OrderItem).join(OrderItem.order).options(
        load_only(OrderItem.order_id, OrderItem.publication, OrderItem.publication_format,
                  OrderItem.coverage_start_date, OrderItem.coverage_end_date,
                  OrderItem.coverage_start_issue, OrderItem.total_quantity),
        contains_eager(OrderItem.order).load_only(
            Order.order_code, Order.external_order_no, Order.source_platform, Order.source_store,
        ),
        joinedload(OrderItem.allocations).load_only(
            FulfillmentAllocation.version_no, FulfillmentAllocation.effective_from_issue,
            FulfillmentAllocation.effective_until_issue,
        ).joinedload(FulfillmentAllocation.targets).load_only(
            FulfillmentTarget.status, FulfillmentTarget.quantity, FulfillmentTarget.recipient_name,
            FulfillmentTarget.recipient_phone, FulfillmentTarget.recipient_address, FulfillmentTarget.recipient_postal_code,
            FulfillmentTarget.effective_from_issue, FulfillmentTarget.effective_until_issue,
        ),
    ).filter(
        # 已生效的企业账期订单未到账也参与提醒，按商业状态排除平台待付款单。
        Order.status == OrderStatus.active,
        or_(Order.commercial_status.is_(None), Order.commercial_status.not_in(
            (*NON_SHIPPABLE_COMMERCIAL_STATUSES, OrderCommercialStatus.pending_payment))),
        OrderItem.status == OrderItemStatus.active,
        OrderItem.billing_type == BillingType.paid,
        OrderItem.fulfillment_type.in_((FulfillmentType.subscription, FulfillmentType.extension)),
        OrderItem.coverage_end_date.isnot(None),
        or_(OrderItem.coverage_end_date.between(today, deadline),
            OrderItem.coverage_start_date.between(today + _DAY, func.coalesce(next_issue, deadline + _DAY))),
    ).order_by(OrderItem.coverage_end_date, OrderItem.id).all()


class _Calendar:
    def __init__(self, db: Session, items: list[OrderItem]) -> None:
        self.weekly: dict[date, int] = {}
        self.suspensions: list[date] = []
        self.monthly: dict[tuple[int, int], str] = {}
        start = min(item.coverage_start_date or item.coverage_end_date for item in items)
        end = max(item.coverage_end_date for item in items)
        if any(item.publication == Publication.cbj for item in items):
            calendar = db.query(PublicationSchedule.publish_date, PublicationSchedule.issue_number,
                                PublicationSchedule.is_suspended).filter(
                PublicationSchedule.publish_date.between(start, end),
            ).order_by(PublicationSchedule.publish_date)
            for published, number, suspended in calendar:
                if suspended:
                    self.suspensions.append(published)
                elif number is not None:
                    self.weekly[published] = number
        self.dates = list(self.weekly)
        if any(item.publication == Publication.business_school for item in items):
            for issue in db.query(BsIssue).filter(BsIssue.year.between(start.year, end.year)):
                for month in range(issue.month_start, issue.month_end + 1):
                    self.monthly[issue.year, month] = issue.issue_label

    def issue_date(self, item: OrderItem, *, first: bool) -> date | None:
        if item.publication != Publication.cbj or not item.coverage_start_date:
            return None
        left = bisect_left(self.dates, item.coverage_start_date)
        right = bisect_right(self.dates, item.coverage_end_date)
        if left >= right:
            return None
        return self.dates[left if first else right - 1]

    def boundary(self, item: OrderItem, *, first: bool) -> int | None:
        published = self.issue_date(item, first=first)
        return self.weekly[published] if published else None

    def includes_suspension(self, item: OrderItem) -> bool:
        return (item.publication == Publication.cbj
                and bisect_left(self.suspensions, item.coverage_start_date)
                < bisect_right(self.suspensions, item.coverage_end_date))

    def continues(self, old: OrderItem, new: OrderItem) -> bool:
        end, start = old.coverage_end_date, new.coverage_start_date
        if start <= end or old.order_id == new.order_id:
            return False
        if old.publication == Publication.business_school:
            # 一张合刊可能横跨两个相邻订期，只有覆盖新一期才可算续订。
            last = self.monthly.get((end.year, end.month))
            until = new.coverage_end_date
            return start == end + _DAY and (not last or last != self.monthly.get((until.year, until.month)))
        if start == end + _DAY:
            return True
        # 有日期间隔时必须由相邻正式期证明连续，不能假定跨年缺刊期都是休刊。
        previous = self.boundary(old, first=False)
        following = self.boundary(new, first=True)
        return (previous is not None and following == previous + 1
                and bisect_right(self.dates, end) == bisect_left(self.dates, start))


def normalize_reader_phone(value: str | None) -> str:
    digits = normalize(unicode_normalize("NFKC", value or ""))
    digits = re.sub(r"^(?:\+86|0086)", "", digits)
    if not re.fullmatch(r"[0-9]{7,15}", digits) or len(set(digits)) == 1:
        return ""
    return digits


@dataclass
class _Term:
    item: OrderItem
    quantity: int
    review_reason: str = ""
    target_id: int | None = None
    name: str | None = None
    contact: str | None = None
    address: str | None = None

    @cached_property
    def key(self) -> tuple[str, str, str]:
        return self.item.publication, self.item.publication_format, normalize(self.name)

    @cached_property
    def phone(self) -> str:
        return normalize_reader_phone(self.contact)

    def reminder(self, as_of: date) -> SubscriptionReminder:
        item = self.item
        return SubscriptionReminder(
            order_id=item.order_id, order_code=item.order.order_code,
            external_order_no=item.order.external_order_no, order_item_id=item.id,
            target_id=self.target_id, publication=item.publication,
            publication_format=item.publication_format,
            recipient_name=self.name, recipient_phone=self.contact,
            coverage_start_date=item.coverage_start_date, coverage_end_date=item.coverage_end_date,
            days_remaining=(item.coverage_end_date - as_of).days,
            quantity=self.quantity, remaining_quantity=self.quantity,
            status="review" if self.review_reason else "pending",
            reason=self.review_reason or "未找到同一读者、同一刊物及介质的接续订单",
        )


def _terms(
    item: OrderItem, calendar: _Calendar, duplicates: set[int],
    histories: dict[int, list[PostalAddressChange]], *, first: bool,
) -> list[_Term]:
    published = calendar.issue_date(item, first=first)
    issue = calendar.weekly[published] if published else None
    if not item.allocations:
        return [_Term(item, item.total_quantity, "缺少履约分配，请核对订户及份数")]
    if issue is None:
        # 旧单未必有完整年历；单一且无期号限制的收件人不依赖估算期号。
        if len(item.allocations) != 1 or any(
            row.effective_from_issue is not None or row.effective_until_issue is not None
            for row in [*item.allocations, *item.allocations[0].targets]
        ):
            return [_Term(item, item.total_quantity, "缺少正式刊期，无法确定生效的收件目标")]
        allocation = item.allocations[0]
    else:
        allocation = max((a for a in item.allocations if applies_to_issue(a, issue)),
                         key=lambda a: a.version_no, default=None)
    if not allocation or not allocation.targets:
        return [_Term(item, item.total_quantity, "缺少生效的履约分配或收件目标")]
    targets = sorted((t for t in allocation.targets if t.status == TargetStatus.active
                      and applies_to_issue(t, issue)), key=lambda t: t.id)
    if not targets:
        return []
    problem = ""
    if not item.coverage_start_date or item.coverage_start_date > item.coverage_end_date:
        problem = "请核对正式订期的开始和截止日期"
    elif item.order_id in duplicates:
        problem = "同一平台、店铺和来源单号存在重复订单，请核对交易"
    elif item.publication == Publication.other:
        problem = "请核对具体刊物名称"
    elif issue is None and calendar.includes_suspension(item):
        problem = "订期仅查到休刊记录，请核对实际覆盖刊期"
    elif item.coverage_start_issue is not None and calendar.weekly.get(item.coverage_start_date) != item.coverage_start_issue:
        problem = "起投期号与正式刊期不一致"
    elif sum(target.quantity for target in targets) != item.total_quantity:
        problem = "生效目标份数与明细总份数不一致"
    # 在两段订期的实际交界刊期取当时生效的收件人，避免提前读取下一版地址。
    when = published or (item.coverage_start_date if first else item.coverage_end_date)
    terms = []
    for target in targets:
        changes = histories.get(target.id, [])
        name, phone, address, _ = postal_recipient_on(target, when, changes)
        term = _Term(item, target.quantity, problem, target.id, name, phone, address)
        if any((change.unresolved_copies or len(change.copy_allocations or []) > 1)
               and (address_effective_date(change) or date.min) <= when for change in changes):
            term.review_reason = "收件信息变更涉及多份去向，请核对各订户份数"
        if not term.review_reason and (not term.phone or term.key[2] in {"", "未填写", "未知"}):
            term.review_reason = "收件人姓名或完整电话缺失，无法自动确认续订"
        terms.append(term)
    return terms


def _duplicate_orders(items: list[OrderItem]) -> set[int]:
    """同一交易的多个明细可以拆分到多个读者，历史重复建单的份数要人工核对。"""
    seen = {}
    duplicates = set()
    for item in items:
        order = item.order
        number = (order.external_order_no or "").strip().casefold()
        if not number:
            continue
        key = (*normalize_source(order.source_platform, order.source_store), number)
        first = seen.setdefault(key, order.id)
        if first != order.id:
            duplicates.update((first, order.id))
    return duplicates


def _active_items(db: Session, items: list[OrderItem], calendar: _Calendar) -> list[OrderItem]:
    stops = refund_delivery_stops(db, (item.order_id for item in items))
    active = []
    for item in items:
        scopes = stops.get(item.order_id)
        if scopes:
            last = calendar.boundary(item, first=False)
            if last is None and any(scope in (None, item.id) for scope, _ in scopes):
                continue
            if last is not None and refund_stops_issue(scopes, item.id, last):
                continue
        active.append(item)
    return active


def _apply_renewals(rows: list[SubscriptionReminder], pools: dict[tuple[int, ...], list[_Term]]) -> None:
    # 先处理能明确归属的续订，最后核对多人竞争的份数，防止一份续订被重复抵扣。
    for indexes, candidates in sorted(pools.items(), key=lambda pair: len(pair[0])):
        remaining = sum(rows[i].remaining_quantity for i in indexes)
        available = sum(term.quantity for term in candidates)
        if len(indexes) > 1 and available < remaining:
            for index in indexes:
                row = rows[index]
                if row.remaining_quantity:
                    row.status, row.reason = "review", "多条到期记录对应同一续订，份数不足以确定归属"
            continue
        for term in candidates:
            item = term.item
            copies = term.quantity
            for index in indexes:
                row = rows[index]
                quantity = min(row.remaining_quantity, copies)
                if not quantity:
                    continue
                row.renewals.append(RenewalReference(
                    order_id=item.order_id, order_code=item.order.order_code,
                    external_order_no=item.order.external_order_no, order_item_id=item.id,
                    target_id=term.target_id, coverage_start_date=item.coverage_start_date,
                    coverage_end_date=item.coverage_end_date, quantity=quantity,
                ))
                copies -= quantity
                row.renewed_quantity += quantity
                row.remaining_quantity -= quantity
                if row.remaining_quantity:
                    row.status, row.reason = "partial", f"已续订 {row.renewed_quantity} 份，仍有 {row.remaining_quantity} 份待跟进"
                else:
                    row.status, row.reason = "renewed", "收件人姓名与电话一致，正式订期衔接且份数已覆盖"
                if not copies:
                    break


def _matched_rows(db: Session, as_of: date) -> list[SubscriptionReminder]:
    deadline = as_of + timedelta(days=60)
    items = _load_items(db, as_of, deadline)
    if not items:
        return []
    calendar = _Calendar(db, items)
    active = _active_items(db, items, calendar)
    duplicates = _duplicate_orders(active)
    histories = address_histories(db, (item.id for item in active))
    # 12 月中通是同一订阅的开头，次年邮局接续段才有正式到期日。
    december_pairs = december_delivery_pairs(db, active)
    continuations = set(december_pairs.values())
    due: list[_Term] = []
    candidates: list[_Term] = []
    for item in active:
        if item.id not in december_pairs and as_of <= item.coverage_end_date <= deadline:
            due.extend(_terms(item, calendar, duplicates, histories, first=False))
        if item.id not in continuations and item.coverage_start_date and as_of < item.coverage_start_date <= item.coverage_end_date:
            candidates.extend(_terms(item, calendar, duplicates, histories, first=True))

    rows = [term.reminder(as_of) for term in due]
    by_reader = defaultdict(list)
    for index, term in enumerate(due):
        if not term.review_reason:
            by_reader[term.key, term.phone].append(index)
            # 候选单电话缺失时，同名只提示核对，不能折抵续订份数。
            by_reader[term.key, ""].append(index)
    pools = defaultdict(list)
    for term in candidates:
        matches = []
        for index in by_reader.get((term.key, term.phone), []):
            old = due[index]
            if not calendar.continues(old.item, term.item):
                continue
            if term.review_reason:
                rows[index].status = "review"
                rows[index].reason = f"接续订单需核对，{term.review_reason}"
                continue
            matches.append(index)
        if len(matches) > 1:
            address = normalize(term.address)
            exact = [i for i in matches if address and address == normalize(due[i].address)]
            matches = exact or matches
        if matches:
            pools[tuple(matches)].append(term)
    _apply_renewals(rows, pools)
    return rows


def _matches(row: SubscriptionReminder, search: str) -> bool:
    values = [row.recipient_name, row.recipient_phone, row.order_code, row.external_order_no]
    for renewal in row.renewals:
        values.extend((renewal.order_code, renewal.external_order_no))
    return any(search in normalize(value) for value in values)


def list_reminders(
    db: Session, *, as_of: date, window: ReminderWindow = "all",
    status: ReminderFilter | None = None, search: str | None = None,
    skip: int = 0, limit: int = 50,
) -> SubscriptionRemindersOut:
    """先在完整到期窗口抵扣份数，搜索、筛选和翻页不改变续订归属。"""
    rows = _matched_rows(db, as_of)
    query = normalize(search)
    if query:
        rows = [row for row in rows if _matches(row, query)]
    counts = Counter(row.status for row in rows)
    due_30 = sum(row.days_remaining <= 30 for row in rows)
    summary = ReminderSummary(
        due_30=due_30, due_60=len(rows) - due_30,
        outstanding_30=sum(row.status != "renewed" and row.days_remaining <= 30 for row in rows),
        outstanding_60=len(rows) - counts["renewed"], pending=counts["pending"],
        partial=counts["partial"], renewed=counts["renewed"], review=counts["review"],
    )
    if window != "all":
        rows = [row for row in rows if (row.days_remaining <= 30) == (window == "0-30")]
    if status == "outstanding":
        rows = [row for row in rows if row.status != "renewed"]
    elif status:
        rows = [row for row in rows if row.status == status]
    return SubscriptionRemindersOut(as_of=as_of, summary=summary, total=len(rows), rows=rows[skip:skip + limit])
