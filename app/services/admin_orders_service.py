from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased, joinedload, selectinload

from app.extensions import db
from app.models import Order, User

BUSINESS_TIMEZONE = ZoneInfo("Africa/Nairobi")


class AdminOrderError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _timestamp(value):
    return value.isoformat() if value is not None else None


def _money(value):
    return str(value) if value is not None else None


def _user_data(user):
    if user is None:
        return None

    return {
        "id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "phone": user.phone,
        "role": user.role,
    }


def _item_data(item):
    return {
        "id": item.id,
        "product_id": item.product_id,
        "variant_id": item.variant_id,
        "product_name": item.product_name,
        "sku": item.sku,
        "pack_size": _money(item.pack_size),
        "unit": item.unit,
        "quantity": item.quantity,
        "unit_price": _money(item.unit_price),
        "line_total": _money(item.line_total),
    }


def _payment_data(payment):
    return {
        "id": payment.id,
        "method": payment.method,
        "provider": payment.provider,
        "status": payment.status,
        "amount": _money(payment.amount),
        "amount_received": _money(payment.amount_received),
        "change_given": _money(payment.change_given),
        "phone_number": payment.phone_number,
        "mpesa_receipt_number": payment.mpesa_receipt_number,
        "result_code": payment.result_code,
        "result_description": payment.result_description,
        "transaction_date": _timestamp(payment.transaction_date),
        "created_at": _timestamp(payment.created_at),
        "updated_at": _timestamp(payment.updated_at),
    }


def _reservation_data(reservation):
    return {
        "id": reservation.id,
        "variant_id": reservation.variant_id,
        "quantity": reservation.quantity,
        "status": reservation.status,
        "expires_at": _timestamp(reservation.expires_at),
        "created_at": _timestamp(reservation.created_at),
        "updated_at": _timestamp(reservation.updated_at),
    }


def _order_data(order, include_details=False):
    result = {
        "id": order.id,
        "order_number": order.order_number,
        "channel": order.channel,
        "status": order.status,
        "payment_method": order.payment_method,
        "collection_status": order.collection_status,
        "currency": order.currency,
        "subtotal": _money(order.subtotal),
        "delivery_phone": order.delivery_phone,
        "delivery_address": order.delivery_address,
        "customer_note": order.customer_note,
        "customer": _user_data(order.customer),
        "cashier": _user_data(order.cashier),
        "collected_at": _timestamp(order.collected_at),
        "collected_by": _user_data(order.collected_by),
        "created_at": _timestamp(order.created_at),
        "updated_at": _timestamp(order.updated_at),
    }

    if include_details:
        result["items"] = [
            _item_data(item) for item in order.items
        ]
        result["payments"] = [
            _payment_data(payment) for payment in order.payments
        ]
        result["stock_reservations"] = [
            _reservation_data(reservation)
            for reservation in order.stock_reservations
        ]

    return result


def _parse_date(value, field):
    if value is None:
        return None

    if not isinstance(value, str) or len(value) != 10:
        raise AdminOrderError(
            f"{field} must use YYYY-MM-DD format."
        )

    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise AdminOrderError(
            f"{field} must be a valid date in YYYY-MM-DD format."
        ) from None

    if parsed.isoformat() != value:
        raise AdminOrderError(
            f"{field} must use YYYY-MM-DD format."
        )

    return parsed


def _order_query():
    customer = aliased(User)
    cashier = aliased(User)

    query = (
        select(Order)
        .outerjoin(customer, Order.customer_id == customer.id)
        .outerjoin(cashier, Order.cashier_id == cashier.id)
        .options(
            joinedload(Order.customer),
            joinedload(Order.cashier),
            joinedload(Order.collected_by),
            selectinload(Order.items),
            selectinload(Order.payments),
            selectinload(Order.stock_reservations),
        )
    )

    return query, customer, cashier


def list_admin_orders(
    search=None,
    status=None,
    channel=None,
    payment_method=None,
    collection_status=None,
    from_date=None,
    to_date=None,
    page=1,
    per_page=20,
):
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise AdminOrderError("page must be a positive integer.")

    if (
        isinstance(per_page, bool)
        or not isinstance(per_page, int)
        or not 1 <= per_page <= 100
    ):
        raise AdminOrderError(
            "per_page must be between 1 and 100."
        )

    start_date = _parse_date(from_date, "from_date")
    end_date = _parse_date(to_date, "to_date")

    if start_date and end_date and start_date > end_date:
        raise AdminOrderError(
            "from_date cannot be later than to_date."
        )

    query, customer, cashier = _order_query()

    if search:
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                Order.order_number.ilike(term),
                Order.delivery_phone.ilike(term),
                customer.full_name.ilike(term),
                customer.email.ilike(term),
                customer.phone.ilike(term),
                cashier.full_name.ilike(term),
                cashier.email.ilike(term),
                cashier.phone.ilike(term),
            )
        )

    if status is not None:
        query = query.where(Order.status == status)

    if channel is not None:
        query = query.where(Order.channel == channel)

    if payment_method is not None:
        query = query.where(
            Order.payment_method == payment_method
        )

    if collection_status is not None:
        query = query.where(
            Order.collection_status == collection_status
        )

    if start_date is not None:
        start = datetime.combine(
            start_date,
            time.min,
            tzinfo=BUSINESS_TIMEZONE,
        ).astimezone(UTC)
        query = query.where(Order.created_at >= start)

    if end_date is not None:
        end_exclusive = datetime.combine(
            end_date + timedelta(days=1),
            time.min,
            tzinfo=BUSINESS_TIMEZONE,
        ).astimezone(UTC)
        query = query.where(Order.created_at < end_exclusive)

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
        "data": [_order_data(order) for order in orders],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def get_admin_order(order_id):
    order = db.session.execute(
        select(Order)
        .where(Order.id == order_id)
        .options(
            joinedload(Order.customer),
            joinedload(Order.cashier),
            joinedload(Order.collected_by),
            selectinload(Order.items),
            selectinload(Order.payments),
            selectinload(Order.stock_reservations),
        )
    ).unique().scalar_one_or_none()

    if order is None:
        return None

    return _order_data(order, include_details=True)


def collect_admin_order(order_id, actor):
    if (
        actor is None
        or not actor.is_active
        or actor.role not in {"staff", "admin"}
    ):
        raise AdminOrderError(
            "An active staff or admin account is required.",
            403,
        )

    try:
        order = db.session.execute(
            select(Order)
            .where(Order.id == order_id)
            .with_for_update()
        ).scalar_one_or_none()

        if order is None:
            raise AdminOrderError("Order not found.", 404)

        # A repeated request must not overwrite the original audit record.
        if order.collection_status == "COLLECTED":
            result = {
                "data": {
                    "id": order.id,
                    "order_number": order.order_number,
                    "channel": order.channel,
                    "status": order.status,
                    "collection_status": order.collection_status,
                    "collected_at": _timestamp(order.collected_at),
                    "collected_by": _user_data(
                        db.session.get(User, order.collected_by_id)
                    ),
                },
                "already_collected": True,
            }
            db.session.rollback()
            return result

        if order.channel != "ONLINE":
            raise AdminOrderError(
                "Only online pickup orders can be collected.",
                409,
            )

        if order.status != "PAID":
            raise AdminOrderError(
                "Only paid orders can be collected.",
                409,
            )

        if order.collection_status != "READY_FOR_COLLECTION":
            raise AdminOrderError(
                "This order is not ready for collection.",
                409,
            )

        order.collection_status = "COLLECTED"
        order.collected_at = datetime.now(UTC)
        order.collected_by_id = actor.id

        db.session.flush()

        result = {
            "data": {
                "id": order.id,
                "order_number": order.order_number,
                "channel": order.channel,
                "status": order.status,
                "collection_status": order.collection_status,
                "collected_at": _timestamp(order.collected_at),
                "collected_by": _user_data(actor),
            },
            "already_collected": False,
        }

        db.session.commit()
        return result

    except Exception:
        db.session.rollback()
        raise
