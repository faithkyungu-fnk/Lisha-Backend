from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import Order, User
from app.services.admin_orders_service import list_admin_orders


@pytest.fixture
def orders_admin(app_context):
    user = User(
        full_name="Orders Test Admin",
        email="orders-test-admin@example.com",
        role="admin",
        is_active=True,
    )
    user.set_password("SecureTestPassword123!")
    db.session.add(user)
    db.session.commit()
    return user


def test_order_date_filter_uses_nairobi_calendar_day(orders_admin):
    timestamps = {
        # December 17 in Nairobi: must be excluded.
        "before_local_day": datetime(2026, 12, 17, 20, 59, 59, tzinfo=UTC),

        # Exactly midnight on December 18 in Nairobi: must be included.
        "at_local_start": datetime(2026, 12, 17, 21, 0, 0, tzinfo=UTC),

        # Last second of December 18 in Nairobi: must be included.
        "before_local_end": datetime(2026, 12, 18, 20, 59, 59, tzinfo=UTC),

        # Exactly midnight on December 19 in Nairobi: must be excluded.
        "at_local_end": datetime(2026, 12, 18, 21, 0, 0, tzinfo=UTC),
    }

    for order_number, created_at in timestamps.items():
        db.session.add(
            Order(
                order_number=f"TZ-{order_number}",
                channel="POS",
                cashier_id=orders_admin.id,
                status="PENDING_PAYMENT",
                payment_method="CASH",
                collection_status="NOT_APPLICABLE",
                currency="KES",
                subtotal=Decimal("0.00"),
                idempotency_key=f"tz-test-{order_number}",
                created_at=created_at,
                updated_at=created_at,
            )
        )

    db.session.commit()

    result = list_admin_orders(
        from_date="2026-12-18",
        to_date="2026-12-18",
    )

    returned_numbers = {
        order["order_number"] for order in result["data"]
    }

    assert returned_numbers == {
        "TZ-at_local_start",
        "TZ-before_local_end",
    }
    assert result["pagination"]["total"] == 2
