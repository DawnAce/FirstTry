"""Unified order timeline assembled from order and postal audit sources."""

from collections.abc import Iterator

from sqlalchemy.orm import Session, lazyload, selectinload

from app.models import (
    Invoice,
    InvoiceType,
    OrderEvent,
    PostalDelivery,
    ShippingDetail,
    ShippingDetailSourceType,
    ShippingPackage,
    ShippingPackageAllocation,
    PostalComplaintHandlingRecord,
    PostalTicket,
    PostalTicketEventType,
    PostalTicketType,
)
from app.services.postal_ticket_service import linked_to_order_clause


def _value(value):
    return value.value if hasattr(value, "value") else value


def _delivery_no(external_order_no):
    if external_order_no and "-" in external_order_no:
        return external_order_no.split("-", 1)[1]
    return external_order_no


def _ticket_created_type(ticket_type) -> str:
    return {
        PostalTicketType.complaint.value: "postal_complaint_created",
        PostalTicketType.address.value: "postal_address_change_created",
        PostalTicketType.follow.value: "postal_follow_up_created",
    }[_value(ticket_type)]


def _ticket_event_type(event_type) -> str:
    return {
        PostalTicketEventType.handling.value: "postal_complaint_handled",
        PostalTicketEventType.follow_up.value: "postal_complaint_followed_up",
        PostalTicketEventType.address_applied.value: "postal_address_change_applied",
        PostalTicketEventType.makeup_created.value: "postal_makeup_created",
        PostalTicketEventType.makeup_shipped.value: "postal_makeup_shipped",
        PostalTicketEventType.makeup_completed.value: "postal_makeup_completed",
        PostalTicketEventType.makeup_cancelled.value: "postal_makeup_cancelled",
    }[_value(event_type)]


def _ticket_payload(ticket: PostalTicket) -> dict:
    ticket_type = _value(ticket.type)
    payload = {
        "ticket_id": ticket.id,
        "delivery_no": _delivery_no(ticket.external_order_no),
        "recipient_name": ticket.snap_name or ticket.new_name or ticket.old_name,
        "business_date": None,
    }
    if ticket_type == PostalTicketType.complaint.value:
        payload.update(
            business_date=ticket.complaint_date.isoformat() if ticket.complaint_date else None,
            summary=ticket.missing_issues,
            status=_value(ticket.status),
            handling_count=ticket.handling_count,
        )
    elif ticket_type == PostalTicketType.address.value:
        payload.update(
            business_date=ticket.change_date.isoformat() if ticket.change_date else None,
            old_name=ticket.old_name,
            new_name=ticket.new_name,
            old_address=ticket.old_address,
            new_address=ticket.new_address,
            applied_to_order=ticket.applied_to_order,
        )
    else:
        payload.update(
            business_date=ticket.follow_up_date.isoformat() if ticket.follow_up_date else None,
            summary=ticket.communication_content or ticket.result,
        )
    return payload


def list_order_timeline(db: Session, order_id: int) -> list[dict]:
    """Return newest-first order activities without duplicating audit data.

    Postal rows are projected into the response at read time, preserving their
    original timestamps and avoiding a second write-only copy in order_events.
    """
    rows = [
        {
            "id": event.id,
            "stream_id": f"order:{event.id}",
            "source": "order",
            "source_id": event.id,
            "event_type": _value(event.event_type),
            "payload_json": event.payload_json,
            "operator_id": event.operator_id,
            "created_at": event.created_at,
        }
        for event in db.query(OrderEvent).filter(OrderEvent.order_id == order_id).all()
    ]

    rows.extend(_shipment_records(db, order_id))
    rows.extend(_invoice_records(db, order_id))
    rows.extend(_postal_records(db, order_id))

    tickets = (
        db.query(PostalTicket)
        .filter(linked_to_order_clause(order_id))
        .all()
    )
    for ticket in tickets:
        rows.append(
            {
                "id": ticket.id,
                "stream_id": f"postal-ticket:{ticket.id}",
                "source": "postal_ticket",
                "source_id": ticket.id,
                "event_type": _ticket_created_type(ticket.type),
                "payload_json": _ticket_payload(ticket),
                "operator_id": None,
                "created_at": ticket.created_at,
            }
        )

    ticket_ids = [ticket.id for ticket in tickets]
    if ticket_ids:
        ticket_by_id = {ticket.id: ticket for ticket in tickets}
        events = (
            db.query(PostalComplaintHandlingRecord)
            .filter(PostalComplaintHandlingRecord.ticket_id.in_(ticket_ids))
            .all()
        )
        for event in events:
            ticket = ticket_by_id[event.ticket_id]
            rows.append(
                {
                    "id": event.id,
                    "stream_id": f"postal-ticket-event:{event.id}",
                    "source": "postal_ticket_event",
                    "source_id": event.id,
                    "event_type": _ticket_event_type(event.event_type),
                    "payload_json": {
                        "ticket_id": ticket.id,
                        "delivery_no": _delivery_no(ticket.external_order_no),
                        "recipient_name": ticket.snap_name or ticket.new_name or ticket.old_name,
                        "action": event.action,
                        "follow_result": event.follow_result,
                        "result_status": event.result_status,
                    },
                    "operator_id": event.handled_by,
                    "created_at": event.handled_at,
                }
            )

    return sorted(rows, key=lambda row: (row["created_at"], row["stream_id"]), reverse=True)


def _shipment_records(db: Session, order_id: int) -> Iterator[dict]:
    """合寄按每条明细分摊的份数列示，老发货记录沿用原始实寄时间。"""
    details = db.query(ShippingDetail).options(
        lazyload("*"),
        selectinload(ShippingDetail.packages).selectinload(ShippingPackage.allocations),
        selectinload(ShippingDetail.package_allocations).joinedload(ShippingPackageAllocation.package),
    ).filter(ShippingDetail.order_id == order_id)
    for detail in details:
        shipments = [
            (package.id, package.shipped_at, package.tracking_no, package.quantity)
            for package in detail.packages if not package.allocations
        ]
        shipments.extend(
            (part.package.id, part.package.shipped_at, part.package.tracking_no, part.quantity)
            for part in detail.package_allocations
        )
        if not shipments and detail.shipped_at:
            quantity = detail.shipped_quantity if detail.shipped_quantity is not None else detail.quantity
            shipments.append((None, detail.shipped_at, detail.tracking_no, quantity))
        for package_id, shipped_at, tracking_no, quantity in shipments:
            if quantity <= 0:
                continue
            makeup = detail.source_type == ShippingDetailSourceType.complaint_makeup
            yield {
                "id": detail.id,
                "source": "shipment",
                "source_id": detail.id,
                "stream_id": f"shipment:{detail.id}:{package_id or 'legacy'}",
                "event_type": "makeup_dispatched" if makeup else "shipment_dispatched",
                "created_at": shipped_at,
                "operator_id": None,
                "payload_json": {
                    "issue_number": detail.issue_number,
                    "order_item_id": detail.order_item_id,
                    "fulfillment_target_id": detail.fulfillment_target_id,
                    "tracking_no": tracking_no,
                    "shipped_quantity": quantity,
                    "recipient_name": detail.actual_name or detail.name,
                    "shipped_address": detail.actual_address or detail.address,
                    "makeup_responsibility": detail.makeup_responsibility,
                    "freight_exempt": detail.freight_exempt,
                },
            }


def _invoice_records(db: Session, order_id: int) -> Iterator[dict]:
    for invoice in db.query(Invoice).filter(Invoice.order_id == order_id):
        yield {
            "id": invoice.id,
            "source": "invoice",
            "source_id": invoice.id,
            "stream_id": f"invoice:{invoice.id}",
            "event_type": "invoice_registered" if invoice.invoice_type == InvoiceType.normal else "invoice_reversed",
            "created_at": invoice.created_at,
            "operator_id": invoice.created_by,
            "payload_json": {
                "invoice_no": invoice.invoice_no,
                "amount": str(invoice.amount) if invoice.amount is not None else None,
                "business_date": invoice.issued_date.isoformat() if invoice.issued_date else None,
            },
        }


def _postal_records(db: Session, order_id: int) -> Iterator[dict]:
    """展示当前投递段及顶替来源。登记日期不代表实际签收。"""
    for delivery in db.query(PostalDelivery).filter(PostalDelivery.order_id == order_id):
        yield {
            "id": delivery.id,
            "source": "postal_delivery",
            "source_id": delivery.id,
            "stream_id": f"postal-delivery:{delivery.id}",
            "event_type": "postal_delivery_registered",
            "created_at": delivery.created_at,
            "operator_id": delivery.created_by,
            "payload_json": {
                "delivery_no": f"{delivery.year}-{delivery.delivery_no}",
                "order_item_id": delivery.order_item_id,
                "fulfillment_target_id": delivery.fulfillment_target_id,
                "coverage_start": delivery.coverage_start_date.isoformat() if delivery.coverage_start_date else None,
                "coverage_end": delivery.coverage_end_date.isoformat() if delivery.coverage_end_date else None,
                "copies": delivery.copies,
                "slot_status": delivery.slot_status,
                "is_archived": delivery.is_archived,
                "replaced_from_delivery_id": delivery.replaced_from_delivery_id,
                "segment_kind": delivery.segment_kind,
            },
        }
