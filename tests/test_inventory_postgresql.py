import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from dotenv import load_dotenv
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
    User,
)
from app.services.inventory_service import (
    InventoryError,
    initialize_inventory_balance,
    record_stock_movement,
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

        cashier = User(
            full_name=f"Integration Cashier {suffix}",
            email=f"cashier-{suffix}@example.test",
            password_hash="integration-test-password-hash",
            role="staff",
        )
        db.session.add(cashier)
        db.session.flush()

        category = Category(
            name=f"Concurrency Test {suffix}",
            slug=f"concurrency-test-{suffix}",
        )
        db.session.add(category)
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

        orders = []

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

            orders.append(order)

        db.session.commit()

        variant_id = variant.id
        product_id = product.id
        category_id = category.id
        cashier_id = cashier.id
        order_ids = [order.id for order in orders]

    try:
        yield app, variant_id, order_ids

    finally:
        with app.app_context():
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
                    OrderItem.order_id.in_(order_ids)
                )
            )
            db.session.execute(
                delete(Payment).where(
                    Payment.order_id.in_(order_ids)
                )
            )
            db.session.execute(
                delete(Order).where(Order.id.in_(order_ids))
            )

            variant = db.session.get(ProductVariant, variant_id)
            product = db.session.get(Product, product_id)
            category = db.session.get(Category, category_id)
            cashier = db.session.get(User, cashier_id)

            if variant is not None:
                db.session.delete(variant)

            if product is not None:
                db.session.delete(product)

            if category is not None:
                db.session.delete(category)

            if cashier is not None:
                db.session.delete(cashier)

            db.session.commit()
            db.session.remove()


def test_concurrent_sales_cannot_oversell(postgres_inventory):
    app, variant_id, order_ids = postgres_inventory
    barrier = Barrier(2)

    def attempt_sale(order_id):
        with app.app_context():
            try:
                barrier.wait(timeout=10)

                record_stock_movement(
                    variant_id,
                    "SALE",
                    Decimal(-7),
                    "Concurrent POS sale integration test",
                    order_id=order_id,
                )
                db.session.commit()
                return "committed"

            except InventoryError:
                db.session.rollback()
                return "rejected"

            except Exception:
                db.session.rollback()
                raise

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(attempt_sale, order_id)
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


def test_database_rejects_sale_without_order(postgres_inventory):
    app, variant_id, _ = postgres_inventory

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
