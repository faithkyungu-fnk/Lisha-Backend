from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased, joinedload, selectinload

from app.extensions import db
from app.models import (
    InventoryCostAllocation,
    Order,
    OrderItem,
    Payment,
    StockMovement,
    User,
)

BUSINESS_TIMEZONE = ZoneInfo("Africa/Nairobi")
MAX_REPORT_DAYS = 366


class AdminSalesError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _timestamp(value):
    if value is None:
        return None

    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)

    return value.isoformat()


def _money(value):
    amount = Decimal(str(value if value is not None else 0))
    return str(
        amount.quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
    )


def _decimal(value):
    amount = Decimal(str(value if value is not None else 0))
    return str(
        amount.quantize(
            Decimal("0.001"),
            rounding=ROUND_HALF_UP,
        )
    )


def _parse_date(value, field):
    if value is None:
        return None

    if (
        not isinstance(value, str)
        or len(value) != 10
        or value[4] != "-"
        or value[7] != "-"
        or not value[:4].isdigit()
        or not value[5:7].isdigit()
        or not value[8:10].isdigit()
    ):
        raise AdminSalesError(
            f"{field} must use YYYY-MM-DD format."
        )

    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise AdminSalesError(
            f"{field} must be a valid date in YYYY-MM-DD format."
        ) from None

    if parsed.isoformat() != value:
        raise AdminSalesError(
            f"{field} must use YYYY-MM-DD format."
        )

    return parsed


def _date_range(from_date=None, to_date=None):
    start_date = _parse_date(from_date, "from_date")
    end_date = _parse_date(to_date, "to_date")

    today = datetime.now(BUSINESS_TIMEZONE).date()

    if start_date is None and end_date is None:
        end_date = today
        start_date = end_date - timedelta(days=29)
    elif start_date is None:
        start_date = end_date - timedelta(days=29)
    elif end_date is None:
        end_date = today

    if start_date > end_date:
        raise AdminSalesError(
            "from_date cannot be later than to_date."
        )

    if (end_date - start_date).days + 1 > MAX_REPORT_DAYS:
        raise AdminSalesError(
            f"Date range cannot exceed {MAX_REPORT_DAYS} days."
        )

    start_local = datetime.combine(
        start_date,
        time.min,
        tzinfo=BUSINESS_TIMEZONE,
    )
    end_local = datetime.combine(
        end_date + timedelta(days=1),
        time.min,
        tzinfo=BUSINESS_TIMEZONE,
    )

    return {
        "from_date": start_date,
        "to_date": end_date,
        "start": start_local.astimezone(UTC),
        "end": end_local.astimezone(UTC),
    }


def _payment_event_time():
    # Daraja-confirmed M-Pesa transactions use transaction_date.
    # Until that is available, created_at is the safe fallback.
    return func.coalesce(
        Payment.transaction_date,
        Payment.created_at,
    )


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
        "pack_size": _decimal(item.pack_size),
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
        "transaction_date": _timestamp(payment.transaction_date),
        "created_at": _timestamp(payment.created_at),
    }


def _sale_data(order, payment, include_details=False):
    result = {
        "id": order.id,
        "order_number": order.order_number,
        "channel": order.channel,
        "status": order.status,
        "payment_method": payment.method,
        "currency": order.currency,
        "subtotal": _money(order.subtotal),
        "paid_amount": _money(payment.amount),
        "payment_status": payment.status,
        "payment_id": payment.id,
        "payment_date": _timestamp(
            payment.transaction_date or payment.created_at
        ),
        "customer": _user_data(order.customer),
        "cashier": _user_data(order.cashier),
        "created_at": _timestamp(order.created_at),
    }

    if include_details:
        result["items"] = [
            _item_data(item) for item in order.items
        ]
        result["payments"] = [
            _payment_data(item) for item in order.payments
        ]
        result["collection_status"] = order.collection_status
        result["collected_at"] = _timestamp(order.collected_at)
        result["delivery_phone"] = order.delivery_phone
        result["delivery_address"] = order.delivery_address
        result["customer_note"] = order.customer_note

    return result


def get_admin_sales_summary(from_date=None, to_date=None):
    date_range = _date_range(from_date, to_date)

    revenue_query = (
        select(
            func.coalesce(func.sum(Payment.amount), 0),
            func.count(Payment.id),
        )
        .select_from(Payment)
        .join(Order, Payment.order_id == Order.id)
        .where(
            Order.status == "PAID",
            Payment.status == "SUCCESS",
            _payment_event_time() >= date_range["start"],
            _payment_event_time() < date_range["end"],
        )
    )

    revenue, completed_sales = db.session.execute(
        revenue_query
    ).one()

    movement_query = select(
        func.coalesce(
            func.sum(-StockMovement.quantity_change),
            0,
        )
    ).where(
        StockMovement.movement_type == "SALE",
        StockMovement.created_at >= date_range["start"],
        StockMovement.created_at < date_range["end"],
    )

    units_sold = db.session.scalar(movement_query)

    revenue = Decimal(revenue or 0)
    completed_sales = int(completed_sales or 0)

    return {
        "period": {
            "from_date": date_range["from_date"].isoformat(),
            "to_date": date_range["to_date"].isoformat(),
            "timezone": "Africa/Nairobi",
        },
        "currency": "KES",
        "revenue": _money(revenue),
        "completed_sales": completed_sales,
        "units_sold": _decimal(units_sold),
        "average_order_value": _money(
            revenue / completed_sales
            if completed_sales
            else Decimal(0)
        ),
        "profit": None,
        "profit_note": (
            "Unavailable: historical inventory cost is not tracked."
        ),
    }


def list_admin_sales(
    search=None,
    channel=None,
    payment_method=None,
    from_date=None,
    to_date=None,
    page=1,
    per_page=20,
):
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise AdminSalesError("page must be a positive integer.")

    if (
        isinstance(per_page, bool)
        or not isinstance(per_page, int)
        or not 1 <= per_page <= 100
    ):
        raise AdminSalesError(
            "per_page must be between 1 and 100."
        )

    if search is not None:
        search = search.strip()

        if len(search) > 100:
            raise AdminSalesError(
                "Search must not exceed 100 characters."
            )

    if channel is not None:
        channel = channel.strip().upper()
        if channel not in {"ONLINE", "POS"}:
            raise AdminSalesError("Invalid channel filter.")

    if payment_method is not None:
        payment_method = payment_method.strip().upper()
        if payment_method not in {"CASH", "MPESA"}:
            raise AdminSalesError("Invalid payment_method filter.")

    date_range = _date_range(from_date, to_date)
    customer = aliased(User)
    cashier = aliased(User)

    query = (
        select(Order, Payment)
        .join(Payment, Payment.order_id == Order.id)
        .outerjoin(customer, Order.customer_id == customer.id)
        .outerjoin(cashier, Order.cashier_id == cashier.id)
        .options(
            joinedload(Order.customer),
            joinedload(Order.cashier),
        )
        .where(
            Order.status == "PAID",
            Payment.status == "SUCCESS",
            _payment_event_time() >= date_range["start"],
            _payment_event_time() < date_range["end"],
        )
    )

    if channel is not None:
        query = query.where(Order.channel == channel)

    if payment_method is not None:
        query = query.where(Payment.method == payment_method)

    if search:
        term = f"%{search}%"
        query = query.where(
            or_(
                Order.order_number.ilike(term),
                customer.full_name.ilike(term),
                customer.email.ilike(term),
                customer.phone.ilike(term),
                cashier.full_name.ilike(term),
                cashier.email.ilike(term),
                cashier.phone.ilike(term),
            )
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

    rows = db.session.execute(
        query
        .order_by(
            _payment_event_time().desc(),
            Order.id.desc(),
        )
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).all()

    return {
        "data": [
            _sale_data(order, payment)
            for order, payment in rows
        ],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "pages": (total + per_page - 1) // per_page,
        },
        "period": {
            "from_date": date_range["from_date"].isoformat(),
            "to_date": date_range["to_date"].isoformat(),
            "timezone": "Africa/Nairobi",
        },
    }


def get_admin_sale(order_id):

    query = (
        select(Order, Payment)
        .join(Payment, Payment.order_id == Order.id)
        .options(
            joinedload(Order.customer),
            joinedload(Order.cashier),
            selectinload(Order.items),
            selectinload(Order.payments),
        )
        .where(
            Order.id == order_id,
            Order.status == "PAID",
            Payment.status == "SUCCESS",
        )
        .order_by(Payment.id.desc())
    )

    row = db.session.execute(query).first()

    if row is None:
        return None

    order, payment = row
    return _sale_data(order, payment, include_details=True)


def get_admin_sales_reports(from_date=None, to_date=None):
    date_range = _date_range(from_date, to_date)

    payment_filter = (
        Order.status == "PAID",
        Payment.status == "SUCCESS",
        _payment_event_time() >= date_range["start"],
        _payment_event_time() < date_range["end"],
    )

    payment_rows = db.session.execute(
        select(
            Order.id,
            _payment_event_time(),
            Payment.amount,
        )
        .select_from(Payment)
        .join(Order, Payment.order_id == Order.id)
        .where(*payment_filter)
        .order_by(_payment_event_time())
    ).all()

    revenue_by_day = {}
    orders = {}

    for order_id, event_time, amount in payment_rows:
        if event_time.tzinfo is None:
            event_time = event_time.replace(tzinfo=UTC)

        local_day = event_time.astimezone(
            BUSINESS_TIMEZONE
        ).date().isoformat()

        payment_amount = Decimal(str(amount or 0))

        orders[order_id] = {
            "event_day": local_day,
            "revenue": payment_amount,
        }

        revenue_by_day[local_day] = (
            revenue_by_day.get(local_day, Decimal(0))
            + payment_amount
        )

    # Reconcile FIFO allocations against each individual sale movement.
    sale_rows = db.session.execute(
        select(
            StockMovement.id,
            StockMovement.order_id,
            -StockMovement.quantity_change,
        )
        .select_from(StockMovement)
        .join(Order, StockMovement.order_id == Order.id)
        .join(Payment, Payment.order_id == Order.id)
        .where(
            *payment_filter,
            StockMovement.movement_type == "SALE",
        )
    ).all()

    movements_by_order = {}
    movements_by_id = {}

    for movement_id, order_id, quantity in sale_rows:
        movement = {
            "quantity": Decimal(str(quantity)),
            "allocated_quantity": Decimal(0),
            "valued_quantity": Decimal(0),
            "known_cost": Decimal(0),
        }
        movements_by_order.setdefault(order_id, {})[movement_id] = movement
        movements_by_id[movement_id] = movement

    allocation_rows = db.session.execute(
        select(
            InventoryCostAllocation.stock_movement_id,
            InventoryCostAllocation.quantity,
            InventoryCostAllocation.unit_cost,
            InventoryCostAllocation.total_cost,
        )
        .select_from(InventoryCostAllocation)
        .join(
            StockMovement,
            InventoryCostAllocation.stock_movement_id == StockMovement.id,
        )
        .join(Order, StockMovement.order_id == Order.id)
        .join(Payment, Payment.order_id == Order.id)
        .where(
            *payment_filter,
            StockMovement.movement_type == "SALE",
        )
    ).all()

    for movement_id, quantity, unit_cost, total_cost in allocation_rows:
        movement = movements_by_id.get(movement_id)

        if movement is None:
            continue

        allocated_quantity = Decimal(str(quantity))
        movement["allocated_quantity"] += allocated_quantity

        # Zero is a valid cost. NULL means the allocation is unvalued.
        if unit_cost is not None and total_cost is not None:
            movement["valued_quantity"] += allocated_quantity
            movement["known_cost"] += Decimal(str(total_cost))

    profitability = {
        "fully_costed_orders": 0,
        "partially_costed_orders": 0,
        "uncosted_orders": 0,
        "fully_costed_revenue": Decimal(0),
        "partially_costed_revenue": Decimal(0),
        "uncosted_revenue": Decimal(0),
        "cost_of_goods_sold": Decimal(0),
        "known_cost_on_partial_sales": Decimal(0),
    }

    daily_costs = {}

    for order_id, order_data in orders.items():
        revenue = order_data["revenue"]
        event_day = order_data["event_day"]
        sale_movements = movements_by_order.get(order_id, {})

        order_fully_costed = bool(sale_movements)
        order_has_known_cost = False
        order_known_cost = Decimal(0)

        for movement in sale_movements.values():
            expected_quantity = movement["quantity"]
            allocated_quantity = movement["allocated_quantity"]
            valued_quantity = movement["valued_quantity"]

            movement_fully_costed = (
                expected_quantity > 0
                and allocated_quantity == expected_quantity
                and valued_quantity == expected_quantity
            )

            if not movement_fully_costed:
                order_fully_costed = False

            if valued_quantity > 0:
                order_has_known_cost = True

            order_known_cost += movement["known_cost"]

        daily = daily_costs.setdefault(
            event_day,
            {
                "fully_costed_revenue": Decimal(0),
                "cost_of_goods_sold": Decimal(0),
            },
        )

        if order_fully_costed:
            profitability["fully_costed_orders"] += 1
            profitability["fully_costed_revenue"] += revenue
            profitability["cost_of_goods_sold"] += order_known_cost

            daily["fully_costed_revenue"] += revenue
            daily["cost_of_goods_sold"] += order_known_cost

        elif order_has_known_cost:
            profitability["partially_costed_orders"] += 1
            profitability["partially_costed_revenue"] += revenue
            profitability["known_cost_on_partial_sales"] += order_known_cost

        else:
            profitability["uncosted_orders"] += 1
            profitability["uncosted_revenue"] += revenue

    gross_profit = (
        profitability["fully_costed_revenue"]
        - profitability["cost_of_goods_sold"]
    )

    fully_costed_revenue = profitability["fully_costed_revenue"]

    gross_margin_percent = (
        gross_profit / fully_costed_revenue * Decimal(100)
        if fully_costed_revenue > 0
        else None
    )

    total_revenue = sum(
        (data["revenue"] for data in orders.values()),
        Decimal(0),
    )

    cost_coverage_percent = (
        fully_costed_revenue / total_revenue * Decimal(100)
        if total_revenue > 0
        else None
    )

    # Preserve existing daily sales units, based on sale movement time.
    movement_rows = db.session.execute(
        select(
            StockMovement.created_at,
            -StockMovement.quantity_change,
        )
        .where(
            StockMovement.movement_type == "SALE",
            StockMovement.created_at >= date_range["start"],
            StockMovement.created_at < date_range["end"],
        )
        .order_by(StockMovement.created_at)
    ).all()

    units_by_day = {}

    for event_time, quantity in movement_rows:
        if event_time.tzinfo is None:
            event_time = event_time.replace(tzinfo=UTC)

        local_day = event_time.astimezone(
            BUSINESS_TIMEZONE
        ).date().isoformat()

        units_by_day[local_day] = (
            units_by_day.get(local_day, Decimal(0))
            + Decimal(str(quantity or 0))
        )

    daily = []
    current_day = date_range["from_date"]

    while current_day <= date_range["to_date"]:
        key = current_day.isoformat()
        cost_data = daily_costs.get(
            key,
            {
                "fully_costed_revenue": Decimal(0),
                "cost_of_goods_sold": Decimal(0),
            },
        )

        daily_gross_profit = (
            cost_data["fully_costed_revenue"]
            - cost_data["cost_of_goods_sold"]
        )

        daily.append(
            {
                "date": key,
                "revenue": _money(
                    revenue_by_day.get(key, Decimal(0))
                ),
                "units_sold": _decimal(
                    units_by_day.get(key, Decimal(0))
                ),
                "fully_costed_revenue": _money(
                    cost_data["fully_costed_revenue"]
                ),
                "cost_of_goods_sold": _money(
                    cost_data["cost_of_goods_sold"]
                ),
                "gross_profit": _money(daily_gross_profit),
            }
        )

        current_day += timedelta(days=1)

    payment_breakdown_rows = db.session.execute(
        select(
            Payment.method,
            func.count(Payment.id),
            func.coalesce(func.sum(Payment.amount), 0),
        )
        .select_from(Payment)
        .join(Order, Payment.order_id == Order.id)
        .where(*payment_filter)
        .group_by(Payment.method)
    ).all()

    channel_breakdown_rows = db.session.execute(
        select(
            Order.channel,
            func.count(Payment.id),
            func.coalesce(func.sum(Payment.amount), 0),
        )
        .select_from(Payment)
        .join(Order, Payment.order_id == Order.id)
        .where(*payment_filter)
        .group_by(Order.channel)
    ).all()

    top_product_rows = db.session.execute(
        select(
            OrderItem.product_id,
            OrderItem.product_name,
            OrderItem.sku,
            func.sum(OrderItem.quantity),
            func.sum(OrderItem.line_total),
        )
        .select_from(OrderItem)
        .join(Order, OrderItem.order_id == Order.id)
        .join(Payment, Payment.order_id == Order.id)
        .where(*payment_filter)
        .group_by(
            OrderItem.product_id,
            OrderItem.product_name,
            OrderItem.sku,
        )
        .order_by(
            func.sum(OrderItem.quantity).desc(),
            func.sum(OrderItem.line_total).desc(),
        )
        .limit(10)
    ).all()

    return {
        "period": {
            "from_date": date_range["from_date"].isoformat(),
            "to_date": date_range["to_date"].isoformat(),
            "timezone": "Africa/Nairobi",
        },
        "daily": daily,
        "payment_methods": [
            {
                "method": method,
                "completed_sales": int(count),
                "revenue": _money(amount),
            }
            for method, count, amount in payment_breakdown_rows
        ],
        "channels": [
            {
                "channel": channel,
                "completed_sales": int(count),
                "revenue": _money(amount),
            }
            for channel, count, amount in channel_breakdown_rows
        ],
        "top_products": [
            {
                "product_id": product_id,
                "product_name": product_name,
                "sku": sku,
                "quantity_sold": int(quantity or 0),
                "revenue": _money(revenue),
            }
            for (
                product_id,
                product_name,
                sku,
                quantity,
                revenue,
            ) in top_product_rows
        ],
        "profitability": {
            "fully_costed_orders": profitability["fully_costed_orders"],
            "partially_costed_orders": profitability["partially_costed_orders"],
            "uncosted_orders": profitability["uncosted_orders"],
            "fully_costed_revenue": _money(
                profitability["fully_costed_revenue"]
            ),
            "partially_costed_revenue": _money(
                profitability["partially_costed_revenue"]
            ),
            "uncosted_revenue": _money(
                profitability["uncosted_revenue"]
            ),
            "cost_of_goods_sold": _money(
                profitability["cost_of_goods_sold"]
            ),
            "gross_profit": _money(gross_profit),
            "gross_margin_percent": (
                _money(gross_margin_percent)
                if gross_margin_percent is not None
                else None
            ),
            "known_cost_on_partial_sales": _money(
                profitability["known_cost_on_partial_sales"]
            ),
            "cost_coverage_percent": (
                _money(cost_coverage_percent)
                if cost_coverage_percent is not None
                else None
            ),
            "currency": "KES",
            "note": (
                "Gross profit is calculated only for fully costed orders. "
                "Partially costed and uncosted sales are excluded from "
                "gross profit. Known costs on partially costed sales are "
                "shown separately. Gross profit excludes operating expenses."
            ),
        },
    }
