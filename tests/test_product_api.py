from decimal import Decimal

import pytest

from app.extensions import db
from app.models import (
    Category,
    InventoryBalance,
    Product,
    ProductVariant,
)


@pytest.fixture
def sample_variant(sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LAYERS-2KG",
        pack_size=Decimal("2.000"),
        unit="kg",
        selling_price=Decimal("650.00"),
    )
    db.session.add(variant)
    db.session.commit()

    return variant


def test_list_categories_returns_only_active_categories(client, app):
    with app.app_context():
        db.session.add_all([
            Category(name="Seeds", slug="seeds"),
            Category(
                name="Inactive Category",
                slug="inactive-category",
                is_active=False,
            ),
        ])
        db.session.commit()

    response = client.get("/api/categories")

    assert response.status_code == 200

    data = response.get_json()["data"]

    assert len(data) == 1
    assert data[0]["name"] == "Seeds"
    assert data[0]["slug"] == "seeds"


def test_list_products_returns_product_and_variant_data(
    client,
    sample_product,
    sample_variant,
):
    response = client.get("/api/products")

    assert response.status_code == 200

    body = response.get_json()

    assert body["pagination"]["total"] == 1
    assert len(body["data"]) == 1

    product = body["data"][0]

    assert product["name"] == "Layers Mash"
    assert product["brand"] == "Demo Brand"
    assert product["category"]["slug"] == "poultry-feed"

    assert len(product["variants"]) == 1

    variant = product["variants"][0]

    assert variant["sku"] == "LAYERS-2KG"
    assert variant["pack_size"] == "2.000"
    assert variant["unit"] == "kg"
    assert variant["selling_price"] == "650.00"
    assert variant["currency"] == "KES"
    assert variant["in_stock"] is False


def test_product_variant_reports_stock_availability(
    client,
    app,
    sample_product,
    sample_variant,
):
    with app.app_context():
        balance = InventoryBalance(
            variant_id=sample_variant.id,
            quantity_on_hand=Decimal("15.000"),
            low_stock_threshold=Decimal("5.000"),
        )
        db.session.add(balance)
        db.session.commit()

    response = client.get(f"/api/products/{sample_product.id}")

    assert response.status_code == 200

    variant = response.get_json()["data"]["variants"][0]

    assert variant["in_stock"] is True


def test_product_variant_reports_out_of_stock(
    client,
    app,
    sample_product,
    sample_variant,
):
    with app.app_context():
        balance = InventoryBalance(
            variant_id=sample_variant.id,
            quantity_on_hand=Decimal("0.000"),
            low_stock_threshold=Decimal("5.000"),
        )
        db.session.add(balance)
        db.session.commit()

    response = client.get(f"/api/products/{sample_product.id}")

    assert response.status_code == 200

    variant = response.get_json()["data"]["variants"][0]

    assert variant["in_stock"] is False


def test_product_details_returns_404_for_missing_product(client):
    response = client.get("/api/products/99999")

    assert response.status_code == 404
    assert response.get_json()["error"] == "Product not found."


def test_product_details_does_not_return_inactive_product(
    client,
    app,
    sample_product,
):
    with app.app_context():
        product = db.session.get(Product, sample_product.id)
        product.is_active = False
        db.session.commit()

    response = client.get(f"/api/products/{sample_product.id}")

    assert response.status_code == 404


def test_product_list_excludes_inactive_products(
    client,
    app,
    sample_product,
):
    with app.app_context():
        product = db.session.get(Product, sample_product.id)
        product.is_active = False
        db.session.commit()

    response = client.get("/api/products")

    assert response.status_code == 200
    assert response.get_json()["data"] == []
    assert response.get_json()["pagination"]["total"] == 0


def test_product_list_excludes_products_from_inactive_categories(
    client,
    app,
    sample_product,
):
    with app.app_context():
        category = db.session.get(Category, sample_product.category_id)
        category.is_active = False
        db.session.commit()

    response = client.get("/api/products")

    assert response.status_code == 200
    assert response.get_json()["data"] == []


def test_product_search_matches_product_name(client, sample_product):
    response = client.get("/api/products?search=Layers")

    assert response.status_code == 200
    assert len(response.get_json()["data"]) == 1
    assert response.get_json()["data"][0]["name"] == "Layers Mash"


def test_product_search_matches_brand(client, sample_product):
    response = client.get("/api/products?search=Demo")

    assert response.status_code == 200
    assert len(response.get_json()["data"]) == 1


def test_product_category_filter(client, sample_product):
    response = client.get("/api/products?category=poultry-feed")

    assert response.status_code == 200
    assert len(response.get_json()["data"]) == 1

    response = client.get("/api/products?category=seeds")

    assert response.status_code == 200
    assert response.get_json()["data"] == []


def test_product_pagination(client, app, sample_product):
    with app.app_context():
        category = db.session.get(Category, sample_product.category_id)

        second_product = Product(
            name="Broiler Starter",
            brand="Demo Brand",
            category_id=category.id,
        )
        db.session.add(second_product)
        db.session.commit()

    response = client.get("/api/products?page=1&per_page=1")

    assert response.status_code == 200

    body = response.get_json()

    assert len(body["data"]) == 1
    assert body["pagination"]["page"] == 1
    assert body["pagination"]["per_page"] == 1
    assert body["pagination"]["total"] == 2
    assert body["pagination"]["total_pages"] == 2


@pytest.mark.parametrize(
    ("query", "expected_error"),
    [
        ("?page=0", "Page must be at least 1."),
        ("?page=abc", "Page and per_page must be integers."),
        ("?per_page=101", "per_page must be between 1 and 100."),
        ("?per_page=0", "per_page must be between 1 and 100."),
    ],
)
def test_product_list_rejects_invalid_pagination(
    client,
    query,
    expected_error,
):
    response = client.get(f"/api/products{query}")

    assert response.status_code == 400
    assert response.get_json()["error"] == expected_error


def test_product_list_rejects_search_longer_than_100_characters(client):
    response = client.get(f"/api/products?search={'a' * 101}")

    assert response.status_code == 400
    assert response.get_json()["error"] == (
        "Search cannot exceed 100 characters."
    )


def test_product_list_rejects_category_longer_than_120_characters(client):
    response = client.get(f"/api/products?category={'a' * 121}")

    assert response.status_code == 400
    assert response.get_json()["error"] == (
        "Category cannot exceed 120 characters."
    )

pytestmark = pytest.mark.usefixtures("app_context")
