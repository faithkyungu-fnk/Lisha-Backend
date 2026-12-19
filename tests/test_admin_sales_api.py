from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import (
    Order,
    OrderItem,
    Payment,
    ProductVariant,
    StockMovement,
    User,
)
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)

PASSWORD = "SecureTestPassword123!"
REPORT_DATE = "2026-12-18"


@pytest.fixture
def sales_admin(app_context):
    user = User(
        full_name="Sales Admin",
        email="sales-admin@example.com",
        role="admin",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def sales_staff(app_context):
    user = User(
        full_name="Sales Cashier",
        email="sales-cashier@example.com",
        role="staff",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def sales_customer(app_context):
    user = User(
        full_name="Sales Customer",
        email="sales-customer@example.com",
        phone="0712345678",
        role="customer",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def sales_variant(app_context, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-ADMIN-SALES-001",
        pack_size=Decimal("10.000"),
        unit="kg",
        selling_price=Decimal("850.00"),
        currency="KES",
        is_active=True,
    )
    db.session.add(variant)
    db.session.flush()

    initialize_inventory_balance(
        variant.id,
        low_stock_threshold=Decimal("5.000"),
    )
    record_stock_movement(
        variant.id,
        "RECEIPT",
        Decimal("100.000"),
        "Admin sales test opening stock",
    )
    db.session.commit()
    return variant


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


def create_sale(
    *,
    variant,
    order_number,
    channel,
    payment_method,
    amount,
    quantity,
    status="SUCCESS",
    event_time=None,
    cashier=None,
    customer=None,
):
    event_time = event_time or datetime(
        2026, 12, 18, 10, 0, tzinfo=UTC
    )

    order_status = (
        "PAID"
        if status == "SUCCESS"
        else "PAYMENT_FAILED"
        if status == "FAILED"
        else "PENDING_PAYMENT"
    )

    order = Order(
        order_number=order_number,
        channel=channel,
        customer_id=customer.id if customer else None,
        cashier_id=cashier.id if cashier else None,
        status=order_status,
        payment_method=payment_method,
        collection_status=(
            "NOT_APPLICABLE" if channel == "POS" else "AWAITING_PAYMENT"
        ),
        currency="KES",
        subtotal=Decimal(amount),
        delivery_phone=(
            customer.phone if channel == "ONLINE" else None
        ),
        delivery_address=(
            "Machakos Town" if channel == "ONLINE" else None
        ),
        idempotency_key=f"sales-test-{order_number}",
        created_at=event_time,
        updated_at=event_time,
    )
    db.session.add(order)
    db.session.flush()

    item = OrderItem(
        order_id=order.id,
        product_id=variant.product_id,
        variant_id=variant.id,
        product_name="Layers Mash",
        sku=variant.sku,
        pack_size=variant.pack_size,
        unit=variant.unit,
        quantity=quantity,
        unit_price=Decimal(amount) / quantity,
        line_total=Decimal(amount),
    )
    db.session.add(item)

    payment = Payment(
        order_id=order.id,
        idempotency_key=f"payment-{order_number}",
        method=payment_method,
        provider="MPESA" if payment_method == "MPESA" else None,
        status=status,
        amount=Decimal(amount),
        phone_number=(
            "254712345678" if payment_method == "MPESA" else None
        ),
        amount_received=(
            Decimal(amount) + Decimal("100.00")
            if payment_method == "CASH"
            else None
        ),
        change_given=(
            Decimal("100.00") if payment_method == "CASH" else None
        ),
        mpesa_receipt_number=(
            f"RCP{order_number}" if payment_method == "MPESA" and status == "SUCCESS"
            else None
        ),
        transaction_date=event_time if status == "SUCCESS" else None,
        created_at=event_time,
        updated_at=event_time,
    )
    db.session.add(payment)
    db.session.flush()

    if status == "SUCCESS":
        db.session.add(
            StockMovement(
                variant_id=variant.id,
                movement_type="SALE",
                quantity_change=Decimal(-quantity),
                reason=f"Sales test {order_number}",
                order_id=order.id,
                created_at=event_time,
            )
        )

    db.session.commit()
    return order


@pytest.fixture
def sales_dataset(
    app_context,
    sales_variant,
    sales_admin,
    sales_staff,
    sales_customer,
):
    cash_sale = create_sale(
        variant=sales_variant,
        order_number="POS-SALES-0001",
        channel="POS",
        payment_method="CASH",
        amount="1700.00",
        quantity=2,
        cashier=sales_staff,
    )

    mpesa_sale = create_sale(
        variant=sales_variant,
        order_number="WEB-SALES-0001",
        channel="ONLINE",
        payment_method="MPESA",
        amount="850.00",
        quantity=1,
        customer=sales_customer,
    )

    pending_order = create_sale(
        variant=sales_variant,
        order_number="WEB-SALES-PENDING",
        channel="ONLINE",
        payment_method="MPESA",
        amount="850.00",
        quantity=1,
        status="PENDING",
        customer=sales_customer,
    )

    failed_order = create_sale(
        variant=sales_variant,
        order_number="WEB-SALES-FAILED",
        channel="ONLINE",
        payment_method="MPESA",
        amount="850.00",
        quantity=1,
        status="FAILED",
        customer=sales_customer,
    )

    return {
        "cash": cash_sale,
        "mpesa": mpesa_sale,
        "pending": pending_order,
        "failed": failed_order,
    }


def sales_url(path="/api/admin/sales"):
    return (
        f"{path}?from_date={REPORT_DATE}&to_date={REPORT_DATE}"
    )


def test_sales_requires_authentication(client):
    response = client.get(sales_url())

    assert response.status_code == 401
    assert response.get_json()["error"] == "Authentication required."


@pytest.mark.parametrize("role_fixture", ["sales_staff", "sales_customer"])
def test_sales_requires_admin_role(
    request,
    client,
    role_fixture,
):
    user = request.getfixturevalue(role_fixture)
    authenticate(client, user)

    response = client.get(sales_url())

    assert response.status_code == 403


def test_admin_can_access_sales_endpoints(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    endpoints = [
        sales_url(),
        sales_url("/api/admin/sales/summary"),
        sales_url("/api/admin/sales/reports"),
        f"/api/admin/sales/{sales_dataset['cash'].id}",
    ]

    for endpoint in endpoints:
        response = client.get(endpoint)
        assert response.status_code == 200, (
            endpoint,
            response.get_json(),
        )


def test_sales_list_only_includes_paid_orders_with_successful_payments(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    response = client.get(sales_url())

    assert response.status_code == 200

    payload = response.get_json()
    order_numbers = {
        sale["order_number"] for sale in payload["data"]
    }

    assert order_numbers == {
        "POS-SALES-0001",
        "WEB-SALES-0001",
    }
    assert payload["pagination"]["total"] == 2
    assert payload["pagination"]["pages"] == 1


def test_sales_list_returns_payment_and_party_information(
    client,
    sales_admin,
    sales_dataset,
    sales_staff,
    sales_customer,
):
    authenticate(client, sales_admin)

    response = client.get(sales_url())
    assert response.status_code == 200

    sales = {
        sale["order_number"]: sale
        for sale in response.get_json()["data"]
    }

    cash_sale = sales["POS-SALES-0001"]
    assert cash_sale["channel"] == "POS"
    assert cash_sale["payment_method"] == "CASH"
    assert cash_sale["payment_status"] == "SUCCESS"
    assert cash_sale["paid_amount"] == "1700.00"
    assert cash_sale["cashier"]["id"] == sales_staff.id
    assert cash_sale["customer"] is None

    mpesa_sale = sales["WEB-SALES-0001"]
    assert mpesa_sale["channel"] == "ONLINE"
    assert mpesa_sale["payment_method"] == "MPESA"
    assert mpesa_sale["payment_status"] == "SUCCESS"
    assert mpesa_sale["paid_amount"] == "850.00"
    assert mpesa_sale["customer"]["id"] == sales_customer.id
    assert mpesa_sale["cashier"] is None


def test_sales_summary_uses_successful_payments_and_sale_movements(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    response = client.get(
        sales_url("/api/admin/sales/summary")
    )

    assert response.status_code == 200

    data = response.get_json()["data"]

    assert data["currency"] == "KES"
    assert data["revenue"] == "2550.00"
    assert data["completed_sales"] == 2
    assert data["units_sold"] == "3.000"
    assert data["average_order_value"] == "1275.00"
    profitability = data["profitability"]
    assert profitability["fully_costed_orders"] == 0
    assert profitability["partially_costed_orders"] == 0
    assert profitability["uncosted_orders"] == 2
    assert profitability["fully_costed_revenue"] == "0.00"
    assert profitability["partially_costed_revenue"] == "0.00"
    assert profitability["uncosted_revenue"] == "2550.00"
    assert profitability["cost_of_goods_sold"] == "0.00"
    assert profitability["gross_profit"] == "0.00"
    assert profitability["gross_margin_percent"] is None
    assert "fully costed orders" in profitability["note"]
    assert data["period"]["from_date"] == REPORT_DATE
    assert data["period"]["to_date"] == REPORT_DATE
    assert data["period"]["timezone"] == "Africa/Nairobi"


def test_sales_reports_group_revenue_and_units(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    response = client.get(
        sales_url("/api/admin/sales/reports")
    )

    assert response.status_code == 200

    data = response.get_json()["data"]

    assert len(data["daily"]) == 1
    daily = data["daily"][0]

    assert daily["date"] == REPORT_DATE
    assert daily["revenue"] == "2550.00"
    assert daily["units_sold"] == "3.000"
    assert daily["fully_costed_revenue"] == "0.00"
    assert daily["cost_of_goods_sold"] == "0.00"
    assert daily["gross_profit"] == "0.00"

    methods = {
        item["method"]: item
        for item in data["payment_methods"]
    }
    assert methods["CASH"]["completed_sales"] == 1
    assert methods["CASH"]["revenue"] == "1700.00"
    assert methods["MPESA"]["completed_sales"] == 1
    assert methods["MPESA"]["revenue"] == "850.00"

    channels = {
        item["channel"]: item
        for item in data["channels"]
    }
    assert channels["POS"]["completed_sales"] == 1
    assert channels["ONLINE"]["completed_sales"] == 1

    assert data["top_products"] == [
        {
            "product_id": sales_dataset["cash"].items[0].product_id,
            "product_name": "Layers Mash",
            "sku": "LSH-ADMIN-SALES-001",
            "quantity_sold": 3,
            "revenue": "2550.00",
        }
    ]

    profitability = data["profitability"]
    assert profitability["fully_costed_orders"] == 0
    assert profitability["partially_costed_orders"] == 0
    assert profitability["uncosted_orders"] == 2
    assert profitability["fully_costed_revenue"] == "0.00"
    assert profitability["partially_costed_revenue"] == "0.00"
    assert profitability["uncosted_revenue"] == "2550.00"
    assert profitability["cost_of_goods_sold"] == "0.00"
    assert profitability["gross_profit"] == "0.00"
    assert profitability["gross_margin_percent"] is None
    assert "fully costed orders" in profitability["note"]


def test_sale_detail_returns_items_payments_and_collection_fields(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    order = sales_dataset["mpesa"]
    response = client.get(
        f"/api/admin/sales/{order.id}"
    )

    assert response.status_code == 200

    sale = response.get_json()["data"]

    assert sale["id"] == order.id
    assert sale["order_number"] == "WEB-SALES-0001"
    assert sale["channel"] == "ONLINE"
    assert sale["payment_method"] == "MPESA"
    assert sale["paid_amount"] == "850.00"
    assert len(sale["items"]) == 1
    assert sale["items"][0]["quantity"] == 1
    assert sale["items"][0]["pack_size"] == "10.000"
    assert len(sale["payments"]) == 1
    assert sale["payments"][0]["method"] == "MPESA"
    assert sale["payments"][0]["status"] == "SUCCESS"
    assert sale["delivery_phone"] == "+254712345678"
    assert sale["delivery_address"] == "Machakos Town"
    assert "collection_status" in sale
    assert "collected_at" in sale


def test_sale_detail_does_not_expose_unpaid_orders(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    for key in ("pending", "failed"):
        response = client.get(
            f"/api/admin/sales/{sales_dataset[key].id}"
        )

        assert response.status_code == 404
        assert response.get_json()["error"] == "Sale not found."


def test_sale_detail_returns_404_for_unknown_order(
    client,
    sales_admin,
):
    authenticate(client, sales_admin)

    response = client.get("/api/admin/sales/999999")

    assert response.status_code == 404
    assert response.get_json()["error"] == "Sale not found."


@pytest.mark.parametrize(
    ("query", "expected_error"),
    [
        (
            "?from_date=18-12-2026&to_date=2026-12-18",
            "from_date must use YYYY-MM-DD format.",
        ),
        (
            "?from_date=2026-02-30&to_date=2026-12-18",
            "from_date must be a valid date in YYYY-MM-DD format.",
        ),
        (
            "?from_date=2026-12-19&to_date=2026-12-18",
            "from_date cannot be later than to_date.",
        ),
        (
            "?from_date=2025-01-01&to_date=2026-12-18",
            "Date range cannot exceed 366 days.",
        ),
    ],
)
def test_sales_rejects_invalid_date_ranges(
    client,
    sales_admin,
    query,
    expected_error,
):
    authenticate(client, sales_admin)

    response = client.get(f"/api/admin/sales{query}")

    assert response.status_code == 400
    assert response.get_json()["error"] == expected_error


@pytest.mark.parametrize(
    ("query", "expected_error"),
    [
        ("?page=0", "page must be a positive integer."),
        ("?page=-1", "page must be a positive integer."),
        ("?page=abc", "page and per_page must be integers."),
        ("?per_page=0", "per_page must be between 1 and 100."),
        ("?per_page=101", "per_page must be between 1 and 100."),
    ],
)
def test_sales_rejects_invalid_pagination(
    client,
    sales_admin,
    query,
    expected_error,
):
    authenticate(client, sales_admin)

    response = client.get(f"/api/admin/sales{query}")

    assert response.status_code == 400
    assert response.get_json()["error"] == expected_error


@pytest.mark.parametrize(
    ("query", "expected_error"),
    [
        ("?channel=DELIVERY", "Invalid channel filter."),
        ("?payment_method=CARD", "Invalid payment_method filter."),
    ],
)
def test_sales_rejects_invalid_filters(
    client,
    sales_admin,
    query,
    expected_error,
):
    authenticate(client, sales_admin)

    response = client.get(f"/api/admin/sales{query}")

    assert response.status_code == 400
    assert response.get_json()["error"] == expected_error


def test_sales_filters_by_channel(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    response = client.get(
        f"{sales_url()}&channel=POS"
    )

    assert response.status_code == 200

    data = response.get_json()["data"]
    assert len(data) == 1
    assert data[0]["order_number"] == "POS-SALES-0001"


def test_sales_filters_by_payment_method(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    response = client.get(
        f"{sales_url()}&payment_method=MPESA"
    )

    assert response.status_code == 200

    data = response.get_json()["data"]
    assert len(data) == 1
    assert data[0]["order_number"] == "WEB-SALES-0001"


def test_sales_search_matches_order_number(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    response = client.get(
        f"{sales_url()}&search=POS-SALES-0001"
    )

    assert response.status_code == 200

    data = response.get_json()["data"]
    assert len(data) == 1
    assert data[0]["order_number"] == "POS-SALES-0001"


def test_sales_search_matches_customer(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    response = client.get(
        f"{sales_url()}&search=Sales%20Customer"
    )

    assert response.status_code == 200

    data = response.get_json()["data"]
    assert len(data) == 1
    assert data[0]["order_number"] == "WEB-SALES-0001"


def test_sales_rejects_search_longer_than_100_characters(
    client,
    sales_admin,
):
    authenticate(client, sales_admin)

    response = client.get(
        f"/api/admin/sales?search={'x' * 101}"
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == (
        "Search must not exceed 100 characters."
    )


def test_sales_pagination_reports_total_and_pages(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    response = client.get(
        f"{sales_url()}&page=1&per_page=1"
    )

    assert response.status_code == 200

    payload = response.get_json()
    assert len(payload["data"]) == 1
    assert payload["pagination"] == {
        "page": 1,
        "per_page": 1,
        "total": 2,
        "pages": 2,
    }

    second_page = client.get(
        f"{sales_url()}&page=2&per_page=1"
    )

    assert second_page.status_code == 200
    assert len(second_page.get_json()["data"]) == 1


def test_sales_summary_returns_zero_values_for_empty_period(
    client,
    sales_admin,
):
    authenticate(client, sales_admin)

    response = client.get(
        "/api/admin/sales/summary"
        "?from_date=2026-12-01&to_date=2026-12-01"
    )

    assert response.status_code == 200

    data = response.get_json()["data"]
    assert data["revenue"] == "0.00"
    assert data["completed_sales"] == 0
    assert data["units_sold"] == "0.000"
    assert data["average_order_value"] == "0.00"
    profitability = data["profitability"]
    assert profitability["fully_costed_orders"] == 0
    assert profitability["partially_costed_orders"] == 0
    assert profitability["uncosted_orders"] == 0
    assert profitability["gross_profit"] == "0.00"
    assert profitability["gross_margin_percent"] is None


def test_sales_reports_include_zero_revenue_days(
    client,
    sales_admin,
    sales_dataset,
):
    authenticate(client, sales_admin)

    response = client.get(
        "/api/admin/sales/reports"
        "?from_date=2026-12-17&to_date=2026-12-19"
    )

    assert response.status_code == 200

    daily = response.get_json()["data"]["daily"]

    assert [
        {
            "date": item["date"],
            "revenue": item["revenue"],
            "units_sold": item["units_sold"],
        }
        for item in daily
    ] == [
        {
            "date": "2026-12-17",
            "revenue": "0.00",
            "units_sold": "0.000",
        },
        {
            "date": "2026-12-18",
            "revenue": "2550.00",
            "units_sold": "3.000",
        },
        {
            "date": "2026-12-19",
            "revenue": "0.00",
            "units_sold": "0.000",
        },
    ]

    for item in daily:
        assert item["fully_costed_revenue"] == "0.00"
        assert item["cost_of_goods_sold"] == "0.00"
        assert item["gross_profit"] == "0.00"
