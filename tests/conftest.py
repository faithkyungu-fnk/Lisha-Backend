import time
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import create_app
from app.extensions import db
from app.models import Category, Product, ProductVariant, User
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)


class FakeRateLimiter:
    """Deterministic rate limiter for tests; never contacts Redis."""

    def __init__(self):
        self.login = object()
        self.registration = object()
        self.password_reset = object()
        self.calls = []
        self.result = None
        self.error = None

    def check(self, policy, identifier):
        self.calls.append({
            "policy": policy,
            "identifier": identifier,
        })

        if self.error is not None:
            raise self.error

        if self.result is not None:
            return self.result

        return SimpleNamespace(
            allowed=True,
            limit=5,
            remaining=4,
            reset=time.time() + 60,
        )


@pytest.fixture
def rate_limiter():
    return FakeRateLimiter()


@pytest.fixture
def app(rate_limiter):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret-key",
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "CORS_ORIGINS": ["http://localhost:5173"],
        "RATE_LIMITER": rate_limiter,
    })

    with app.app_context():
        db.create_all()

    yield app

    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture
def app_context(app):
    with app.app_context():
        yield


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def sample_product(app_context):
    category = Category(
        name="Poultry Feed",
        slug="poultry-feed",
    )
    db.session.add(category)
    db.session.flush()

    product = Product(
        name="Layers Mash",
        brand="Demo Brand",
        category_id=category.id,
    )
    db.session.add(product)
    db.session.commit()

    return product


PASSWORD = "SecureTestPassword123!"

@pytest.fixture
def api_cashier(app_context):
    user = User(
        full_name="API POS Cashier",
        email="api-pos-cashier@example.com",
        role="staff",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def api_admin(app_context):
    user = User(
        full_name="API POS Admin",
        email="api-pos-admin@example.com",
        role="admin",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def api_customer(app_context):
    user = User(
        full_name="API POS Customer",
        email="api-pos-customer@example.com",
        role="customer",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def api_pos_variant(app_context, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-API-POS-001",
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
        low_stock_threshold=Decimal(5),
    )
    record_stock_movement(
        variant.id,
        "RECEIPT",
        Decimal(10),
        "API POS test opening stock",
    )
    db.session.commit()
    return variant


@pytest.fixture
def api_pos_payload(api_pos_variant):
    return {
        "items": [
            {
                "variant_id": api_pos_variant.id,
                "quantity": 2,
            }
        ]
    }
