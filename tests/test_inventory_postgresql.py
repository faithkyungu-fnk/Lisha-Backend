import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from dotenv import load_dotenv
from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url

from app import create_app
from app.extensions import db
from app.models import (
    Category,
    InventoryBalance,
    Product,
    ProductVariant,
    StockMovement,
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
        db.session.commit()

        variant_id = variant.id
        product_id = product.id
        category_id = category.id

    try:
        yield app, variant_id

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

            variant = db.session.get(ProductVariant, variant_id)
            product = db.session.get(Product, product_id)
            category = db.session.get(Category, category_id)

            if variant is not None:
                db.session.delete(variant)

            if product is not None:
                db.session.delete(product)

            if category is not None:
                db.session.delete(category)

            db.session.commit()
            db.session.remove()


def test_concurrent_sales_cannot_oversell(postgres_inventory):
    app, variant_id = postgres_inventory
    barrier = Barrier(2)

    def attempt_sale():
        with app.app_context():
            try:
                barrier.wait(timeout=10)

                record_stock_movement(
                    variant_id,
                    "SALE",
                    Decimal(-7),
                    "Concurrent sale integration test",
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
            executor.submit(attempt_sale),
            executor.submit(attempt_sale),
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
