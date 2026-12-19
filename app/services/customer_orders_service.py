from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models import Order


class CustomerOrderError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _timestamp(value):
    return value.isoformat() if value is not None else None


def _money(value):
    return str(value) if value is not None else None


def _payment_data(payment):
    # Deliberately excludes internal provider diagnostics and request IDs.
    return {
        "method": payment.method,
        "status": payment.status,
        "amount": _money(payment.amount),
        "mpesa_receipt_number": payment.mpesa_receipt_number,
        "transaction_date": _timestamp(payment.transaction_date),
        "created_at": _timestamp(payment.created_at),
    }


def _order_summary(order):
    return {
        "id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "payment_method": order.payment_method,
        "collection_status": order.collection_status,
        "currency": order.currency,
        "subtotal": _money(order.subtotal),
        "created_at": _timestamp(order.created_at),
        "updated_at": _timestamp(order.updated_at),
    }


def _order_details(order):
    result = _order_summary(order)
    result.update({
        "fulfillment_method": "PICKUP",
        "delivery_phone": order.delivery_phone,
        "customer_note": order.customer_note,
        "items": [
            {
                "product_name": item.product_name,
                "sku": item.sku,
                "pack_size": _money(item.pack_size),
                "unit": item.unit,
                "quantity": item.quantity,
                "unit_price": _money(item.unit_price),
                "line_total": _money(item.line_total),
            }
            for item in order.items
        ],
        "payments": [
            _payment_data(payment)
            for payment in sorted(
                order.payments,
                key=lambda payment: (
                    payment.created_at,
                    payment.id,
                ),
                reverse=True,
            )
        ],
    })
    return result


def list_customer_orders(customer_id, page=1, per_page=20):
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise CustomerOrderError("page must be a positive integer.")

    if (
        isinstance(per_page, bool)
        or not isinstance(per_page, int)
        or not 1 <= per_page <= 100
    ):
        raise CustomerOrderError(
            "per_page must be between 1 and 100."
        )

    # Ownership and channel restrictions are enforced in the query itself.
    base_query = select(Order).where(
        Order.customer_id == customer_id,
        Order.channel == "ONLINE",
    )

    count_query = (
        base_query.with_only_columns(Order.id)
        .order_by(None)
        .subquery()
    )
    total = db.session.scalar(
        select(func.count()).select_from(count_query)
    ) or 0

    orders = db.session.execute(
        base_query
        .order_by(Order.created_at.desc(), Order.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).scalars().all()

    return {
        "data": [_order_summary(order) for order in orders],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def get_customer_order(customer_id, order_id):
    # A missing order and another customer's order produce the same response.
    order = db.session.execute(
        select(Order)
        .where(
            Order.id == order_id,
            Order.customer_id == customer_id,
            Order.channel == "ONLINE",
        )
        .options(
            selectinload(Order.items),
            selectinload(Order.payments),
        )
    ).scalar_one_or_none()

    if order is None:
        raise CustomerOrderError("Order not found.", 404)

    return _order_details(order)
