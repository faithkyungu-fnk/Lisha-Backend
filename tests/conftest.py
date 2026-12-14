import pytest

from app import create_app
from app.extensions import db
from app.models import Category, Product


@pytest.fixture
def app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret-key",
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "CORS_ORIGINS": ["http://localhost:5173"],
    })

    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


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
