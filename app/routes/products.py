from flask import Blueprint, jsonify, request

from app.services.product_service import (
    get_categories,
    get_product_by_id,
    get_products,
)

products_bp = Blueprint("products", __name__)


@products_bp.get("/api/products")
def list_products():
    search = request.args.get("search", "").strip()
    category = request.args.get("category", "").strip()

    if len(search) > 100:
        return jsonify({"error": "Search cannot exceed 100 characters."}), 400

    if len(category) > 120:
        return jsonify({"error": "Category cannot exceed 120 characters."}), 400

    try:
        page = int(request.args.get("page", 1))
        per_page = int(request.args.get("per_page", 12))
    except ValueError:
        return jsonify({"error": "Page and per_page must be integers."}), 400

    if page < 1:
        return jsonify({"error": "Page must be at least 1."}), 400

    if not 1 <= per_page <= 100:
        return jsonify({"error": "per_page must be between 1 and 100."}), 400

    result = get_products(
        search=search or None,
        category_slug=category or None,
        page=page,
        per_page=per_page,
    )

    return jsonify(result), 200


@products_bp.get("/api/products/<int:product_id>")
def product_details(product_id):
    product = get_product_by_id(product_id)

    if product is None:
        return jsonify({"error": "Product not found."}), 404

    return jsonify({"data": product}), 200


@products_bp.get("/api/categories")
def list_categories():
    return jsonify({"data": get_categories()}), 200
