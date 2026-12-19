from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db
from app.models import Order, Payment, User

ORDER_STATUSES = {
    "PENDING_PAYMENT",
    "PAID",
    "PAYMENT_FAILED",
    "CANCELLED",
    "EXPIRED",
}
ORDER_CHANNELS = {"ONLINE", "POS"}
PAYMENT_METHODS = {"UNSELECTED", "CASH", "MPESA"}
COLLECTION_STATUSES = {
    "NOT_TRACKED",
    "NOT_APPLICABLE",
    "AWAITING_PAYMENT",
    "READY_FOR_COLLECTION",
    "COLLECTED",
    "EXPIRED",
    "CANCELLED",
}


class StaffOrderError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _timestamp(value):
    return value.isoformat() if value is not None else None


def _money(value):
    return str(value) if value is not None else None


def _staff_order_data(order, include_details=False):
    customer = order.customer
    cashier = order.cashier
    collected_by = order.collected_by

    result = {
        "id": order.id,
        "order_number": order.order_number,
        "channel": order.channel,
        "status": order.status,
        "payment_method": order.payment_method,
        "collection_status": order.collection_status,
        "currency": order.currency,
        "subtotal": _money(order.subtotal),
        "customer": (
            {
                "full_name": customer.full_name,
                "phone": customer.phone or order.delivery_phone,
            }
            if customer is not None
            else None
        ),
        "cashier": (
            {
                "id": cashier.id,
                "full_name": cashier.full_name,
            }
            if cashier is not None
            else None
        ),
        "collected_at": _timestamp(order.collected_at),
        "collected_by": (
            {
                "id": collected_by.id,
                "full_name": collected_by.full_name,
            }
            if collected_by is not None
            else None
        ),
        "created_at": _timestamp(order.created_at),
        "updated_at": _timestamp(order.updated_at),
    }

    if include_details:
        result["items"] = [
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
        ]
        result["payments"] = [
            {
                "method": payment.method,
                "status": payment.status,
                "amount": _money(payment.amount),
                "transaction_date": _timestamp(payment.transaction_date),
                "created_at": _timestamp(payment.created_at),
            }
            for payment in sorted(
                order.payments,
                key=lambda payment: (
                    payment.created_at,
                    payment.id,
                ),
                reverse=True,
            )
        ]

    return result


def _validate_actor(actor):
    if (
        actor is None
        or not actor.is_active
        or actor.role not in {"staff", "admin"}
    ):
        raise StaffOrderError(
            "An active staff or admin account is required.",
            403,
        )


def _staff_visibility_filter(actor):
    """Limit staff to their own POS orders and collection-ready online orders."""
    return or_(
        and_(
            Order.channel == "POS",
            Order.cashier_id == actor.id,
        ),
        and_(
            Order.channel == "ONLINE",
            Order.status == "PAID",
            Order.collection_status.in_(
                {"READY_FOR_COLLECTION", "COLLECTED"}
            ),
        ),
    )


def _validate_filters(status, channel, payment_method, collection_status):
    filters = (
        ("status", status, ORDER_STATUSES),
        ("channel", channel, ORDER_CHANNELS),
        ("payment_method", payment_method, PAYMENT_METHODS),
        ("collection_status", collection_status, COLLECTION_STATUSES),
    )

    normalized = {}

    for field, value, allowed in filters:
        if value is None or value == "":
            normalized[field] = None
            continue

        if not isinstance(value, str):
            raise StaffOrderError(f"Invalid {field} filter.")

        value = value.strip().upper()

        if value not in allowed:
            raise StaffOrderError(f"Invalid {field} filter.")

        normalized[field] = value

    return normalized


def list_staff_orders(
    actor,
    search=None,
    status=None,
    channel=None,
    payment_method=None,
    collection_status=None,
    page=1,
    per_page=20,
):
    _validate_actor(actor)

    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise StaffOrderError("page must be a positive integer.")

    if (
        isinstance(per_page, bool)
        or not isinstance(per_page, int)
        or not 1 <= per_page <= 100
    ):
        raise StaffOrderError("per_page must be between 1 and 100.")

    filters = _validate_filters(
        status,
        channel,
        payment_method,
        collection_status,
    )

    if search is not None:
        if not isinstance(search, str) or len(search) > 100:
            raise StaffOrderError(
                "Search must not exceed 100 characters."
            )
        search = search.strip()

    query = (
        select(Order)
        .outerjoin(User, Order.customer_id == User.id)
        .options(
            joinedload(Order.customer),
            joinedload(Order.cashier),
            joinedload(Order.collected_by),
        )
    )

    if actor.role == "staff":
        query = query.where(_staff_visibility_filter(actor))

    if search:
        term = f"%{search}%"
        query = query.where(
            or_(
                Order.order_number.ilike(term),
                Order.delivery_phone.ilike(term),
                User.full_name.ilike(term),
                User.phone.ilike(term),
            )
        )

    if filters["status"]:
        query = query.where(Order.status == filters["status"])

    if filters["channel"]:
        query = query.where(Order.channel == filters["channel"])

    if filters["payment_method"]:
        query = query.where(
            Order.payment_method == filters["payment_method"]
        )

    if filters["collection_status"]:
        query = query.where(
            Order.collection_status == filters["collection_status"]
        )

    count_query = (
        query.with_only_columns(Order.id)
        .order_by(None)
        .distinct()
        .subquery()
    )

    total = db.session.scalar(
        select(func.count()).select_from(count_query)
    ) or 0

    orders = db.session.execute(
        query
        .order_by(Order.created_at.desc(), Order.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).unique().scalars().all()

    return {
        "data": [_staff_order_data(order) for order in orders],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def get_staff_order(actor, order_id):
    _validate_actor(actor)

    query = (
        select(Order)
        .where(Order.id == order_id)
        .options(
            joinedload(Order.customer),
            joinedload(Order.cashier),
            joinedload(Order.collected_by),
            selectinload(Order.items),
            selectinload(Order.payments),
        )
    )

    if actor.role == "staff":
        query = query.where(_staff_visibility_filter(actor))

    order = db.session.execute(query).unique().scalar_one_or_none()

    if order is None:
        raise StaffOrderError("Order not found.", 404)

    return _staff_order_data(order, include_details=True)



def update_staff_order_payment_method(*, actor, order_id, payment_method):
    """Change the payment method on an unpaid POS order without editing payments."""
    _validate_actor(actor)

    if not isinstance(payment_method, str):
        raise StaffOrderError("payment_method must be CASH or MPESA.")

    payment_method = payment_method.strip().upper()

    if payment_method not in {"CASH", "MPESA"}:
        raise StaffOrderError("payment_method must be CASH or MPESA.")

    query = (
        select(Order)
        .where(Order.id == order_id)
        .with_for_update()
    )

    if actor.role == "staff":
        query = query.where(_staff_visibility_filter(actor))

    order = db.session.execute(query).scalar_one_or_none()

    if order is None:
        raise StaffOrderError("Order not found.", 404)

    if order.channel != "POS":
        raise StaffOrderError(
            "Only POS orders can have their payment method changed.",
            409,
        )

    if order.status != "PENDING_PAYMENT":
        raise StaffOrderError(
            "Only unpaid orders can have their payment method changed.",
            409,
        )

    existing_payment_id = db.session.scalar(
        select(Payment.id)
        .where(Payment.order_id == order.id)
        .limit(1)
    )

    if existing_payment_id is not None:
        raise StaffOrderError(
            "The payment method cannot be changed because a payment "
            "record already exists for this order.",
            409,
        )

    order.payment_method = payment_method
    db.session.flush()

    return _staff_order_data(order)


def list_active_staff_directory(actor):
    """Return the minimal staff information needed for task assignment."""
    _validate_actor(actor)

    users = db.session.execute(
        select(User.id, User.full_name, User.email, User.phone)
        .where(
            User.role == "staff",
            User.is_active.is_(True),
        )
        .order_by(User.full_name.asc(), User.id.asc())
    ).all()

    return {
        "data": [
            {
                "id": user.id,
                "full_name": user.full_name,
                "email": user.email,
                "phone": user.phone,
            }
            for user in users
        ]
    }
