from datetime import UTC, datetime
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models import TrainingResource


class TrainingError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


TRAINING_CATEGORIES = {
    "Crop Production",
    "Poultry Management",
    "Livestock Management",
    "Soil Health & Crop Protection",
    "Farm Planning & Records",
    "Practical Farm Demonstrations",
}

CONTENT_TYPES = {"ARTICLE", "VIDEO", "PDF", "LINK"}
STATUSES = {"DRAFT", "PUBLISHED", "ARCHIVED"}

RESOURCE_FIELDS = {
    "title",
    "category",
    "content_type",
    "summary",
    "content",
    "resource_url",
}

ALLOWED_TRANSITIONS = {
    "DRAFT": {"PUBLISHED", "ARCHIVED"},
    "PUBLISHED": {"DRAFT", "ARCHIVED"},
    "ARCHIVED": {"DRAFT"},
}


def _require_object(payload):
    if not isinstance(payload, dict):
        raise TrainingError("Request body must be a JSON object.")
    return payload


def _reject_unknown_fields(payload, allowed):
    unknown = set(payload) - allowed
    if unknown:
        raise TrainingError(
            f"Unsupported field(s): {', '.join(sorted(unknown))}."
        )


def _required_text(value, field, max_length):
    if not isinstance(value, str):
        raise TrainingError(f"{field} must be text.")

    value = value.strip()

    if not value:
        raise TrainingError(f"{field} is required.")

    if len(value) > max_length:
        raise TrainingError(
            f"{field} must not exceed {max_length} characters."
        )

    return value


def _optional_text(value, field, max_length):
    if value is None:
        return None

    if not isinstance(value, str):
        raise TrainingError(f"{field} must be text or null.")

    value = value.strip()

    if len(value) > max_length:
        raise TrainingError(
            f"{field} must not exceed {max_length} characters."
        )

    return value or None


def _validate_url(value):
    if value is None:
        return None

    url = _required_text(value, "Resource URL", 1000)

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise TrainingError("Resource URL is invalid.") from None

    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or not hostname
        or any(character.isspace() for character in url)
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise TrainingError(
            "Resource URL must be a valid HTTP or HTTPS URL."
        )

    if port is not None and not 1 <= port <= 65535:
        raise TrainingError("Resource URL contains an invalid port.")

    return url


def _validate_resource_values(payload, existing=None):
    values = {}

    for field in RESOURCE_FIELDS:
        if field in payload:
            values[field] = payload[field]
        elif existing is not None:
            values[field] = getattr(existing, field)
        else:
            raise TrainingError(f"{field.replace('_', ' ').title()} is required.")

    values["title"] = _required_text(
        values["title"], "Title", 180
    )
    values["category"] = _required_text(
        values["category"], "Category", 100
    )
    values["summary"] = _required_text(
        values["summary"], "Summary", 500
    )

    if values["category"] not in TRAINING_CATEGORIES:
        raise TrainingError("Select a valid training category.")

    content_type = _required_text(
        values["content_type"], "Content type", 20
    ).upper()

    if content_type not in CONTENT_TYPES:
        raise TrainingError("Select a valid content type.")

    values["content_type"] = content_type

    values["content"] = _optional_text(
        values["content"], "Content", 50000
    )
    values["resource_url"] = _validate_url(values["resource_url"])

    if content_type == "ARTICLE":
        if not values["content"]:
            raise TrainingError("Article content is required.")
        values["resource_url"] = None
    elif not values["resource_url"]:
        raise TrainingError(
            "A resource URL is required for videos, PDFs and links."
        )

    return values


def _timestamp(value):
    return value.isoformat() if value else None


def _serialize_resource(
    resource,
    include_admin_fields=False,
    include_content=True,
):
    result = {
        "id": resource.id,
        "title": resource.title,
        "category": resource.category,
        "content_type": resource.content_type,
        "summary": resource.summary,
        "resource_url": resource.resource_url,
        "published_at": _timestamp(resource.published_at),
        "created_at": _timestamp(resource.created_at),
        "updated_at": _timestamp(resource.updated_at),
    }

    if include_content:
        result["content"] = resource.content

    if include_admin_fields:
        result["status"] = resource.status
        result["created_by"] = resource.created_by
        result["created_by_name"] = (
            resource.creator.full_name if resource.creator else None
        )

    return result


def _get_resource_query():
    return select(TrainingResource).options(
        joinedload(TrainingResource.creator)
    )


def _list_resources(
    *,
    public,
    search=None,
    category=None,
    content_type=None,
    status=None,
    page=1,
    per_page=12,
):
    filters = []

    if public:
        filters.append(TrainingResource.status == "PUBLISHED")
    elif status:
        filters.append(TrainingResource.status == status)

    if search:
        term = f"%{search}%"
        filters.append(
            or_(
                TrainingResource.title.ilike(term),
                TrainingResource.summary.ilike(term),
                TrainingResource.content.ilike(term),
            )
        )

    if category:
        filters.append(TrainingResource.category == category)

    if content_type:
        filters.append(TrainingResource.content_type == content_type)

    base_query = select(TrainingResource).where(*filters)

    total = db.session.scalar(
        select(func.count()).select_from(base_query.subquery())
    )

    resources = db.session.execute(
        _get_resource_query()
        .where(*filters)
        .order_by(
            TrainingResource.updated_at.desc(),
            TrainingResource.id.desc(),
        )
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).scalars().all()

    return {
        "data": [
            _serialize_resource(
                resource,
                include_admin_fields=not public,
                include_content=False,
            )
            for resource in resources
        ],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def list_public_resources(
    search=None,
    category=None,
    content_type=None,
    page=1,
    per_page=12,
):
    return _list_resources(
        public=True,
        search=search,
        category=category,
        content_type=content_type,
        page=page,
        per_page=per_page,
    )


def get_public_resource(resource_id):
    resource = db.session.execute(
        _get_resource_query().where(
            TrainingResource.id == resource_id,
            TrainingResource.status == "PUBLISHED",
        )
    ).scalar_one_or_none()

    if resource is None:
        return None

    return _serialize_resource(resource)


def list_admin_resources(
    search=None,
    category=None,
    content_type=None,
    status=None,
    page=1,
    per_page=20,
):
    return _list_resources(
        public=False,
        search=search,
        category=category,
        content_type=content_type,
        status=status,
        page=page,
        per_page=per_page,
    )


def get_admin_resource(resource_id):
    resource = db.session.execute(
        _get_resource_query().where(
            TrainingResource.id == resource_id
        )
    ).scalar_one_or_none()

    if resource is None:
        return None

    return _serialize_resource(resource, include_admin_fields=True)


def create_admin_resource(payload, actor):
    _require_object(payload)
    _reject_unknown_fields(payload, RESOURCE_FIELDS)

    values = _validate_resource_values(payload)

    resource = TrainingResource(
        **values,
        status="DRAFT",
        created_by=actor.id,
    )

    try:
        db.session.add(resource)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise TrainingError(
            "The training resource conflicts with existing data.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise

    return get_admin_resource(resource.id)


def update_admin_resource(resource_id, payload):
    _require_object(payload)
    _reject_unknown_fields(payload, RESOURCE_FIELDS)

    if not payload:
        raise TrainingError("Provide at least one field to update.")

    resource = db.session.execute(
        select(TrainingResource)
        .where(TrainingResource.id == resource_id)
        .with_for_update()
    ).scalar_one_or_none()

    if resource is None:
        return None

    values = _validate_resource_values(payload, existing=resource)

    for field, value in values.items():
        setattr(resource, field, value)

    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise TrainingError(
            "The training resource update conflicts with existing data.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise

    return get_admin_resource(resource_id)


def update_resource_status(resource_id, new_status):
    if not isinstance(new_status, str):
        raise TrainingError("Status must be text.")

    new_status = new_status.strip().upper()

    if new_status not in STATUSES:
        raise TrainingError("Select a valid publication status.")

    resource = db.session.execute(
        select(TrainingResource)
        .where(TrainingResource.id == resource_id)
        .with_for_update()
    ).scalar_one_or_none()

    if resource is None:
        return None

    if new_status == resource.status:
        raise TrainingError("The resource already has this status.")

    if new_status not in ALLOWED_TRANSITIONS[resource.status]:
        raise TrainingError(
            f"A resource cannot move from {resource.status} to {new_status}."
        )

    resource.status = new_status

    if new_status == "PUBLISHED":
        resource.published_at = datetime.now(UTC)
    elif new_status == "DRAFT":
        resource.published_at = None

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return get_admin_resource(resource_id)
