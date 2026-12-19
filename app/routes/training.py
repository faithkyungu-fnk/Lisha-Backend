from flask import Blueprint, jsonify, request

from app.services.training_service import (
    CONTENT_TYPES,
    STATUSES,
    TRAINING_CATEGORIES,
    TrainingError,
    create_admin_resource,
    get_admin_resource,
    get_public_resource,
    list_admin_resources,
    list_public_resources,
    update_admin_resource,
    update_resource_status,
)
from app.utils.authorization import get_current_user, roles_required

training_bp = Blueprint("training", __name__, url_prefix="/api/training")


@training_bp.errorhandler(TrainingError)
def handle_training_error(error):
    return jsonify({"error": str(error)}), error.status_code


def _pagination(default_per_page):
    try:
        page = int(request.args.get("page", "1"))
        per_page = int(
            request.args.get("per_page", str(default_per_page))
        )
    except ValueError:
        raise TrainingError(
            "page and per_page must be integers."
        ) from None

    if page < 1:
        raise TrainingError("page must be at least 1.")

    if not 1 <= per_page <= 100:
        raise TrainingError(
            "per_page must be between 1 and 100."
        )

    return page, per_page


def _filters():
    search = request.args.get("search", "").strip()
    category = request.args.get("category", "").strip()
    content_type = request.args.get("content_type", "").strip().upper()

    if len(search) > 100:
        raise TrainingError("Search must not exceed 100 characters.")

    if category and category not in TRAINING_CATEGORIES:
        raise TrainingError("Select a valid training category.")

    if content_type and content_type not in CONTENT_TYPES:
        raise TrainingError("Select a valid content type.")

    return search or None, category or None, content_type or None


def _json_object():
    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        raise TrainingError("Request body must be a JSON object.")

    return payload


# ---------------------------------------------------------------------
# Public learning resource catalogue
# ---------------------------------------------------------------------


@training_bp.get("/resources")
def public_list_resources():
    search, category, content_type = _filters()
    page, per_page = _pagination(12)

    return jsonify(
        list_public_resources(
            search=search,
            category=category,
            content_type=content_type,
            page=page,
            per_page=per_page,
        )
    ), 200


@training_bp.get("/resources/<int:resource_id>")
def public_get_resource(resource_id):
    resource = get_public_resource(resource_id)

    if resource is None:
        return jsonify({"error": "Training resource not found."}), 404

    return jsonify({"data": resource}), 200


# ---------------------------------------------------------------------
# Admin resource management
# ---------------------------------------------------------------------


@training_bp.get("/admin/resources")
@roles_required("admin")
def admin_list_resources():
    search, category, content_type = _filters()
    status = request.args.get("status", "").strip().upper()

    if status and status not in STATUSES:
        raise TrainingError("Select a valid publication status.")

    page, per_page = _pagination(20)

    return jsonify(
        list_admin_resources(
            search=search,
            category=category,
            content_type=content_type,
            status=status or None,
            page=page,
            per_page=per_page,
        )
    ), 200


@training_bp.post("/admin/resources")
@roles_required("admin")
def admin_create_resource():
    resource = create_admin_resource(
        _json_object(),
        actor=get_current_user(),
    )

    return jsonify({"data": resource}), 201


@training_bp.get("/admin/resources/<int:resource_id>")
@roles_required("admin")
def admin_get_resource(resource_id):
    resource = get_admin_resource(resource_id)

    if resource is None:
        return jsonify({"error": "Training resource not found."}), 404

    return jsonify({"data": resource}), 200


@training_bp.patch("/admin/resources/<int:resource_id>")
@roles_required("admin")
def admin_update_resource(resource_id):
    resource = update_admin_resource(
        resource_id,
        _json_object(),
    )

    if resource is None:
        return jsonify({"error": "Training resource not found."}), 404

    return jsonify({"data": resource}), 200


@training_bp.patch("/admin/resources/<int:resource_id>/status")
@roles_required("admin")
def admin_update_resource_status(resource_id):
    payload = _json_object()

    if set(payload) != {"status"}:
        raise TrainingError(
            "Provide only the status field."
        )

    resource = update_resource_status(
        resource_id,
        payload["status"],
    )

    if resource is None:
        return jsonify({"error": "Training resource not found."}), 404

    return jsonify({"data": resource}), 200
