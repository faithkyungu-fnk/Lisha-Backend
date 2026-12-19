from decimal import Decimal

import pytest

from app.extensions import db
from app.models import Order, Payment, User
from app.services.admin_orders_service import (
    AdminOrderError,
    collect_admin_order,
)
from app.services.staff_orders_service import (
    StaffOrderError,
    get_staff_order,
    list_staff_orders,
    update_staff_order_payment_method,
)


@pytest.fixture
def staff_order_setup(app_context):
    staff = User(
        full_name="Staff One",
        email="staff-one-orders@example.com",
        role="staff",
        is_active=True,
    )
    other_staff = User(
        full_name="Staff Two",
        email="staff-two-orders@example.com",
        role="staff",
        is_active=True,
    )
    admin = User(
        full_name="Orders Admin",
        email="orders-admin-staff-tests@example.com",
        role="admin",
        is_active=True,
    )
    customer = User(
        full_name="Online Customer",
        email="online-customer-staff-tests@example.com",
        phone="+254712345678",
        role="customer",
        is_active=True,
    )

    for user in (staff, other_staff, admin, customer):
        user.set_password("SecureTestPassword123!")

    db.session.add_all([staff, other_staff, admin, customer])
    db.session.flush()

    def make_order(
        order_number,
        *,
        channel,
        status,
        payment_method,
        collection_status,
        cashier=None,
        online_customer=None,
    ):
        order = Order(
            order_number=order_number,
            channel=channel,
            status=status,
            payment_method=payment_method,
            collection_status=collection_status,
            currency="KES",
            subtotal=Decimal("1700.00"),
            cashier_id=cashier.id if cashier else None,
            customer_id=online_customer.id if online_customer else None,
            delivery_phone=(
                online_customer.phone if online_customer else None
            ),
            idempotency_key=f"staff-test-{order_number}",
        )
        db.session.add(order)
        db.session.flush()
        return order

    own_pos = make_order(
        "STAFF-OWN-POS",
        channel="POS",
        status="PENDING_PAYMENT",
        payment_method="UNSELECTED",
        collection_status="NOT_APPLICABLE",
        cashier=staff,
    )
    other_pos = make_order(
        "STAFF-OTHER-POS",
        channel="POS",
        status="PENDING_PAYMENT",
        payment_method="UNSELECTED",
        collection_status="NOT_APPLICABLE",
        cashier=other_staff,
    )
    awaiting_online = make_order(
        "STAFF-ONLINE-WAITING",
        channel="ONLINE",
        status="PENDING_PAYMENT",
        payment_method="MPESA",
        collection_status="AWAITING_PAYMENT",
        online_customer=customer,
    )
    ready_online = make_order(
        "STAFF-ONLINE-READY",
        channel="ONLINE",
        status="PAID",
        payment_method="MPESA",
        collection_status="READY_FOR_COLLECTION",
        online_customer=customer,
    )

    db.session.commit()

    return {
        "staff": staff,
        "other_staff": other_staff,
        "admin": admin,
        "customer": customer,
        "own_pos": own_pos,
        "other_pos": other_pos,
        "awaiting_online": awaiting_online,
        "ready_online": ready_online,
    }


def test_staff_list_only_includes_own_pos_and_ready_online_orders(
    staff_order_setup,
):
    setup = staff_order_setup

    result = list_staff_orders(actor=setup["staff"])

    returned_numbers = {
        item["order_number"] for item in result["data"]
    }

    assert returned_numbers == {
        "STAFF-OWN-POS",
        "STAFF-ONLINE-READY",
    }
    assert result["pagination"]["total"] == 2


def test_staff_cannot_view_another_cashiers_pos_order(
    staff_order_setup,
):
    setup = staff_order_setup

    with pytest.raises(StaffOrderError) as error:
        get_staff_order(
            actor=setup["staff"],
            order_id=setup["other_pos"].id,
        )

    assert error.value.status_code == 404


def test_staff_cannot_view_online_order_awaiting_payment(
    staff_order_setup,
):
    setup = staff_order_setup

    with pytest.raises(StaffOrderError) as error:
        get_staff_order(
            actor=setup["staff"],
            order_id=setup["awaiting_online"].id,
        )

    assert error.value.status_code == 404


def test_staff_can_view_ready_online_order_without_admin_only_fields(
    staff_order_setup,
):
    setup = staff_order_setup

    result = get_staff_order(
        actor=setup["staff"],
        order_id=setup["ready_online"].id,
    )

    assert result["order_number"] == "STAFF-ONLINE-READY"
    assert result["status"] == "PAID"
    assert result["collection_status"] == "READY_FOR_COLLECTION"
    assert result["customer"]["full_name"] == "Online Customer"

    assert "delivery_address" not in result
    assert "customer_note" not in result
    assert "stock_reservations" not in result

    for payment in result["payments"]:
        assert "mpesa_receipt_number" not in payment
        assert "result_description" not in payment
        assert "phone_number" not in payment


def test_admin_can_list_orders_outside_staff_visibility(
    staff_order_setup,
):
    setup = staff_order_setup

    result = list_staff_orders(actor=setup["admin"])

    returned_numbers = {
        item["order_number"] for item in result["data"]
    }

    assert returned_numbers == {
        "STAFF-OWN-POS",
        "STAFF-OTHER-POS",
        "STAFF-ONLINE-WAITING",
        "STAFF-ONLINE-READY",
    }
    assert result["pagination"]["total"] == 4


def test_staff_can_collect_paid_ready_online_order(
    staff_order_setup,
):
    setup = staff_order_setup

    result = collect_admin_order(
        order_id=setup["ready_online"].id,
        actor=setup["staff"],
    )

    assert result["data"]["collection_status"] == "COLLECTED"
    assert result["data"]["collected_by"]["id"] == setup["staff"].id
    assert result["already_collected"] is False

    db.session.refresh(setup["ready_online"])
    assert setup["ready_online"].collection_status == "COLLECTED"
    assert setup["ready_online"].collected_by_id == setup["staff"].id


def test_repeated_staff_collection_preserves_original_audit_record(
    staff_order_setup,
):
    setup = staff_order_setup

    first = collect_admin_order(
        order_id=setup["ready_online"].id,
        actor=setup["staff"],
    )
    second = collect_admin_order(
        order_id=setup["ready_online"].id,
        actor=setup["other_staff"],
    )

    assert first["already_collected"] is False
    assert second["already_collected"] is True
    assert second["data"]["collected_by"]["id"] == setup["staff"].id


def test_staff_cannot_collect_unpaid_online_order(
    staff_order_setup,
):
    setup = staff_order_setup

    with pytest.raises(AdminOrderError) as error:
        collect_admin_order(
            order_id=setup["awaiting_online"].id,
            actor=setup["staff"],
        )

    assert getattr(error.value, "status_code", None) == 409

    db.session.refresh(setup["awaiting_online"])
    assert setup["awaiting_online"].collection_status == "AWAITING_PAYMENT"


def test_customer_cannot_use_staff_order_service(staff_order_setup):
    setup = staff_order_setup

    with pytest.raises(StaffOrderError) as error:
        list_staff_orders(actor=setup["customer"])

    assert error.value.status_code == 403


def test_inactive_staff_cannot_use_staff_order_service(staff_order_setup):
    setup = staff_order_setup
    setup["staff"].is_active = False
    db.session.flush()

    with pytest.raises(StaffOrderError) as error:
        list_staff_orders(actor=setup["staff"])

    assert error.value.status_code == 403



def test_staff_can_change_unpaid_own_pos_payment_method(staff_order_setup):
    setup = staff_order_setup
    order = setup["own_pos"]

    result = update_staff_order_payment_method(
        actor=setup["staff"],
        order_id=order.id,
        payment_method=" mpesa ",
    )

    assert result["payment_method"] == "MPESA"

    db.session.refresh(order)
    assert order.payment_method == "MPESA"
    assert db.session.scalar(
        db.select(Payment.id).where(Payment.order_id == order.id)
    ) is None


def test_staff_cannot_change_method_when_failed_payment_exists(
    staff_order_setup,
):
    setup = staff_order_setup
    order = setup["own_pos"]

    payment = Payment(
        order_id=order.id,
        idempotency_key="failed-attempt-staff-test",
        method="MPESA",
        provider="MPESA",
        status="FAILED",
        amount=Decimal("1700.00"),
        phone_number="+254712345678",
    )
    db.session.add(payment)
    db.session.flush()

    with pytest.raises(StaffOrderError) as error:
        update_staff_order_payment_method(
            actor=setup["staff"],
            order_id=order.id,
            payment_method="CASH",
        )

    assert error.value.status_code == 409

    db.session.refresh(order)
    db.session.refresh(payment)
    assert order.payment_method == "UNSELECTED"
    assert payment.method == "MPESA"
    assert payment.status == "FAILED"


def test_staff_cannot_change_another_cashiers_pos_payment_method(
    staff_order_setup,
):
    setup = staff_order_setup

    with pytest.raises(StaffOrderError) as error:
        update_staff_order_payment_method(
            actor=setup["staff"],
            order_id=setup["other_pos"].id,
            payment_method="CASH",
        )

    assert error.value.status_code == 404


def test_staff_cannot_change_online_order_payment_method(
    staff_order_setup,
):
    setup = staff_order_setup

    with pytest.raises(StaffOrderError) as error:
        update_staff_order_payment_method(
            actor=setup["staff"],
            order_id=setup["ready_online"].id,
            payment_method="CASH",
        )

    assert error.value.status_code == 409


def test_staff_cannot_change_paid_pos_payment_method(
    staff_order_setup,
):
    setup = staff_order_setup
    order = setup["own_pos"]
    order.status = "PAID"
    db.session.flush()

    with pytest.raises(StaffOrderError) as error:
        update_staff_order_payment_method(
            actor=setup["staff"],
            order_id=order.id,
            payment_method="CASH",
        )

    assert error.value.status_code == 409


@pytest.mark.parametrize("payment_method", ["UNSELECTED", "COD", "", None, 123])
def test_staff_payment_method_update_rejects_invalid_methods(
    staff_order_setup,
    payment_method,
):
    setup = staff_order_setup

    with pytest.raises(StaffOrderError):
        update_staff_order_payment_method(
            actor=setup["staff"],
            order_id=setup["own_pos"].id,
            payment_method=payment_method,
        )
