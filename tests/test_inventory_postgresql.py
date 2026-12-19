import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Barrier, Event

import pytest
from dotenv import load_dotenv
from flask_migrate import upgrade
from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions import db
from app.models import (
    Category,
    InventoryBalance,
    Order,
    OrderItem,
    Payment,
    Product,
    ProductVariant,
    StockMovement,
    StockReservation,
    User,
)
from app.services import reservation_service
from app.services.admin_catalogue_service import (
    CatalogueError,
    create_admin_product,
    set_product_status,
    update_admin_category,
    update_admin_product,
)
from app.services.fulfillment_service import (
    FulfillmentError,
    fulfill_paid_order,
)
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)
from app.services.payment_service import (
    record_order_payment,
)
from app.services.reservation_service import (
    ReservationError,
    reserve_order_stock,
)
from app.services.staff_orders_service import (
    StaffOrderError,
    update_staff_order_payment_method,
)


def _wait_for_lock_wait(app, backend_pid, timeout=5):
    """Wait until PostgreSQL confirms that a backend is blocked on a lock."""
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        with app.app_context():
            waiting = db.session.execute(
                text(
                    """
                    SELECT wait_event_type = 'Lock'
                    FROM pg_stat_activity
                    WHERE pid = :pid
                    """
                ),
                {"pid": backend_pid},
            ).scalar_one_or_none()
            db.session.rollback()

        if waiting:
            return

        time.sleep(0.05)

    raise AssertionError(
        f"PostgreSQL backend {backend_pid} did not enter a lock wait."
    )


@pytest.fixture
def postgres_inventory():
    if os.getenv("RUN_POSTGRES_INTEGRATION") != "1":
        pytest.skip("PostgreSQL integration tests are opt-in.")

    load_dotenv()

    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is missing.")

    source_url = make_url(database_url)

    if (
        source_url.database != "lisha_db"
        or source_url.host not in (None, "localhost", "127.0.0.1", "::1")
    ):
        raise RuntimeError(
            "Refusing to run: DATABASE_URL must point to local lisha_db."
        )

    test_url = source_url.set(database="lisha_test_db")

    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "postgres-integration-test",
        "SQLALCHEMY_DATABASE_URI": test_url.render_as_string(
            hide_password=False
        ),
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "CORS_ORIGINS": ["http://localhost:5173"],
    })

    suffix = uuid.uuid4().hex[:12]

    with app.app_context():
        database_name = db.session.execute(
            text("SELECT current_database()")
        ).scalar_one()

        if database_name != "lisha_test_db":
            raise RuntimeError(
                f"Refusing to run against unexpected database: {database_name}"
            )

        # Bring the isolated PostgreSQL integration database up to the
        # application's current Alembic head before inserting test data.
        upgrade()

        category = Category(
            name=f"Concurrency Test {suffix}",
            slug=f"concurrency-test-{suffix}",
        )

        cashier = User(
            full_name=f"Integration Cashier {suffix}",
            email=f"cashier-{suffix}@example.test",
            password_hash="integration-test-password-hash",
            role="staff",
        )
        customer = User(
            full_name=f"Integration Customer {suffix}",
            email=f"customer-{suffix}@example.test",
            password_hash="integration-test-password-hash",
        )
        db.session.add_all([cashier, customer, category])
        db.session.flush()

        product = Product(
            name=f"Concurrency Product {suffix}",
            category_id=category.id,
        )
        db.session.add(product)
        db.session.flush()

        variant = ProductVariant(
            product_id=product.id,
            sku=f"TEST-{suffix}",
            pack_size=1,
            unit="kg",
            selling_price=Decimal("100.00"),
        )
        db.session.add(variant)
        db.session.flush()

        initialize_inventory_balance(
            variant.id,
            low_stock_threshold=Decimal(2),
        )

        record_stock_movement(
            variant.id,
            "RECEIPT",
            Decimal(10),
            "Concurrency test opening stock",
        )

        pos_orders = []

        for index in range(2):
            order = Order(
                order_number=f"TEST-{suffix}-{index}",
                channel="POS",
                cashier_id=cashier.id,
                status="PAID",
                currency="KES",
                subtotal=Decimal("700.00"),
                idempotency_key=f"test-{suffix}-{index}",
            )
            db.session.add(order)
            db.session.flush()

            order.items.append(
                OrderItem(
                    product_id=product.id,
                    variant_id=variant.id,
                    product_name=product.name,
                    sku=variant.sku,
                    pack_size=Decimal("1.000"),
                    unit=variant.unit,
                    quantity=7,
                    unit_price=Decimal("100.00"),
                    line_total=Decimal("700.00"),
                )
            )

            order.payments.append(
                Payment(
                    method="CASH",
                    provider=None,
                    status="SUCCESS",
                    amount=Decimal("700.00"),
                    amount_received=Decimal("700.00"),
                    change_given=Decimal("0.00"),
                )
            )

            pos_orders.append(order)

        online_order = Order(
            order_number=f"TEST-{suffix}-ONLINE",
            channel="ONLINE",
            customer_id=customer.id,
            status="PENDING_PAYMENT",
            payment_method="MPESA",
            collection_status="AWAITING_PAYMENT",
            currency="KES",
            subtotal=Decimal("300.00"),
            delivery_phone="+254712345678",
            idempotency_key=f"online-test-{suffix}",
        )
        db.session.add(online_order)
        db.session.flush()

        online_order.items.append(
            OrderItem(
                product_id=product.id,
                variant_id=variant.id,
                product_name=product.name,
                sku=variant.sku,
                pack_size=Decimal("1.000"),
                unit=variant.unit,
                quantity=3,
                unit_price=Decimal("100.00"),
                line_total=Decimal("300.00"),
            )
        )

        db.session.commit()

        variant_id = variant.id
        product_id = product.id
        category_id = category.id
        cashier_id = cashier.id
        customer_id = customer.id
        pos_order_ids = [order.id for order in pos_orders]
        online_order_id = online_order.id
        all_order_ids = [*pos_order_ids, online_order_id]

    try:
        yield (
            app,
            variant_id,
            pos_order_ids,
            product_id,
            online_order_id,
        )

    finally:
        with app.app_context():
            db.session.execute(
                delete(StockReservation).where(
                    StockReservation.order_id.in_(all_order_ids)
                )
            )
            db.session.execute(
                delete(StockMovement).where(
                    StockMovement.variant_id == variant_id
                )
            )
            db.session.execute(
                delete(InventoryBalance).where(
                    InventoryBalance.variant_id == variant_id
                )
            )
            db.session.execute(
                delete(OrderItem).where(
                    OrderItem.order_id.in_(all_order_ids)
                )
            )
            db.session.execute(
                delete(Payment).where(
                    Payment.order_id.in_(all_order_ids)
                )
            )
            db.session.execute(
                delete(Order).where(
                    Order.id.in_(all_order_ids)
                )
            )

            variant = db.session.get(ProductVariant, variant_id)
            product = db.session.get(Product, product_id)
            category = db.session.get(Category, category_id)
            cashier = db.session.get(User, cashier_id)
            customer = db.session.get(User, customer_id)

            if variant is not None:
                db.session.delete(variant)

            if product is not None:
                db.session.delete(product)

            if category is not None:
                db.session.delete(category)

            if cashier is not None:
                db.session.delete(cashier)

            if customer is not None:
                db.session.delete(customer)

            db.session.commit()
            db.session.remove()


def test_concurrent_sales_cannot_oversell(postgres_inventory):
    app, variant_id, order_ids, _, _ = postgres_inventory
    barrier = Barrier(2)

    def attempt_fulfillment(order_id):
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                barrier.wait(timeout=10)

                fulfill_paid_order(order_id)
                db.session.commit()
                return "committed"

            except FulfillmentError:
                db.session.rollback()
                return "rejected"

            except Exception:
                db.session.rollback()
                raise

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(attempt_fulfillment, order_id)
            for order_id in order_ids
        ]
        results = [future.result(timeout=20) for future in futures]

    assert results.count("committed") == 1
    assert results.count("rejected") == 1

    with app.app_context():
        balance = db.session.execute(
            select(InventoryBalance).where(
                InventoryBalance.variant_id == variant_id
            )
        ).scalar_one()

        sales = db.session.execute(
            select(StockMovement).where(
                StockMovement.variant_id == variant_id,
                StockMovement.movement_type == "SALE",
            )
        ).scalars().all()

        assert balance.quantity_on_hand == Decimal("3.000")
        assert len(sales) == 1
        assert sales[0].quantity_change == Decimal("-7.000")
        assert sales[0].order_id in order_ids

def test_reservation_waits_for_product_deactivation_lock(
    postgres_inventory,
):
    app, _variant_id, _order_ids, product_id, online_order_id = (
        postgres_inventory
    )

    product_lock_acquired = Event()
    release_product_lock = Event()
    reservation_started = Event()
    reservation_backend = {}

    def deactivate_product_while_holding_lock():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))

                product = db.session.execute(
                    select(Product)
                    .where(Product.id == product_id)
                    .with_for_update()
                ).scalar_one()

                product.is_active = False
                db.session.flush()

                product_lock_acquired.set()

                if not release_product_lock.wait(timeout=8):
                    raise TimeoutError(
                        "Timed out waiting to release the product lock."
                    )

                db.session.commit()
                return "deactivated"

            except Exception:
                db.session.rollback()
                raise

    def attempt_reservation():
        with app.app_context():
            try:
                if not product_lock_acquired.wait(timeout=5):
                    raise TimeoutError(
                        "Product deactivation did not acquire its lock."
                    )

                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                reservation_backend["pid"] = db.session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                reservation_started.set()

                reserve_order_stock(
                    online_order_id,
                    datetime.now(UTC) + timedelta(minutes=5),
                )
                db.session.commit()
                return "reserved"

            except ReservationError:
                db.session.rollback()
                return "rejected"

            except Exception:
                db.session.rollback()
                raise

    with ThreadPoolExecutor(max_workers=2) as executor:
        deactivation = executor.submit(
            deactivate_product_while_holding_lock
        )

        assert product_lock_acquired.wait(timeout=5), (
            "Deactivation did not acquire the product lock."
        )

        reservation = executor.submit(attempt_reservation)

        try:
            assert reservation_started.wait(timeout=5), (
                "Reservation did not start."
            )

            _wait_for_lock_wait(
                app,
                reservation_backend["pid"],
            )
        finally:
            release_product_lock.set()

        assert deactivation.result(timeout=10) == "deactivated"
        assert reservation.result(timeout=10) == "rejected"

    with app.app_context():
        product = db.session.get(Product, product_id)

        assert product.is_active is False

        assert (
            db.session.query(StockReservation)
            .filter_by(order_id=online_order_id)
            .count()
            == 0
        )


def test_product_deactivation_waits_for_reservation_lock(
    postgres_inventory,
    monkeypatch,
):
    app, _variant_id, _order_ids, product_id, online_order_id = (
        postgres_inventory
    )

    reservation_lock_acquired = Event()
    release_reservation = Event()
    deactivation_started = Event()
    deactivation_backend = {}

    original_lock_and_validate = (
        reservation_service._lock_and_validate_inventory
    )

    def pause_after_reservation_acquires_inventory_locks(variant_ids):
        balances = original_lock_and_validate(variant_ids)

        # The reservation now holds the balance lock, shared Product lock,
        # and shared ProductVariant lock.
        reservation_lock_acquired.set()

        if not release_reservation.wait(timeout=8):
            raise TimeoutError(
                "Timed out waiting to release reservation locks."
            )

        return balances

    monkeypatch.setattr(
        reservation_service,
        "_lock_and_validate_inventory",
        pause_after_reservation_acquires_inventory_locks,
    )

    def create_reservation():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))

                reservations = reserve_order_stock(
                    online_order_id,
                    datetime.now(UTC) + timedelta(minutes=5),
                )
                db.session.commit()

                return len(reservations)

            except Exception:
                db.session.rollback()
                raise

    def deactivate_product():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                deactivation_backend["pid"] = db.session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                deactivation_started.set()

                result = set_product_status(product_id, False)

                if result is None:
                    raise AssertionError(
                        "Product disappeared during deactivation."
                    )

                return result

            except Exception:
                db.session.rollback()
                raise

    with ThreadPoolExecutor(max_workers=2) as executor:
        reservation = executor.submit(create_reservation)

        assert reservation_lock_acquired.wait(timeout=5), (
            "Reservation did not acquire its inventory locks."
        )

        deactivation = executor.submit(deactivate_product)

        try:
            assert deactivation_started.wait(timeout=5), (
                "Product deactivation did not start."
            )

            _wait_for_lock_wait(
                app,
                deactivation_backend["pid"],
            )
        finally:
            release_reservation.set()

        assert reservation.result(timeout=10) == 1
        deactivation.result(timeout=10)

    with app.app_context():
        product = db.session.get(Product, product_id)

        reservations = (
            db.session.query(StockReservation)
            .filter_by(order_id=online_order_id)
            .all()
        )

        assert product.is_active is False
        assert len(reservations) == 1
        assert reservations[0].status == "RESERVED"
        assert reservations[0].quantity == 3


def test_database_rejects_sale_without_order(postgres_inventory):
    app, variant_id, _order_ids, _, _ = postgres_inventory

    with app.app_context():
        invalid_sale = StockMovement(
            variant_id=variant_id,
            movement_type="SALE",
            quantity_change=Decimal(-1),
            reason="Must be rejected because order_id is missing",
            order_id=None,
        )
        db.session.add(invalid_sale)

        with pytest.raises(IntegrityError):
            db.session.flush()

        db.session.rollback()


def test_category_deactivation_waits_for_product_reassignment_lock(
    postgres_inventory,
    monkeypatch,
):
    app, _variant_id, _order_ids, product_id, _online_order_id = (
        postgres_inventory
    )

    with app.app_context():
        product = db.session.get(Product, product_id)
        original_category_id = product.category_id

        target = Category(
            name=f"Reassignment Target {uuid.uuid4().hex[:12]}",
            slug=f"reassignment-target-{uuid.uuid4().hex[:12]}",
        )
        db.session.add(target)
        db.session.commit()
        target_category_id = target.id

    reassignment_lock_acquired = Event()
    release_reassignment = Event()
    deactivation_started = Event()
    deactivation_backend = {}

    from app.services import admin_catalogue_service

    original_get_category = (
        admin_catalogue_service._get_active_category_for_update
    )

    def pause_after_category_shared_lock(category_id):
        category = original_get_category(category_id)

        if category_id == target_category_id:
            reassignment_lock_acquired.set()

            if not release_reassignment.wait(timeout=8):
                raise TimeoutError(
                    "Timed out waiting to release reassignment lock."
                )

        return category

    monkeypatch.setattr(
        admin_catalogue_service,
        "_get_active_category_for_update",
        pause_after_category_shared_lock,
    )

    def reassign_product():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                update_admin_product(
                    product_id,
                    {"category_id": target_category_id},
                )
                return "reassigned"
            except Exception:
                db.session.rollback()
                raise

    def deactivate_category():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                deactivation_backend["pid"] = db.session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                deactivation_started.set()

                update_admin_category(
                    target_category_id,
                    {"is_active": False},
                )
                return "deactivated"
            except Exception:
                db.session.rollback()
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            reassignment = executor.submit(reassign_product)

            assert reassignment_lock_acquired.wait(timeout=5), (
                "Reassignment did not acquire its category shared lock."
            )

            deactivation = executor.submit(deactivate_category)

            try:
                assert deactivation_started.wait(timeout=5), (
                    "Category deactivation did not start."
                )
                _wait_for_lock_wait(app, deactivation_backend["pid"])
            finally:
                release_reassignment.set()

            assert reassignment.result(timeout=10) == "reassigned"
            assert deactivation.result(timeout=10) == "deactivated"

        with app.app_context():
            product = db.session.get(Product, product_id)
            category = db.session.get(Category, target_category_id)

            assert product.category_id == target_category_id
            assert category.is_active is False

    finally:
        with app.app_context():
            product = db.session.get(Product, product_id)

            if product is not None:
                product.category_id = original_category_id

            target = db.session.get(Category, target_category_id)

            if target is not None:
                db.session.delete(target)

            db.session.commit()


def test_product_reassignment_rejects_category_deactivated_first(
    postgres_inventory,
):
    app, _variant_id, _order_ids, product_id, _online_order_id = (
        postgres_inventory
    )

    with app.app_context():
        product = db.session.get(Product, product_id)
        original_category_id = product.category_id

        target = Category(
            name=f"Inactive Target {uuid.uuid4().hex[:12]}",
            slug=f"inactive-target-{uuid.uuid4().hex[:12]}",
        )
        db.session.add(target)
        db.session.commit()
        target_category_id = target.id

    category_lock_acquired = Event()
    release_category_lock = Event()
    reassignment_started = Event()
    reassignment_backend = {}

    def deactivate_and_hold_category():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))

                category = db.session.execute(
                    select(Category)
                    .where(Category.id == target_category_id)
                    .with_for_update()
                ).scalar_one()

                category.is_active = False
                db.session.flush()
                category_lock_acquired.set()

                if not release_category_lock.wait(timeout=8):
                    raise TimeoutError(
                        "Timed out waiting to release category lock."
                    )

                db.session.commit()
                return "deactivated"
            except Exception:
                db.session.rollback()
                raise

    def reassign_product():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                reassignment_backend["pid"] = db.session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                reassignment_started.set()

                update_admin_product(
                    product_id,
                    {"category_id": target_category_id},
                )
                return "reassigned"
            except CatalogueError:
                db.session.rollback()
                return "rejected"
            except Exception:
                db.session.rollback()
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            deactivation = executor.submit(
                deactivate_and_hold_category
            )

            assert category_lock_acquired.wait(timeout=5), (
                "Category deactivation did not acquire its row lock."
            )

            reassignment = executor.submit(reassign_product)

            try:
                assert reassignment_started.wait(timeout=5), (
                    "Product reassignment did not start."
                )
                _wait_for_lock_wait(app, reassignment_backend["pid"])
            finally:
                release_category_lock.set()

            assert deactivation.result(timeout=10) == "deactivated"
            assert reassignment.result(timeout=10) == "rejected"

        with app.app_context():
            product = db.session.get(Product, product_id)
            category = db.session.get(Category, target_category_id)

            assert product.category_id == original_category_id
            assert category.is_active is False

    finally:
        with app.app_context():
            target = db.session.get(Category, target_category_id)

            if target is not None:
                db.session.delete(target)

            db.session.commit()


def _new_product_payload(category_id):
    token = uuid.uuid4().hex[:12]
    return {
        "name": f"Concurrency Test Product {token}",
        "category_id": category_id,
        "variants": [
            {
                "sku": f"CONC-{token}".upper(),
                "pack_size": "1.000",
                "unit": "kg",
                "selling_price": "100.00",
                "currency": "KES",
            }
        ],
    }


def _delete_test_product(product_id):
    variant_ids = select(ProductVariant.id).where(
        ProductVariant.product_id == product_id
    )
    db.session.execute(
        delete(InventoryBalance).where(
            InventoryBalance.variant_id.in_(variant_ids)
        )
    )
    db.session.execute(
        delete(ProductVariant).where(
            ProductVariant.product_id == product_id
        )
    )
    db.session.execute(
        delete(Product).where(Product.id == product_id)
    )
    db.session.commit()


def test_category_deactivation_waits_for_product_creation_lock(
    postgres_inventory,
    monkeypatch,
):
    app, _variant_id, _order_ids, product_id, _online_order_id = (
        postgres_inventory
    )

    with app.app_context():
        category_id = db.session.get(Product, product_id).category_id

    creation_lock_acquired = Event()
    release_creation = Event()
    deactivation_started = Event()
    deactivation_backend = {}
    created_product_ids = []

    from app.services import admin_catalogue_service

    original_get_category = (
        admin_catalogue_service._get_active_category_for_update
    )

    def pause_after_category_shared_lock(requested_category_id):
        category = original_get_category(requested_category_id)

        if requested_category_id == category_id:
            creation_lock_acquired.set()

            if not release_creation.wait(timeout=8):
                raise TimeoutError(
                    "Timed out waiting to release product creation lock."
                )

        return category

    monkeypatch.setattr(
        admin_catalogue_service,
        "_get_active_category_for_update",
        pause_after_category_shared_lock,
    )

    def create_product():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                product = create_admin_product(
                    _new_product_payload(category_id)
                )
                created_product_ids.append(product["id"])
                return "created"
            except Exception:
                db.session.rollback()
                raise

    def deactivate_category():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                deactivation_backend["pid"] = db.session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                deactivation_started.set()

                update_admin_category(
                    category_id,
                    {"is_active": False},
                )
                return "deactivated"
            except Exception:
                db.session.rollback()
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            creation = executor.submit(create_product)

            assert creation_lock_acquired.wait(timeout=5), (
                "Product creation did not acquire its category shared lock."
            )

            deactivation = executor.submit(deactivate_category)

            try:
                assert deactivation_started.wait(timeout=5), (
                    "Category deactivation did not start."
                )
                _wait_for_lock_wait(app, deactivation_backend["pid"])
            finally:
                release_creation.set()

            assert creation.result(timeout=10) == "created"
            assert deactivation.result(timeout=10) == "deactivated"

        with app.app_context():
            created_product_id = created_product_ids[0]
            created_product = db.session.get(
                Product,
                created_product_id,
            )
            category = db.session.get(Category, category_id)

            assert created_product is not None
            assert created_product.category_id == category_id
            assert category.is_active is False

            variant = db.session.execute(
                select(ProductVariant).where(
                    ProductVariant.product_id == created_product_id
                )
            ).scalar_one()

            balance = db.session.execute(
                select(InventoryBalance).where(
                    InventoryBalance.variant_id == variant.id
                )
            ).scalar_one()

            assert balance.quantity_on_hand == Decimal("0.000")

    finally:
        with app.app_context():
            for created_product_id in created_product_ids:
                _delete_test_product(created_product_id)

            # Restore the fixture category for any later fixture operations.
            category = db.session.get(Category, category_id)

            if category is not None:
                category.is_active = True
                db.session.commit()


def test_product_creation_rejects_category_deactivated_first(
    postgres_inventory,
):
    app, _variant_id, _order_ids, product_id, _online_order_id = (
        postgres_inventory
    )

    with app.app_context():
        category_id = db.session.get(Product, product_id).category_id

    category_lock_acquired = Event()
    release_category_lock = Event()
    creation_started = Event()
    creation_backend = {}

    def deactivate_and_hold_category():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))

                category = db.session.execute(
                    select(Category)
                    .where(Category.id == category_id)
                    .with_for_update()
                ).scalar_one()

                category.is_active = False
                db.session.flush()
                category_lock_acquired.set()

                if not release_category_lock.wait(timeout=8):
                    raise TimeoutError(
                        "Timed out waiting to release category lock."
                    )

                db.session.commit()
                return "deactivated"
            except Exception:
                db.session.rollback()
                raise

    def create_product():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                creation_backend["pid"] = db.session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                creation_started.set()

                create_admin_product(_new_product_payload(category_id))
                return "created"
            except CatalogueError:
                db.session.rollback()
                return "rejected"
            except Exception:
                db.session.rollback()
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            deactivation = executor.submit(
                deactivate_and_hold_category
            )

            assert category_lock_acquired.wait(timeout=5), (
                "Category deactivation did not acquire its row lock."
            )

            creation = executor.submit(create_product)

            try:
                assert creation_started.wait(timeout=5), (
                    "Product creation did not start."
                )
                _wait_for_lock_wait(app, creation_backend["pid"])
            finally:
                release_category_lock.set()

            assert deactivation.result(timeout=10) == "deactivated"
            assert creation.result(timeout=10) == "rejected"

        with app.app_context():
            category = db.session.get(Category, category_id)

            assert category.is_active is False

            assert db.session.scalar(
                select(db.func.count()).select_from(Product).where(
                    Product.name.like("Concurrency Test Product %")
                )
            ) == 0

    finally:
        with app.app_context():
            category = db.session.get(Category, category_id)

            if category is not None:
                category.is_active = True
                db.session.commit()


def _create_unpaid_pos_order(app, cashier_id):
    """Create an isolated unpaid POS order for payment concurrency tests."""
    order_id = None
    suffix = uuid.uuid4().hex[:12]

    with app.app_context():
        order = Order(
            order_number=f"PAYMENT-CONCURRENCY-{suffix}",
            channel="POS",
            cashier_id=cashier_id,
            status="PENDING_PAYMENT",
            payment_method="UNSELECTED",
            currency="KES",
            subtotal=Decimal("700.00"),
            idempotency_key=f"payment-concurrency-{suffix}",
        )
        db.session.add(order)
        db.session.commit()
        order_id = order.id

    return order_id


def _delete_concurrency_order(app, order_id):
    """Remove only the order and payment records created by this test."""
    with app.app_context():
        db.session.execute(
            delete(Payment).where(Payment.order_id == order_id)
        )
        db.session.execute(
            delete(Order).where(Order.id == order_id)
        )
        db.session.commit()
        db.session.remove()


def test_staff_payment_method_update_waits_for_payment_lock(
    postgres_inventory,
):
    """A payment committed first must prevent a later method change."""
    app, _, pos_order_ids, _, _ = postgres_inventory

    with app.app_context():
        original_order = db.session.get(Order, pos_order_ids[0])
        cashier_id = original_order.cashier_id

    order_id = _create_unpaid_pos_order(app, cashier_id)

    payment_created = Event()
    release_payment = Event()
    staff_update_started = Event()
    staff_backend = {}

    def create_payment_and_hold_transaction():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                actor = db.session.get(User, cashier_id)

                payment, created = record_order_payment(
                    order_id=order_id,
                    actor=actor,
                    payload={
                        "method": "MPESA",
                        "phone_number": "+254712345678",
                    },
                    idempotency_key=f"concurrent-payment-{uuid.uuid4().hex}",
                )

                assert created is True
                assert payment.status == "PENDING"

                payment_created.set()

                if not release_payment.wait(timeout=8):
                    raise TimeoutError(
                        "Timed out waiting to release the payment transaction."
                    )

                db.session.commit()
                return "payment_committed"

            except Exception:
                db.session.rollback()
                raise

    def attempt_staff_update():
        with app.app_context():
            try:
                if not payment_created.wait(timeout=5):
                    raise TimeoutError(
                        "Payment transaction did not create its payment."
                    )

                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                staff_backend["pid"] = db.session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                staff_update_started.set()

                actor = db.session.get(User, cashier_id)

                update_staff_order_payment_method(
                    actor=actor,
                    order_id=order_id,
                    payment_method="CASH",
                )
                db.session.commit()
                return "updated"

            except StaffOrderError:
                db.session.rollback()
                return "rejected"

            except Exception:
                db.session.rollback()
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            payment_future = executor.submit(
                create_payment_and_hold_transaction
            )

            assert payment_created.wait(timeout=5), (
                "Payment creation did not acquire the order lock."
            )

            staff_future = executor.submit(attempt_staff_update)

            try:
                assert staff_update_started.wait(timeout=5), (
                    "Staff update did not start."
                )
                _wait_for_lock_wait(app, staff_backend["pid"])
            finally:
                release_payment.set()

            assert payment_future.result(timeout=10) == "payment_committed"
            assert staff_future.result(timeout=10) == "rejected"

        with app.app_context():
            order = db.session.get(Order, order_id)
            payments = db.session.scalars(
                select(Payment).where(Payment.order_id == order_id)
            ).all()

            assert order.payment_method == "MPESA"
            assert order.status == "PENDING_PAYMENT"
            assert len(payments) == 1
            assert payments[0].method == "MPESA"
            assert payments[0].status == "PENDING"

    finally:
        release_payment.set()
        _delete_concurrency_order(app, order_id)


def test_payment_creation_waits_for_staff_payment_method_lock(
    postgres_inventory,
):
    """Payment creation must observe the method selected by staff."""
    app, _, pos_order_ids, _, _ = postgres_inventory

    with app.app_context():
        original_order = db.session.get(Order, pos_order_ids[0])
        cashier_id = original_order.cashier_id

    order_id = _create_unpaid_pos_order(app, cashier_id)

    staff_update_completed = Event()
    release_staff_update = Event()
    payment_started = Event()
    payment_backend = {}

    def update_method_and_hold_transaction():
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                actor = db.session.get(User, cashier_id)

                update_staff_order_payment_method(
                    actor=actor,
                    order_id=order_id,
                    payment_method="MPESA",
                )

                staff_update_completed.set()

                if not release_staff_update.wait(timeout=8):
                    raise TimeoutError(
                        "Timed out waiting to release the staff transaction."
                    )

                db.session.commit()
                return "staff_update_committed"

            except Exception:
                db.session.rollback()
                raise

    def create_payment():
        with app.app_context():
            try:
                if not staff_update_completed.wait(timeout=5):
                    raise TimeoutError(
                        "Staff update did not acquire the order lock."
                    )

                db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
                payment_backend["pid"] = db.session.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()
                payment_started.set()

                actor = db.session.get(User, cashier_id)

                payment, created = record_order_payment(
                    order_id=order_id,
                    actor=actor,
                    payload={
                        "method": "MPESA",
                        "phone_number": "+254712345678",
                    },
                    idempotency_key=f"concurrent-payment-{uuid.uuid4().hex}",
                )

                db.session.commit()

                assert created is True
                return payment.status

            except Exception:
                db.session.rollback()
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            staff_future = executor.submit(
                update_method_and_hold_transaction
            )

            assert staff_update_completed.wait(timeout=5), (
                "Staff update did not acquire the order lock."
            )

            payment_future = executor.submit(create_payment)

            try:
                assert payment_started.wait(timeout=5), (
                    "Payment creation did not start."
                )
                _wait_for_lock_wait(app, payment_backend["pid"])
            finally:
                release_staff_update.set()

            assert (
                staff_future.result(timeout=10)
                == "staff_update_committed"
            )
            assert payment_future.result(timeout=10) == "PENDING"

        with app.app_context():
            order = db.session.get(Order, order_id)
            payments = db.session.scalars(
                select(Payment).where(Payment.order_id == order_id)
            ).all()

            assert order.payment_method == "MPESA"
            assert order.status == "PENDING_PAYMENT"
            assert len(payments) == 1
            assert payments[0].method == "MPESA"
            assert payments[0].status == "PENDING"

    finally:
        release_staff_update.set()
        _delete_concurrency_order(app, order_id)
