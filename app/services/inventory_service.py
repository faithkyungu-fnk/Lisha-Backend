from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select

from app.extensions import db
from app.models import InventoryBalance, Order, OrderItem, ProductVariant, StockMovement

VALID_MOVEMENT_TYPES = {
    "RECEIPT",
    "SALE",
    "RETURN",
    "DAMAGE",
    "EXPIRY",
    "ADJUSTMENT",
}

POSITIVE_TYPES = {"RECEIPT", "RETURN"}
NEGATIVE_TYPES = {"SALE", "DAMAGE", "EXPIRY"}

# Numeric(12, 3): 9 integer digits and 3 decimal places.
MAX_INVENTORY_VALUE = Decimal("999999999.999")


class InventoryError(Exception):
    """Base exception for inventory operations."""


def _validate_variant_id(variant_id):
    if (
        isinstance(variant_id, bool)
        or not isinstance(variant_id, int)
        or variant_id <= 0
    ):
        raise InventoryError("Variant ID must be a positive integer.")


def _to_decimal(value, field_name):
    if isinstance(value, bool):
        raise InventoryError(f"{field_name} must be a valid number.")

    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise InventoryError(f"{field_name} must be a valid number.")

    if not result.is_finite():
        raise InventoryError(f"{field_name} must be finite.")

    if abs(result) > MAX_INVENTORY_VALUE:
        raise InventoryError(f"{field_name} exceeds the maximum allowed value.")

    if result.normalize().as_tuple().exponent < -3:
        raise InventoryError(f"{field_name} cannot have more than 3 decimal places.")

    return result


def initialize_inventory_balance(variant_id, low_stock_threshold=0):
    """Create the initial balance for an active product variant.

    The caller owns the transaction and must commit or roll it back.
    """
    _validate_variant_id(variant_id)

    variant = db.session.get(ProductVariant, variant_id)

    if variant is None:
        raise InventoryError("Product variant not found.")

    if not variant.is_active:
        raise InventoryError("Cannot initialize inventory for an inactive variant.")

    threshold = _to_decimal(
        low_stock_threshold,
        "Low-stock threshold",
    )

    if threshold < 0:
        raise InventoryError("Low-stock threshold cannot be negative.")

    existing = db.session.execute(
        select(InventoryBalance).where(InventoryBalance.variant_id == variant_id)
    ).scalar_one_or_none()

    if existing is not None:
        raise InventoryError("Inventory balance already exists.")

    balance = InventoryBalance(
        variant_id=variant_id,
        quantity_on_hand=Decimal(0),
        low_stock_threshold=threshold,
    )

    db.session.add(balance)
    db.session.flush()

    return balance


def _record_stock_movement(variant_id, movement_type, quantity, reason, order_id=None):
    """Apply a stock movement and record its audit entry.

    quantity is signed:
    positive for receipts and returns;
    negative for sales, damage and expiry;
    either direction for adjustments.

    The caller owns the transaction and must commit or roll it back.
    """
    _validate_variant_id(variant_id)

    if not isinstance(movement_type, str):
        raise InventoryError("Movement type must be a string.")

    movement_type = movement_type.strip().upper()

    if movement_type not in VALID_MOVEMENT_TYPES:
        raise InventoryError("Invalid stock movement type.")

    quantity = _to_decimal(quantity, "Quantity")

    if quantity == 0:
        raise InventoryError("Quantity must not be zero.")

    if movement_type in POSITIVE_TYPES and quantity < 0:
        raise InventoryError("This movement requires a positive quantity.")

    if movement_type in NEGATIVE_TYPES and quantity > 0:
        raise InventoryError("This movement requires a negative quantity.")

    if movement_type == "SALE":
        if isinstance(order_id, bool) or not isinstance(order_id, int) or order_id <= 0:
            raise InventoryError("A sale requires a valid order ID.")

        order = db.session.execute(
            select(Order).where(Order.id == order_id).with_for_update()
        ).scalar_one_or_none()

        if order is None:
            raise InventoryError("Order not found for stock sale.")

        if order.status != "PAID":
            raise InventoryError("Order is not eligible for a stock sale.")

        if quantity != quantity.to_integral_value():
            raise InventoryError("Sale quantity must be a whole number of packages.")

        ordered_quantity = db.session.execute(
            select(func.coalesce(func.sum(OrderItem.quantity), 0)).where(
                OrderItem.order_id == order_id,
                OrderItem.variant_id == variant_id,
            )
        ).scalar_one()

        if ordered_quantity == 0:
            raise InventoryError("The order does not contain the variant being sold.")

        previous_sales = db.session.execute(
            select(func.coalesce(func.sum(StockMovement.quantity_change), 0)).where(
                StockMovement.order_id == order_id,
                StockMovement.variant_id == variant_id,
                StockMovement.movement_type == "SALE",
            )
        ).scalar_one()

        already_sold = -Decimal(str(previous_sales))
        remaining_quantity = Decimal(ordered_quantity) - already_sold
        requested_quantity = abs(quantity)

        if requested_quantity > remaining_quantity:
            raise InventoryError(
                "Sale quantity exceeds the remaining ordered quantity."
            )
    elif order_id is not None:
        raise InventoryError("Only sale movements may reference an order.")

    if not isinstance(reason, str) or not reason.strip():
        raise InventoryError("A reason is required.")

    reason = reason.strip()

    if len(reason) > 255:
        raise InventoryError("Reason cannot exceed 255 characters.")

    variant = db.session.get(ProductVariant, variant_id)

    if variant is None:
        raise InventoryError("Product variant not found.")

    if not variant.is_active:
        raise InventoryError("Cannot update stock for an inactive variant.")

    balance = db.session.execute(
        select(InventoryBalance)
        .where(InventoryBalance.variant_id == variant_id)
        .with_for_update()
    ).scalar_one_or_none()

    if balance is None:
        raise InventoryError(
            "Inventory balance has not been initialized for this variant."
        )

    new_quantity = balance.quantity_on_hand + quantity

    if new_quantity < 0:
        raise InventoryError("Insufficient stock.")

    if new_quantity > MAX_INVENTORY_VALUE:
        raise InventoryError("Resulting stock exceeds the maximum allowed value.")

    balance.quantity_on_hand = new_quantity

    movement = StockMovement(
        variant_id=variant_id,
        movement_type=movement_type,
        quantity_change=quantity,
        reason=reason,
        order_id=order_id,
    )

    db.session.add(movement)
    db.session.flush()

    return balance, movement


def record_stock_movement(variant_id, movement_type, quantity, reason, order_id=None):
    """Record a non-sale inventory movement.

    Order sales must go through the atomic fulfillment workflow.
    """
    if isinstance(movement_type, str) and movement_type.strip().upper() == "SALE":
        raise InventoryError(
            "Sale movements must be recorded through order fulfillment."
        )

    return _record_stock_movement(
        variant_id=variant_id,
        movement_type=movement_type,
        quantity=quantity,
        reason=reason,
        order_id=order_id,
    )


def _record_sale_stock_movement(variant_id, quantity, reason, order_id=None):
    """Internal entry point for atomic order fulfillment."""
    return _record_stock_movement(
        variant_id=variant_id,
        movement_type="SALE",
        quantity=quantity,
        reason=reason,
        order_id=order_id,
    )
