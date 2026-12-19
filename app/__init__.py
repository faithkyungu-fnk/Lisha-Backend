from dotenv import load_dotenv

load_dotenv()

from flask import Flask, current_app, jsonify
from flask_cors import CORS
from flask_wtf.csrf import CSRFError

from app.config import Config
from app.extensions import csrf, db, migrate
from app.models import Category as Category
from app.models import Product as Product
from app.models import ProductVariant as ProductVariant
from app.services.rate_limiter import create_rate_limiter
from app.session_interface import ReusableSqlAlchemySessionInterface


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object(Config)

    if test_config:
        app.config.update(test_config)

    if not app.config.get("SQLALCHEMY_DATABASE_URI"):
        raise RuntimeError("DATABASE_URL is missing. Check your .env file.")

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY is missing. Check your .env file.")

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        current_app.logger.warning(
            "CSRF validation failed: %s",
            error.description,
        )
        return jsonify({"error": "CSRF token validation failed."}), 400

    app.extensions["rate_limiter"] = app.config.get(
        "RATE_LIMITER"
    ) or create_rate_limiter(app)

    app.session_interface = ReusableSqlAlchemySessionInterface(
        app=app,
        client=db,
        key_prefix=app.config.get("SESSION_KEY_PREFIX", "session:"),
        use_signer=False,
        permanent=app.config["SESSION_PERMANENT"],
        sid_length=app.config.get("SESSION_ID_LENGTH", 32),
        serialization_format=app.config.get(
            "SESSION_SERIALIZATION_FORMAT",
            "msgpack",
        ),
        cleanup_n_requests=app.config.get(
            "SESSION_CLEANUP_N_REQUESTS",
        ),
    )

    CORS(
        app,
        resources={
            r"/api/.*": {
                "origins": app.config["CORS_ORIGINS"],
                "allow_headers": [
                    "Content-Type",
                    "X-CSRFToken",
                    "X-CSRF-Token",
                    "Idempotency-Key",
                ],
                "methods": [
                    "GET",
                    "POST",
                    "PUT",
                    "PATCH",
                    "DELETE",
                    "OPTIONS",
                ],
            }
        },
        supports_credentials=True,
    )

    from app.routes.admin import admin_bp
    from app.routes.auth import auth_bp
    from app.routes.checkout import checkout_bp
    from app.routes.customer import customer_bp
    from app.routes.health import health_bp
    from app.routes.payments import payments_bp
    from app.routes.pos import pos_bp
    from app.routes.products import products_bp
    from app.routes.staff import staff_bp
    from app.routes.training import training_bp
    from app.routes.veterinary import veterinary_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(health_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(checkout_bp)
    app.register_blueprint(customer_bp)
    app.register_blueprint(pos_bp)
    app.register_blueprint(staff_bp)
    app.register_blueprint(veterinary_bp)
    app.register_blueprint(training_bp)
    app.register_blueprint(payments_bp)

    from app.cli import register_cli

    register_cli(app)

    return app
