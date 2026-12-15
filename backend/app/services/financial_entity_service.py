"""我方主体的默认归属和人工确认。订单收款、发票共用订单上的归属。"""

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import Invoice, Order, OrderEventType, Payment
from app.models.financial_entity import EntityCode
from app.schemas.financial_entity import OrderEntityConfirmation
from app.services.order_event_logger import log_event
from app.services.order_source_identity import normalize_source

_PARTNER_ENTITIES: dict[str, EntityCode] = {
    "中国邮政集团有限公司北京市报刊发行局": "press",
    "北京邮发": "press", "北京市报刊发行局": "press", "北京报刊发行局": "press",
    "中通": "press", "中通物流": "press", "中通快递": "press",
    "中通物流公司": "press", "中通快递股份有限公司": "press",
    "北京报刊零售": "media", "北京市报刊零售有限公司": "media",
    "北京报零": "media", "北京报刊零售局": "media", "北京市报刊零售公司": "media",
    "广州日报": "media", "广州日报报业经营有限公司": "media",
    "成都杂志铺": "media", "成都邮征天下": "media",
    "成都邮征天下（成都杂志铺）": "media", "成都邮征天下信息技术有限公司": "media",
}


def partner_entity(name: str) -> EntityCode | None:
    """仅新建时精确识别，改名和更换默认主体均不追改历史单据。"""
    return _PARTNER_ENTITIES.get(name.strip())


def is_corporate(method: str | None) -> bool:
    return (method or "").strip() in {"corporate_transfer", "对公转账", "对公打款", "对公汇款", "对公"}


def order_entity(platform: str | None, store: str | None, method: str | None) -> EntityCode | None:
    if is_corporate(method):
        return None
    if normalize_source(platform, store) == ("微信小程序", "CBJ+"):
        return "press"
    return "media"


def _has_financial_records(db: Session, order: Order) -> bool:
    if order.paid_amount or order.refunded_amount:
        return True
    for model in (Payment, Invoice):
        if db.query(model.id).filter(model.order_id == order.id).with_for_update().first():
            return True
    return False


def refresh_order_entity(db: Session, order: Order, patch: dict, diff: dict) -> None:
    """在修改已付金额之前判断原订单，禁止通过修改来源隐式改账。"""
    fields = ("source_platform", "source_store", "payment_method")
    if order.entity_confirmed or not any(key in patch and patch[key] != getattr(order, key) for key in fields):
        return
    code = order_entity(
        patch.get("source_platform", order.source_platform),
        patch.get("source_store", order.source_store),
        patch.get("payment_method", order.payment_method),
    )
    if code == order.entity_code:
        return
    if _has_financial_records(db, order):
        raise HTTPException(409, "该订单已收款或开票，请管理员先在订单详情确认我方主体，再调整来源或支付方式")
    diff["entity_code"] = {"from": order.entity_code, "to": code}
    order.entity_code = code


def confirm_order_entity(
    db: Session, order: Order, body: OrderEntityConfirmation, operator_id: int,
) -> None:
    """调用者持有订单行锁。保留自动归属切换为人工确认的记录。"""
    if order.entity_code != body.expected_code or order.entity_confirmed != body.expected_confirmed:
        raise HTTPException(409, "我方主体已更新，请刷新订单后核对")
    if order.entity_confirmed and order.entity_code == body.entity_code:
        return
    reason = (body.reason or "").strip()
    if order.entity_code != body.entity_code and _has_financial_records(db, order) and not reason:
        raise HTTPException(422, "已收款或开票的订单调整主体必须填写原因")
    diff = {
        "entity_code": {"from": order.entity_code, "to": body.entity_code},
        "entity_confirmed": {"from": order.entity_confirmed, "to": True},
    }
    order.entity_code = body.entity_code
    order.entity_confirmed = True
    log_event(db, order_id=order.id, event_type=OrderEventType.modified,
              payload={"diff": diff, "reason": reason}, operator_id=operator_id)


def validate_collection(order: Order, method: str | None = None) -> None:
    if not order.entity_confirmed and (is_corporate(method) or is_corporate(order.payment_method)
                                       or order.entity_code is None):
        raise HTTPException(422, "收款前请先在订单详情按对方要求确认我方主体")
