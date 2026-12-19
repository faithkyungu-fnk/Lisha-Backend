from decimal import Decimal, InvalidOperation

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models import (
    InventoryBalance,
    InventoryCostAllocation,
    InventoryCostLayer,
    Product,
    ProductVariant,
    StockMovement,
)
from app.services.admin_catalogue_service import CatalogueError
from app.services.inventory_service import (
    InventoryError,
    record_stock_movement,
)

MAX_QUANTITY = Decimal("999999999.999")
MAX_UNIT_COST = Decimal("9999999999.99")

MOVEMENT_TYPES = {
    "RECEIPT",
    "RETURN",
    "DAMAGE",
    "EXPIRY",
    "ADJUSTMENT",
}


def _quantity(value, field="Quantity", allow_zero=False):
    if isinstance(value, bool) or value is None:
        raise CatalogueError(f"{field} must be a valid number.")

    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise CatalogueError(f"{field} must be a valid number.") from None

    if not result.is_finite():
        raise CatalogueError(f"{field} must be finite.")

    if abs(result) > MAX_QUANTITY:
        raise CatalogueError(f"{field} exceeds the supported maximum.")

    if result.normalize().as_tuple().exponent < -3:
        raise CatalogueError(
            f"{field} cannot have more than 3 decimal places."
        )

    if result == 0 and not allow_zero:
        raise CatalogueError(f"{field} must not be zero.")

    return result


def _positive_id(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CatalogueError(f"{field} must be a positive integer.")

    return value


def _balance_data(balance):
    variant = balance.variant
    product = variant.product

    return {
        "variant_id": variant.id,
        "sku": variant.sku,
        "pack_size": str(variant.pack_size),
        "unit": variant.unit,
        "selling_price": str(variant.selling_price),
        "currency": variant.currency,
        "variant_is_active": variant.is_active,
        "product": {
            "id": product.id,
            "name": product.name,
            "brand": product.brand,
            "is_active": product.is_active,
        },
        "category": {
            "id": product.category.id,
            "name": product.category.name,
        },
        "quantity_on_hand": str(balance.quantity_on_hand),
        "low_stock_threshold": str(balance.low_stock_threshold),
        "stock_status": _stock_status(balance),
        "updated_at": balance.updated_at.isoformat(),
    }


def _stock_status(balance):
    quantity = balance.quantity_on_hand
    threshold = balance.low_stock_threshold

    if quantity == 0:
        return "out_of_stock"

    if threshold > 0 and quantity <= threshold:
        return "low_stock"

    return "in_stock"


def _movement_data(movement, source_layer=None, allocations=None):
    variant = movement.variant
    product = variant.product
    allocations = allocations or []

    allocated_quantity = sum(
        (item.quantity for item in allocations), Decimal("0")
    )
    valued_quantity = sum(
        (
            item.quantity
            for item in allocations
            if item.unit_cost is not None and item.total_cost is not None
        ),
        Decimal("0"),
    )
    known_total_cost = sum(
        (
            item.total_cost
            for item in allocations
            if item.total_cost is not None
        ),
        Decimal("0"),
    )

    expected_quantity = abs(movement.quantity_change)
    is_consumption = (
        movement.movement_type in {"SALE", "DAMAGE", "EXPIRY"}
        or (
            movement.movement_type == "ADJUSTMENT"
            and movement.quantity_change < 0
        )
    )

    allocation_complete = (
        allocated_quantity == expected_quantity
        if is_consumption
        else None
    )

    if not is_consumption:
        allocation_status = "not_applicable"
    elif allocated_quantity == 0:
        allocation_status = "missing"
    elif not allocation_complete:
        allocation_status = "incomplete"
    elif valued_quantity == expected_quantity:
        allocation_status = "fully_costed"
    elif valued_quantity > 0:
        allocation_status = "partially_costed"
    else:
        allocation_status = "uncosted"

    costing = {
        "expected_quantity": str(expected_quantity),
        "allocation_complete": allocation_complete,
        "allocation_status": allocation_status,
        "source_layer_unit_cost": (
            str(source_layer.unit_cost)
            if source_layer is not None
            and source_layer.unit_cost is not None
            else None
        ),
        "source_layer_original_quantity": (
            str(source_layer.original_quantity)
            if source_layer is not None
            else None
        ),
        "source_layer_remaining_quantity": (
            str(source_layer.remaining_quantity)
            if source_layer is not None
            else None
        ),
        "allocations": [
            {
                "cost_layer_id": item.cost_layer_id,
                "quantity": str(item.quantity),
                "unit_cost": (
                    str(item.unit_cost)
                    if item.unit_cost is not None
                    else None
                ),
                "total_cost": (
                    str(item.total_cost)
                    if item.total_cost is not None
                    else None
                ),
            }
            for item in allocations
        ],
        "allocated_quantity": str(allocated_quantity),
        "valued_quantity": str(valued_quantity),
        "uncosted_quantity": str(allocated_quantity - valued_quantity),
        "known_total_cost": str(known_total_cost),
    }

    return {
        "id": movement.id,
        "variant_id": variant.id,
        "sku": variant.sku,
        "product_id": product.id,
        "product_name": product.name,
        "movement_type": movement.movement_type,
        "quantity_change": str(movement.quantity_change),
        "reason": movement.reason,
        "order_id": movement.order_id,
        "created_at": movement.created_at.isoformat(),
        "costing": costing,
    }


def _movement_costing_data(movements):
    """Load receipt layers and allocations for a movement page in batches."""
    movement_ids = [movement.id for movement in movements]

    if not movement_ids:
        return {}, {}

    source_layers = db.session.execute(
        select(InventoryCostLayer).where(
            InventoryCostLayer.source_movement_id.in_(movement_ids)
        )
    ).scalars().all()

    allocations = db.session.execute(
        select(InventoryCostAllocation)
        .where(InventoryCostAllocation.stock_movement_id.in_(movement_ids))
        .order_by(
            InventoryCostAllocation.stock_movement_id.asc(),
            InventoryCostAllocation.id.asc(),
        )
    ).scalars().all()

    layers_by_movement = {
        layer.source_movement_id: layer
        for layer in source_layers
    }

    allocations_by_movement = {}
    for allocation in allocations:
        allocations_by_movement.setdefault(
            allocation.stock_movement_id, []
        ).append(allocation)

    return layers_by_movement, allocations_by_movement


def _balance_query():
    return (
        select(InventoryBalance)
        .join(InventoryBalance.variant)
        .join(ProductVariant.product)
        .options(
            joinedload(InventoryBalance.variant)
            .joinedload(ProductVariant.product)
            .joinedload(Product.category)
        )
    )


def list_admin_inventory(
    search=None,
    category_id=None,
    stock_status=None,
    is_active=None,
    page=1,
    per_page=20,
):
    query = _balance_query()

    if search:
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                Product.name.ilike(term),
                Product.brand.ilike(term),
                ProductVariant.sku.ilike(term),
            )
        )

    if category_id is not None:
        query = query.where(Product.category_id == category_id)

    if is_active is not None:
        query = query.where(ProductVariant.is_active.is_(is_active))

    if stock_status == "out_of_stock":
        query = query.where(InventoryBalance.quantity_on_hand == 0)

    elif stock_status == "low_stock":
        query = query.where(
            InventoryBalance.quantity_on_hand > 0,
            InventoryBalance.low_stock_threshold > 0,
            InventoryBalance.quantity_on_hand
            <= InventoryBalance.low_stock_threshold,
        )

    elif stock_status == "in_stock":
        query = query.where(
            InventoryBalance.quantity_on_hand > 0,
            or_(
                InventoryBalance.low_stock_threshold == 0,
                InventoryBalance.quantity_on_hand
                > InventoryBalance.low_stock_threshold,
            ),
        )

    elif stock_status is not None:
        raise CatalogueError(
            "stock_status must be in_stock, low_stock or out_of_stock."
        )

    total = db.session.scalar(
        select(func.count()).select_from(
            query.with_only_columns(InventoryBalance.id)
            .order_by(None)
            .subquery()
        )
    )

    balances = db.session.execute(
        query
        .order_by(Product.name.asc(), ProductVariant.sku.asc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).unique().scalars().all()

    return {
        "data": [_balance_data(balance) for balance in balances],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def get_admin_inventory(variant_id):
    balance = db.session.execute(
        _balance_query().where(
            InventoryBalance.variant_id == variant_id
        )
    ).unique().scalar_one_or_none()

    if balance is None:
        return None

    return _balance_data(balance)


def update_inventory_threshold(variant_id, threshold):
    threshold = _quantity(
        threshold, "Low-stock threshold", allow_zero=True
    )

    if threshold < 0:
        raise CatalogueError("Low-stock threshold cannot be negative.")

    if threshold > MAX_QUANTITY:
        raise CatalogueError("Low-stock threshold exceeds the supported maximum.")

    balance = db.session.execute(
        select(InventoryBalance)
        .where(InventoryBalance.variant_id == variant_id)
        .with_for_update()
    ).scalar_one_or_none()

    if balance is None:
        return None

    balance.low_stock_threshold = threshold

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return get_admin_inventory(variant_id)


def create_admin_stock_movement(variant_id, payload):
    if not isinstance(payload, dict):
        raise CatalogueError("Request body must be a JSON object.")

    allowed = {"movement_type", "quantity", "reason", "unit_cost"}
    required = {"movement_type", "quantity", "reason"}
    unknown = set(payload) - allowed

    if unknown:
        raise CatalogueError(
            f"Unsupported field(s): {', '.join(sorted(unknown))}."
        )

    missing = required - set(payload)

    if missing:
        raise CatalogueError(
            f"Missing field(s): {', '.join(sorted(missing))}."
        )

    movement_type = payload["movement_type"]

    if not isinstance(movement_type, str):
        raise CatalogueError("Movement type must be text.")

    movement_type = movement_type.strip().upper()

    if movement_type == "SALE":
        raise CatalogueError(
            "Sales must be recorded through order fulfillment."
        )

    if movement_type not in MOVEMENT_TYPES:
        raise CatalogueError("Unsupported inventory movement type.")

    unit_cost = None

    if movement_type == "RECEIPT":
        if "unit_cost" not in payload or payload["unit_cost"] is None:
            raise CatalogueError(
                "Unit cost is required for stock layers."
            )

        raw_unit_cost = payload["unit_cost"]

        if isinstance(raw_unit_cost, bool):
            raise CatalogueError("Unit cost must be a valid amount.")

        try:
            unit_cost = Decimal(str(raw_unit_cost))
        except (InvalidOperation, ValueError, TypeError):
            raise CatalogueError("Unit cost must be a valid amount.") from None

        if not unit_cost.is_finite() or unit_cost < 0:
            raise CatalogueError(
                "Unit cost must be finite and non-negative."
            )

        if unit_cost > MAX_UNIT_COST:
            raise CatalogueError("Unit cost exceeds the supported maximum.")

        if unit_cost.normalize().as_tuple().exponent < -2:
            raise CatalogueError(
                "Unit cost cannot have more than 2 decimal places."
            )

    elif "unit_cost" in payload:
        raise CatalogueError(
            "Unit cost can only be supplied for stock layers."
        )

    quantity = _quantity(payload["quantity"])

    # The API accepts positive quantities for layers, returns,
    # damage and expiry. The inventory service requires signed values.
    if movement_type in {"RECEIPT", "RETURN"} and quantity < 0:
        raise CatalogueError(
            f"{movement_type} quantity must be positive."
        )

    if movement_type in {"DAMAGE", "EXPIRY"}:
        if quantity < 0:
            raise CatalogueError(
                f"{movement_type} quantity must be positive."
            )
        quantity = -quantity

    reason = payload["reason"]

    if not isinstance(reason, str) or not reason.strip():
        raise CatalogueError("A reason is required.")

    reason = reason.strip()

    if len(reason) > 255:
        raise CatalogueError("Reason cannot exceed 255 characters.")

    try:
        _balance, movement = record_stock_movement(
            variant_id=variant_id,
            movement_type=movement_type,
            quantity=quantity,
            reason=reason,
            unit_cost=unit_cost,
        )
        movement_id = movement.id
        db.session.commit()

    except InventoryError as error:
        db.session.rollback()
        raise CatalogueError(str(error)) from None

    except IntegrityError:
        db.session.rollback()
        raise CatalogueError(
            "The stock movement conflicts with existing inventory data.",
            409,
        ) from None

    except Exception:
        db.session.rollback()
        raise

    return {
        "inventory": get_admin_inventory(variant_id),
        "movement": get_admin_stock_movement(movement_id),
    }


def get_admin_stock_movement(movement_id):
    movement = db.session.execute(
        select(StockMovement)
        .where(StockMovement.id == movement_id)
        .options(
            joinedload(StockMovement.variant)
            .joinedload(ProductVariant.product)
        )
    ).unique().scalar_one_or_none()

    if movement is None:
        return None

    layers, allocations = _movement_costing_data([movement])

    return _movement_data(
        movement,
        source_layer=layers.get(movement.id),
        allocations=allocations.get(movement.id),
    )


def list_admin_stock_movements(
    variant_id=None,
    movement_type=None,
    page=1,
    per_page=20,
):
    query = (
        select(StockMovement)
        .join(StockMovement.variant)
        .join(ProductVariant.product)
        .options(
            joinedload(StockMovement.variant)
            .joinedload(ProductVariant.product)
        )
    )

    if variant_id is not None:
        query = query.where(StockMovement.variant_id == variant_id)

    if movement_type is not None:
        movement_type = movement_type.strip().upper()

        if movement_type not in MOVEMENT_TYPES | {"SALE"}:
            raise CatalogueError("Invalid movement type.")

        query = query.where(
            StockMovement.movement_type == movement_type
        )

    total = db.session.scalar(
        select(func.count()).select_from(
            query.with_only_columns(StockMovement.id)
            .order_by(None)
            .subquery()
        )
    )

    movements = db.session.execute(
        query
        .order_by(
            StockMovement.created_at.desc(),
            StockMovement.id.desc(),
        )
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).unique().scalars().all()

    layers, allocations = _movement_costing_data(movements)

    return {
        "data": [
            _movement_data(
                movement,
                source_layer=layers.get(movement.id),
                allocations=allocations.get(movement.id),
            )
            for movement in movements
        ],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }
