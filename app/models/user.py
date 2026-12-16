from datetime import UTC, datetime

from sqlalchemy.orm import validates
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.utils.phone import normalize_phone_number


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)

    full_name = db.Column(db.String(150), nullable=False)
    email = db.Column(db.String(254), nullable=True)
    phone = db.Column(db.String(20), nullable=True)

    password_hash = db.Column(db.String(255), nullable=False)

    role = db.Column(
        db.String(20),
        nullable=False,
        default="customer",
        server_default="customer",
    )

    is_active = db.Column(
        db.Boolean,
        nullable=False,
        default=True,
        server_default=db.true(),
    )

    email_verified_at = db.Column(db.DateTime(timezone=True), nullable=True)
    phone_verified_at = db.Column(db.DateTime(timezone=True), nullable=True)

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    __table_args__ = (
        db.CheckConstraint(
            "length(trim(full_name)) > 0",
            name="ck_users_full_name_not_empty",
        ),
        db.CheckConstraint(
            "(email IS NOT NULL AND length(trim(email)) > 0) "
            "OR (phone IS NOT NULL AND length(trim(phone)) > 0)",
            name="ck_users_requires_contact",
        ),
        db.CheckConstraint(
            "email IS NULL OR length(trim(email)) > 0",
            name="ck_users_email_not_empty",
        ),
        db.CheckConstraint(
            "phone IS NULL OR length(trim(phone)) > 0",
            name="ck_users_phone_not_empty",
        ),
        db.CheckConstraint(
            "role IN ('customer', 'staff', 'admin')",
            name="ck_users_role_valid",
        ),
        db.Index(
            "uq_users_email_lower",
            db.func.lower(email),
            unique=True,
        ),
        db.UniqueConstraint("phone", name="uq_users_phone"),
    )

    @validates("full_name")
    def normalize_full_name(self, key, value):
        if not isinstance(value, str):
            raise TypeError("Full name must be text.")

        return value.strip()

    @validates("email")
    def normalize_email(self, key, value):
        if value is None:
            return None

        if not isinstance(value, str):
            raise TypeError("Email must be text.")

        value = value.strip().lower()
        return value or None

    @validates("phone")
    def normalize_phone(self, key, value):
        if value is None:
            return None

        if not isinstance(value, str):
            raise TypeError("Phone must be text.")

        value = value.strip()

        if not value:
            return None

        return normalize_phone_number(value)

    def set_password(self, password):
        if not isinstance(password, str) or not password:
            raise ValueError("Password must not be empty.")

        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        if not isinstance(password, str) or not password:
            return False

        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f"<User {self.id} role={self.role}>"
