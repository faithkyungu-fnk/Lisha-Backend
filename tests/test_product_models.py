from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import Category, Product, ProductVariant


@pytest.fixture
def sample_product(app):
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


def test_create_category_and_product(app, sample_product):
    assert sample_product.name == "Layers Mash"
    assert sample_product.category.name == "Poultry Feed"


def test_create_product_variant(app, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-PF-001",
        pack_size=Decimal(10),
        unit="kg",
        selling_price=Decimal("850.00"),
    )

    db.session.add(variant)
    db.session.commit()

    saved = ProductVariant.query.filter_by(sku="LSH-PF-001").first()

    assert saved is not None
    assert saved.pack_size == Decimal("10.000")
    assert saved.selling_price == Decimal("850.00")
    assert saved.currency == "KES"


def test_sku_is_case_insensitive_unique(app, sample_product):
    first = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-PF-001",
        pack_size=10,
        unit="kg",
        selling_price=850,
    )
    db.session.add(first)
    db.session.commit()

    duplicate = ProductVariant(
        product_id=sample_product.id,
        sku="lsh-pf-001",
        pack_size=25,
        unit="kg",
        selling_price=1800,
    )
    db.session.add(duplicate)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_sku_is_normalized_on_assignment(app, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="  lsh-pf-001  ",
        pack_size=10,
        unit="kg",
        selling_price=850,
    )

    assert variant.sku == "LSH-PF-001"


def test_sku_rejects_blank_value(app, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="   ",
        pack_size=10,
        unit="kg",
        selling_price=850,
    )

    db.session.add(variant)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_product_cannot_have_duplicate_pack_variant(app, sample_product):
    first = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-PF-001",
        pack_size=10,
        unit="kg",
        selling_price=850,
    )
    db.session.add(first)
    db.session.commit()

    duplicate = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-PF-002",
        pack_size=10,
        unit="kg",
        selling_price=900,
    )
    db.session.add(duplicate)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


@pytest.mark.parametrize(
    "pack_size, selling_price",
    [
        (0, 850),
        (-10, 850),
        (10, -1),
    ],
)
def test_variant_rejects_invalid_values(
    app,
    sample_product,
    pack_size,
    selling_price,
):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-INVALID-001",
        pack_size=pack_size,
        unit="kg",
        selling_price=selling_price,
    )

    db.session.add(variant)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


pytestmark = pytest.mark.usefixtures("app_context")
