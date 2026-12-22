from flask import Blueprint, jsonify, request

from app.services.admin_catalogue_service import (
    CatalogueError,
    add_admin_variant,
    create_admin_category,
    create_admin_product,
    get_admin_product,
    get_admin_variant,
    list_admin_categories,
    list_admin_products,
    set_product_status,
    update_admin_category,
    update_admin_product,
    update_admin_variant,
)
from app.services.admin_customers_service import (
    AdminCustomerError,
    get_admin_customer,
    list_admin_customer_orders,
    list_admin_customers,
    update_admin_customer_status,
)
from app.services.admin_inventory_service import (
    create_admin_stock_movement,
    get_admin_inventory,
    get_admin_stock_movement,
    list_admin_inventory,
    list_admin_stock_movements,
    update_inventory_threshold,
)
from app.services.admin_sales_service import (
    AdminSalesError,
    get_admin_sale,
    get_admin_sales_reports,
    get_admin_sales_summary,
    list_admin_sales,
)
from app.services.admin_users_service import (
    AdminUserError,
    create_admin_staff,
    list_admin_staff,
    update_admin_staff,
)
from app.services.email_service import EmailDeliveryError
from app.services.password_reset_service import (
    PasswordResetError,
    admin_trigger_customer_password_reset,
)
from app.utils.authorization import roles_required

admin_bp = Blueprint("admin", __name__, url_prefix="/api/admin")


def _json_object():
    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        raise CatalogueError("Request body must be a JSON object.")

    return payload


def _error_response(error):
    return jsonify({"error": str(error)}), error.status_code


def _positive_query_int(name):
    value = request.args.get(name)

    if value is None:
        return None

    try:
        result = int(value)
    except ValueError:
        raise CatalogueError(f"{name} must be an integer.") from None

    if result < 1:
        raise CatalogueError(f"{name} must be positive.")

    return result


def _pagination():
    try:
        page = int(request.args.get("page", "1"))
        per_page = int(request.args.get("per_page", "20"))
    except ValueError:
        raise CatalogueError(
            "page and per_page must be integers."
        ) from None

    if page < 1:
        raise CatalogueError("page must be at least 1.")

    if not 1 <= per_page <= 100:
        raise CatalogueError("per_page must be between 1 and 100.")

    return page, per_page


@admin_bp.errorhandler(CatalogueError)
def handle_catalogue_error(error):
    return _error_response(error)


# ---------------------------------------------------------------------
# Product catalogue
# ---------------------------------------------------------------------


@admin_bp.get("/products")
@roles_required("admin")
def admin_list_products():
    search = request.args.get("search", "").strip()
    category_id = _positive_query_int("category_id")
    active_value = request.args.get("is_active")

    if len(search) > 100:
        raise CatalogueError("Search must not exceed 100 characters.")

    is_active = None

    if active_value is not None:
        if active_value not in {"true", "false"}:
            raise CatalogueError("is_active must be true or false.")

        is_active = active_value == "true"

    page, per_page = _pagination()

    return jsonify(
        list_admin_products(
            search=search or None,
            category_id=category_id,
            is_active=is_active,
            page=page,
            per_page=per_page,
        )
    ), 200


@admin_bp.post("/products")
@roles_required("admin")
def admin_create_product():
    product = create_admin_product(_json_object())
    return jsonify({"data": product}), 201


@admin_bp.get("/products/<int:product_id>")
@roles_required("admin")
def admin_get_product(product_id):
    product = get_admin_product(product_id)

    if product is None:
        return jsonify({"error": "Product not found."}), 404

    return jsonify({"data": product}), 200


@admin_bp.patch("/products/<int:product_id>")
@roles_required("admin")
def admin_update_product(product_id):
    product = update_admin_product(product_id, _json_object())

    if product is None:
        return jsonify({"error": "Product not found."}), 404

    return jsonify({"data": product}), 200


@admin_bp.patch("/products/<int:product_id>/status")
@roles_required("admin")
def admin_update_product_status(product_id):
    payload = _json_object()

    if set(payload) != {"is_active"}:
        raise CatalogueError("Provide only the is_active field.")

    is_active = payload["is_active"]

    if not isinstance(is_active, bool):
        raise CatalogueError("is_active must be true or false.")

    product = set_product_status(product_id, is_active)

    if product is None:
        return jsonify({"error": "Product not found."}), 404

    return jsonify({"data": product}), 200


@admin_bp.post("/products/<int:product_id>/variants")
@roles_required("admin")
def admin_add_variant(product_id):
    variant = add_admin_variant(product_id, _json_object())

    if variant is None:
        return jsonify({"error": "Product not found."}), 404

    return jsonify({"data": variant}), 201


@admin_bp.get("/variants/<int:variant_id>")
@roles_required("admin")
def admin_get_variant(variant_id):
    variant = get_admin_variant(variant_id)

    if variant is None:
        return jsonify({"error": "Product variant not found."}), 404

    return jsonify({"data": variant}), 200


@admin_bp.patch("/variants/<int:variant_id>")
@roles_required("admin")
def admin_update_variant(variant_id):
    variant = update_admin_variant(variant_id, _json_object())

    if variant is None:
        return jsonify({"error": "Product variant not found."}), 404

    return jsonify({"data": variant}), 200


# ---------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------


@admin_bp.get("/categories")
@roles_required("admin")
def admin_list_categories():
    return jsonify({"data": list_admin_categories()}), 200


@admin_bp.post("/categories")
@roles_required("admin")
def admin_create_category():
    category = create_admin_category(_json_object())
    return jsonify({"data": category}), 201


@admin_bp.patch("/categories/<int:category_id>")
@roles_required("admin")
def admin_update_category(category_id):
    category = update_admin_category(category_id, _json_object())

    if category is None:
        return jsonify({"error": "Category not found."}), 404

    return jsonify({"data": category}), 200


# ---------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------


@admin_bp.get("/inventory")
@roles_required("admin")
def admin_list_inventory():
    search = request.args.get("search", "").strip()

    if len(search) > 100:
        raise CatalogueError("Search must not exceed 100 characters.")

    category_id = _positive_query_int("category_id")
    active_value = request.args.get("variant_is_active")

    variant_is_active = None

    if active_value is not None:
        if active_value not in {"true", "false"}:
            raise CatalogueError(
                "variant_is_active must be true or false."
            )

        variant_is_active = active_value == "true"

    stock_status = request.args.get("stock_status")

    if stock_status is not None:
        stock_status = stock_status.strip().lower()

    page, per_page = _pagination()

    result = list_admin_inventory(
        search=search or None,
        category_id=category_id,
        stock_status=stock_status,
        is_active=variant_is_active,
        page=page,
        per_page=per_page,
    )

    return jsonify(result), 200


@admin_bp.get("/inventory/movements")
@roles_required("admin")
def admin_list_stock_movements():
    variant_id = _positive_query_int("variant_id")
    movement_type = request.args.get("movement_type")

    if movement_type is not None:
        movement_type = movement_type.strip().upper()

        if not movement_type:
            raise CatalogueError("movement_type cannot be empty.")

    page, per_page = _pagination()

    result = list_admin_stock_movements(
        variant_id=variant_id,
        movement_type=movement_type,
        page=page,
        per_page=per_page,
    )

    return jsonify(result), 200


@admin_bp.get("/inventory/movements/<int:movement_id>")
@roles_required("admin")
def admin_get_stock_movement(movement_id):
    movement = get_admin_stock_movement(movement_id)

    if movement is None:
        return jsonify({"error": "Stock movement not found."}), 404

    return jsonify({"data": movement}), 200


@admin_bp.get("/inventory/<int:variant_id>")
@roles_required("admin")
def admin_get_inventory(variant_id):
    inventory = get_admin_inventory(variant_id)

    if inventory is None:
        return jsonify({"error": "Inventory record not found."}), 404

    return jsonify({"data": inventory}), 200


@admin_bp.patch("/inventory/<int:variant_id>/threshold")
@roles_required("admin")
def admin_update_inventory_threshold(variant_id):
    payload = _json_object()

    if set(payload) != {"low_stock_threshold"}:
        raise CatalogueError(
            "Provide only the low_stock_threshold field."
        )

    inventory = update_inventory_threshold(
        variant_id,
        payload["low_stock_threshold"],
    )

    if inventory is None:
        return jsonify({"error": "Inventory record not found."}), 404

    return jsonify({"data": inventory}), 200


@admin_bp.post("/inventory/<int:variant_id>/movements")
@roles_required("admin")
def admin_create_stock_movement(variant_id):
    result = create_admin_stock_movement(
        variant_id,
        _json_object(),
    )

    return jsonify({"data": result}), 201


# ---------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------


from app.services.admin_orders_service import (
    AdminOrderError,
    collect_admin_order,
    get_admin_order,
    list_admin_orders,
)
from app.utils.authorization import get_current_user


@admin_bp.errorhandler(AdminOrderError)
def handle_admin_order_error(error):
    return jsonify({"error": str(error)}), error.status_code


@admin_bp.get("/orders")
@roles_required("admin")
def admin_list_orders():
    search = request.args.get("search", "").strip()

    if len(search) > 100:
        raise AdminOrderError(
            "Search must not exceed 100 characters."
        )

    status = request.args.get("status")
    channel = request.args.get("channel")
    payment_method = request.args.get("payment_method")
    collection_status = request.args.get("collection_status")

    allowed_statuses = {
        "PENDING_PAYMENT",
        "PAID",
        "PAYMENT_FAILED",
        "CANCELLED",
        "EXPIRED",
    }
    allowed_channels = {"ONLINE", "POS"}
    allowed_payment_methods = {"UNSELECTED", "CASH", "MPESA"}
    allowed_collection_statuses = {
        "NOT_TRACKED",
        "NOT_APPLICABLE",
        "AWAITING_PAYMENT",
        "READY_FOR_COLLECTION",
        "COLLECTED",
        "EXPIRED",
        "CANCELLED",
    }

    filters = (
        ("status", status, allowed_statuses),
        ("channel", channel, allowed_channels),
        ("payment_method", payment_method, allowed_payment_methods),
        (
            "collection_status",
            collection_status,
            allowed_collection_statuses,
        ),
    )

    for field, value, allowed in filters:
        if value is not None:
            value = value.strip().upper()

            if value not in allowed:
                raise AdminOrderError(
                    f"Invalid {field} filter."
                )

            if field == "status":
                status = value
            elif field == "channel":
                channel = value
            elif field == "payment_method":
                payment_method = value
            else:
                collection_status = value

    page, per_page = _pagination()

    result = list_admin_orders(
        search=search or None,
        status=status,
        channel=channel,
        payment_method=payment_method,
        collection_status=collection_status,
        from_date=request.args.get("from_date"),
        to_date=request.args.get("to_date"),
        page=page,
        per_page=per_page,
    )

    return jsonify(result), 200


@admin_bp.get("/orders/<int:order_id>")
@roles_required("admin")
def admin_get_order(order_id):
    order = get_admin_order(order_id)

    if order is None:
        return jsonify({"error": "Order not found."}), 404

    return jsonify({"data": order}), 200


@admin_bp.patch("/orders/<int:order_id>/collection")
@roles_required("admin")
def admin_collect_order(order_id):
    actor = get_current_user()

    result = collect_admin_order(order_id, actor)

    return jsonify(result), 200


# ---------------------------------------------------------------------
# Sales reporting
# ---------------------------------------------------------------------


@admin_bp.errorhandler(AdminSalesError)
def handle_admin_sales_error(error):
    return jsonify({"error": str(error)}), error.status_code


@admin_bp.get("/sales/summary")
@roles_required("admin")
def admin_sales_summary():
    result = get_admin_sales_summary(
        from_date=request.args.get("from_date"),
        to_date=request.args.get("to_date"),
    )
    return jsonify({"data": result}), 200


@admin_bp.get("/sales")
@roles_required("admin")
def admin_list_sales():
    search = request.args.get("search", "").strip()

    if len(search) > 100:
        raise AdminSalesError(
            "Search must not exceed 100 characters."
        )

    try:
        page = int(request.args.get("page", "1"))
        per_page = int(request.args.get("per_page", "20"))
    except ValueError:
        raise AdminSalesError(
            "page and per_page must be integers."
        ) from None

    result = list_admin_sales(
        search=search or None,
        channel=request.args.get("channel"),
        payment_method=request.args.get("payment_method"),
        from_date=request.args.get("from_date"),
        to_date=request.args.get("to_date"),
        page=page,
        per_page=per_page,
    )

    return jsonify(result), 200


@admin_bp.get("/sales/reports")
@roles_required("admin")
def admin_sales_reports():
    result = get_admin_sales_reports(
        from_date=request.args.get("from_date"),
        to_date=request.args.get("to_date"),
    )
    return jsonify({"data": result}), 200


@admin_bp.get("/sales/<int:order_id>")
@roles_required("admin")
def admin_get_sale(order_id):
    sale = get_admin_sale(order_id)

    if sale is None:
        return jsonify({"error": "Sale not found."}), 404

    return jsonify({"data": sale}), 200


# ---------------------------------------------------------------------
# Staff management
# ---------------------------------------------------------------------


@admin_bp.errorhandler(AdminUserError)
def handle_admin_user_error(error):
    return jsonify({"error": str(error)}), error.status_code


@admin_bp.get("/staff")
@roles_required("admin")
def admin_list_staff():
    search = request.args.get("search", "").strip()

    if len(search) > 100:
        raise AdminUserError("Search must not exceed 100 characters.")

    try:
        page = int(request.args.get("page", "1"))
        per_page = int(request.args.get("per_page", "20"))
    except ValueError:
        raise AdminUserError("page and per_page must be integers.") from None

    result = list_admin_staff(
        search=search or None,
        page=page,
        per_page=per_page,
    )
    return jsonify(result), 200


@admin_bp.post("/staff")
@roles_required("admin")
def admin_create_staff():
    if not request.is_json:
        raise AdminUserError("A valid JSON object is required.")

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise AdminUserError("A valid JSON object is required.")

    result = create_admin_staff(payload)
    return jsonify({"message": "Staff account created.", "data": result}), 201


@admin_bp.patch("/staff/<int:staff_id>")
@roles_required("admin")
def admin_update_staff(staff_id):
    if not request.is_json:
        raise AdminUserError("A valid JSON object is required.")

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise AdminUserError("A valid JSON object is required.")

    from app.utils.authorization import get_current_user

    result = update_admin_staff(
        staff_id,
        payload,
        actor=get_current_user(),
    )
    return jsonify({"message": "Staff account updated.", "data": result}), 200

# ---------------------------------------------------------------------
# Customer management
# ---------------------------------------------------------------------


@admin_bp.errorhandler(AdminCustomerError)
def handle_admin_customer_error(error):
    return jsonify({"error": str(error)}), error.status_code


@admin_bp.get("/customers")
@roles_required("admin")
def admin_list_customers():
    search = request.args.get("search", "").strip()

    if len(search) > 100:
        raise AdminCustomerError("Search must not exceed 100 characters.")

    active_value = request.args.get("is_active")
    is_active = None

    if active_value is not None:
        normalized = active_value.strip().lower()

        if normalized not in {"true", "false"}:
            raise AdminCustomerError(
                "is_active must be either true or false."
            )

        is_active = normalized == "true"

    page, per_page = _pagination()

    result = list_admin_customers(
        search=search or None,
        is_active=is_active,
        page=page,
        per_page=per_page,
    )
    return jsonify(result), 200


@admin_bp.get("/customers/<int:customer_id>")
@roles_required("admin")
def admin_get_customer(customer_id):
    customer = get_admin_customer(customer_id)

    if customer is None:
        return jsonify({"error": "Customer not found."}), 404

    return jsonify({"data": customer}), 200


@admin_bp.get("/customers/<int:customer_id>/orders")
@roles_required("admin")
def admin_list_customer_orders(customer_id):
    page, per_page = _pagination()

    result = list_admin_customer_orders(
        customer_id,
        page=page,
        per_page=per_page,
    )
    return jsonify(result), 200


@admin_bp.patch("/customers/<int:customer_id>/status")
@roles_required("admin")
def admin_update_customer_status(customer_id):
    if not request.is_json:
        raise AdminCustomerError("A valid JSON object is required.")

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        raise AdminCustomerError("A valid JSON object is required.")

    customer = update_admin_customer_status(customer_id, payload)

    return jsonify({
        "message": "Customer status updated.",
        "data": customer,
    }), 200


@admin_bp.post("/customers/<int:customer_id>/reset-password")
@roles_required("admin")
def admin_reset_customer_password(customer_id):
    try:
        customer = admin_trigger_customer_password_reset(customer_id)
    except PasswordResetError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    except EmailDeliveryError as exc:
        return jsonify({"error": str(exc)}), 502

    return jsonify({
        "message": f"Password reset link sent to {customer.email}.",
    }), 200
