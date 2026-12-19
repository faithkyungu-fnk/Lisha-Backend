from datetime import UTC, datetime

from sqlalchemy import ForeignKeyConstraint, Index

from app.extensions import db


class Order(db.Model):
    __tablename__ = "orders"

    id = db.Column(db.Integer, primary_key=True)

    order_number = db.Column(db.String(40), nullable=False, unique=True)

    channel = db.Column(
        db.String(10),
        nullable=False,
        default="ONLINE",
        server_default="ONLINE",
    )

    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    cashier_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING_PAYMENT",
        server_default="PENDING_PAYMENT",
    )

    payment_method = db.Column(
        db.String(12),
        nullable=False,
        default="UNSELECTED",
        server_default="UNSELECTED",
    )

    collection_status = db.Column(
        db.String(24),
        nullable=False,
        default="NOT_TRACKED",
        server_default="NOT_TRACKED",
    )

    collected_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )

    collected_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    currency = db.Column(
        db.String(3),
        nullable=False,
        default="KES",
        server_default="KES",
    )

    subtotal = db.Column(db.Numeric(12, 2), nullable=False)

    delivery_phone = db.Column(db.String(20), nullable=True)
    delivery_address = db.Column(db.String(500), nullable=True)
    customer_note = db.Column(db.String(500), nullable=True)

    idempotency_key = db.Column(db.String(100), nullable=False)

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

    customer = db.relationship(
        "User",
        foreign_keys=[customer_id],
        backref="orders",
    )

    cashier = db.relationship(
        "User",
        foreign_keys=[cashier_id],
        backref="pos_orders",
    )

    collected_by = db.relationship(
        "User",
        foreign_keys=[collected_by_id],
        backref="collected_orders",
    )

    items = db.relationship(
        "OrderItem",
        back_populates="order",
        passive_deletes=True,
    )

    payments = db.relationship(
        "Payment",
        back_populates="order",
        passive_deletes=True,
    )

    stock_reservations = db.relationship(
        "StockReservation",
        back_populates="order",
        passive_deletes=True,
    )

    __table_args__ = (
        Index(
            "uq_order_online_idempotency",
            "customer_id",
            "idempotency_key",
            unique=True,
            postgresql_where=db.text("channel = 'ONLINE'"),
            sqlite_where=db.text("channel = 'ONLINE'"),
        ),
        Index(
            "uq_order_pos_idempotency",
            "cashier_id",
            "idempotency_key",
            unique=True,
            postgresql_where=db.text("channel = 'POS'"),
            sqlite_where=db.text("channel = 'POS'"),
        ),
        db.CheckConstraint(
            "channel IN ('ONLINE', 'POS')",
            name="ck_order_channel_valid",
        ),
        db.CheckConstraint(
            "status IN ('PENDING_PAYMENT', 'PAID', 'PAYMENT_FAILED', "
            "'CANCELLED', 'EXPIRED')",
            name="ck_order_status_valid",
        ),
        db.CheckConstraint(
            "payment_method IN ('UNSELECTED', 'CASH', 'MPESA')",
            name="ck_order_payment_method_valid",
        ),
        db.CheckConstraint(
            "collection_status IN ('NOT_TRACKED', 'NOT_APPLICABLE', "
            "'AWAITING_PAYMENT', 'READY_FOR_COLLECTION', 'COLLECTED', "
            "'EXPIRED', 'CANCELLED')",
            name="ck_order_collection_status_valid",
        ),
        db.CheckConstraint(
            "(channel = 'ONLINE' AND customer_id IS NOT NULL "
            "AND cashier_id IS NULL "
            "AND delivery_phone IS NOT NULL "
            "AND length(trim(delivery_phone)) > 0) "
            "OR (channel = 'POS' AND cashier_id IS NOT NULL)",
            name="ck_order_channel_parties_valid",
        ),
        db.CheckConstraint(
            "currency = 'KES'",
            name="ck_order_currency_kes",
        ),
        db.CheckConstraint(
            "subtotal >= 0",
            name="ck_order_subtotal_nonnegative",
        ),
        db.CheckConstraint(
            "length(trim(order_number)) > 0",
            name="ck_order_number_not_empty",
        ),
    )

    def __repr__(self):
        return (
            f"<Order {self.order_number} channel={self.channel} status={self.status}>"
        )


class OrderItem(db.Model):
    __tablename__ = "order_items"

    id = db.Column(db.Integer, primary_key=True)

    order_id = db.Column(
        db.Integer,
        db.ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    product_id = db.Column(db.Integer, nullable=False)
    variant_id = db.Column(db.Integer, nullable=False)

    product_name = db.Column(db.String(150), nullable=False)
    sku = db.Column(db.String(50), nullable=False)
    pack_size = db.Column(db.Numeric(10, 3), nullable=False)
    unit = db.Column(db.String(20), nullable=False)

    quantity = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Numeric(12, 2), nullable=False)
    line_total = db.Column(db.Numeric(12, 2), nullable=False)

    order = db.relationship("Order", back_populates="items")

    __table_args__ = (
        ForeignKeyConstraint(
            ["variant_id", "product_id"],
            ["product_variants.id", "product_variants.product_id"],
            name="fk_order_item_variant_product",
            ondelete="RESTRICT",
        ),
        db.CheckConstraint(
            "quantity > 0",
            name="ck_order_item_quantity_positive",
        ),
        db.CheckConstraint(
            "unit_price >= 0",
            name="ck_order_item_price_nonnegative",
        ),
        db.CheckConstraint(
            "line_total >= 0",
            name="ck_order_item_total_nonnegative",
        ),
        db.CheckConstraint(
            "line_total = unit_price * quantity",
            name="ck_order_item_line_total_matches",
        ),
        db.CheckConstraint(
            "pack_size > 0",
            name="ck_order_item_pack_size_positive",
        ),
        db.CheckConstraint(
            "length(trim(product_name)) > 0",
            name="ck_order_item_name_not_empty",
        ),
        db.CheckConstraint(
            "length(trim(sku)) > 0",
            name="ck_order_item_sku_not_empty",
        ),
        db.CheckConstraint(
            "length(trim(unit)) > 0",
            name="ck_order_item_unit_not_empty",
        ),
    )

    def __repr__(self):
        return f"<OrderItem order={self.order_id} sku={self.sku}>"


class Payment(db.Model):
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)

    order_id = db.Column(
        db.Integer,
        db.ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    idempotency_key = db.Column(
        db.String(100),
        nullable=True,
    )

    method = db.Column(
        db.String(10),
        nullable=False,
        default="MPESA",
        server_default="MPESA",
    )

    provider = db.Column(
        db.String(20),
        nullable=True,
    )

    status = db.Column(
        db.String(20),
        nullable=False,
        default="PENDING",
        server_default="PENDING",
    )

    amount = db.Column(db.Numeric(12, 2), nullable=False)

    phone_number = db.Column(db.String(20), nullable=True)

    amount_received = db.Column(db.Numeric(12, 2), nullable=True)
    change_given = db.Column(db.Numeric(12, 2), nullable=True)

    merchant_request_id = db.Column(db.String(100), nullable=True, unique=True)
    checkout_request_id = db.Column(db.String(100), nullable=True, unique=True)
    mpesa_receipt_number = db.Column(
        db.String(50),
        nullable=True,
        unique=True,
    )

    result_code = db.Column(db.String(20), nullable=True)
    result_description = db.Column(db.String(255), nullable=True)

    transaction_date = db.Column(db.DateTime(timezone=True), nullable=True)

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

    order = db.relationship("Order", back_populates="payments")

    __table_args__ = (
        db.CheckConstraint(
            "method IN ('CASH', 'MPESA')",
            name="ck_payment_method_valid",
        ),
        db.CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'SUCCESS', "
            "'FAILED', 'CANCELLED', 'EXPIRED')",
            name="ck_payment_status_valid",
        ),
        db.CheckConstraint(
            "amount > 0",
            name="ck_payment_amount_positive",
        ),
        db.CheckConstraint(
            "(method = 'MPESA' AND provider = 'MPESA' "
            "AND phone_number IS NOT NULL "
            "AND length(trim(phone_number)) > 0 "
            "AND amount_received IS NULL AND change_given IS NULL) "
            "OR (method = 'CASH' AND provider IS NULL "
            "AND phone_number IS NULL "
            "AND amount_received IS NOT NULL "
            "AND change_given IS NOT NULL "
            "AND amount_received >= amount "
            "AND change_given = amount_received - amount "
            "AND status = 'SUCCESS')",
            name="ck_payment_method_details_valid",
        ),
        Index(
            "uq_payment_idempotency_per_order",
            "order_id",
            "idempotency_key",
            unique=True,
            postgresql_where=db.text("idempotency_key IS NOT NULL"),
            sqlite_where=db.text("idempotency_key IS NOT NULL"),
        ),
        Index(
            "uq_payment_one_success_per_order",
            "order_id",
            unique=True,
            postgresql_where=db.text("status = 'SUCCESS'"),
            sqlite_where=db.text("status = 'SUCCESS'"),
        ),
        Index(
            "uq_payment_one_active_attempt_per_order",
            "order_id",
            unique=True,
            postgresql_where=db.text("status IN ('PENDING', 'PROCESSING')"),
            sqlite_where=db.text("status IN ('PENDING', 'PROCESSING')"),
        ),
    )

    def __repr__(self):
        return (
            f"<Payment order={self.order_id} method={self.method} status={self.status}>"
        )
