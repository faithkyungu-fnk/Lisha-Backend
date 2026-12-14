from dotenv import load_dotenv

load_dotenv()

from flask import Flask
from flask_cors import CORS

from app.config import Config
from app.extensions import db, migrate
from app.models import Category as Category
from app.models import Product as Product
from app.models import ProductVariant as ProductVariant


def create_app(test_config=None):
    app = Flask(__name__)

    app.config.from_object(Config)

    if test_config:
        app.config.update(test_config)

    if not app.config.get("SQLALCHEMY_DATABASE_URI"):
        raise RuntimeError(
            "DATABASE_URL is missing. Check your .env file."
        )

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError(
            "SECRET_KEY is missing. Check your .env file."
        )

    db.init_app(app)
    migrate.init_app(app, db)

    CORS(
        app,
        resources={
            r"/api/*": {
                "origins": app.config["CORS_ORIGINS"]
            }
        },
    )

    from app.routes.health import health_bp
    from app.routes.products import products_bp

    app.register_blueprint(health_bp)
    app.register_blueprint(products_bp)

    return app
