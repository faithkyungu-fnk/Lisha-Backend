from sqlalchemy import func, or_, select

from app.extensions import db
from app.models import Order, OrderItem, User


class AdminCustomerError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _timestamp(value):
    return value.isoformat() if value is not None else None


def _customer_data(customer):
    return {
        "id": customer.id,
        "full_name": customer.full_name,
        "email": customer.email,
        "phone": customer.phone,
        "is_active": customer.is_active,
        "email_verified": customer.email_verified_at is not None,
        "phone_verified": customer.phone_verified_at is not None,
        "created_at": _timestamp(customer.created_at),
        "updated_at": _timestamp(customer.updated_at),
    }


def _order_summary(order, item_count):
    return {
        "id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "payment_method": order.payment_method,
        "collection_status": order.collection_status,
        "currency": order.currency,
        "subtotal": str(order.subtotal),
        "item_count": item_count,
        "created_at": _timestamp(order.created_at),
    }


def _validate_pagination(page, per_page):
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise AdminCustomerError("page must be a positive integer.")

    if (
        isinstance(per_page, bool)
        or not isinstance(per_page, int)
        or not 1 <= per_page <= 100
    ):
        raise AdminCustomerError("per_page must be between 1 and 100.")


def _customer_query(search=None, is_active=None):
    query = select(User).where(User.role == "customer")

    if search:
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                User.full_name.ilike(term),
                User.email.ilike(term),
                User.phone.ilike(term),
            )
        )

    if is_active is not None:
        query = query.where(User.is_active.is_(is_active))

    return query


def list_admin_customers(
    search=None,
    is_active=None,
    page=1,
    per_page=20,
):
    _validate_pagination(page, per_page)

    if search is not None:
        if not isinstance(search, str) or len(search) > 100:
            raise AdminCustomerError(
                "Search must not exceed 100 characters."
            )
        search = search.strip() or None

    if is_active is not None and not isinstance(is_active, bool):
        raise AdminCustomerError("is_active must be a boolean.")

    query = _customer_query(search, is_active)

    total = db.session.scalar(
        select(func.count()).select_from(
            query.with_only_columns(User.id).order_by(None).subquery()
        )
    ) or 0

    customers = db.session.execute(
        query
        .order_by(User.created_at.desc(), User.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).scalars().all()

    return {
        "data": [_customer_data(customer) for customer in customers],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def get_admin_customer(customer_id):
    customer = db.session.execute(
        select(User).where(
            User.id == customer_id,
            User.role == "customer",
        )
    ).scalar_one_or_none()

    if customer is None:
        return None

    order_count = db.session.scalar(
        select(func.count(Order.id)).where(
            Order.customer_id == customer.id,
            Order.channel == "ONLINE",
        )
    ) or 0

    result = _customer_data(customer)
    result["online_order_count"] = order_count
    return result


def list_admin_customer_orders(
    customer_id,
    page=1,
    per_page=20,
):
    _validate_pagination(page, per_page)

    customer_exists = db.session.scalar(
        select(User.id).where(
            User.id == customer_id,
            User.role == "customer",
        )
    )

    if customer_exists is None:
        raise AdminCustomerError("Customer not found.", 404)

    item_count_query = (
        select(func.count(OrderItem.id))
        .where(OrderItem.order_id == Order.id)
        .correlate(Order)
        .scalar_subquery()
    )

    query = select(
        Order,
        item_count_query.label("item_count"),
    ).where(
        Order.customer_id == customer_id,
        Order.channel == "ONLINE",
    )

    total = db.session.scalar(
        select(func.count(Order.id)).where(
            Order.customer_id == customer_id,
            Order.channel == "ONLINE",
        )
    ) or 0

    orders = db.session.execute(
        query
        .order_by(Order.created_at.desc(), Order.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).all()

    return {
        "data": [
            _order_summary(order, item_count)
            for order, item_count in orders
        ],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def update_admin_customer_status(customer_id, payload):
    if not isinstance(payload, dict) or set(payload) != {"is_active"}:
        raise AdminCustomerError(
            "Provide only the is_active boolean field."
        )

    is_active = payload["is_active"]

    if not isinstance(is_active, bool):
        raise AdminCustomerError("is_active must be a boolean.")

    customer = db.session.execute(
        select(User)
        .where(
            User.id == customer_id,
            User.role == "customer",
        )
        .with_for_update()
    ).scalar_one_or_none()

    if customer is None:
        raise AdminCustomerError("Customer not found.", 404)

    customer.is_active = is_active

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return _customer_data(customer)
