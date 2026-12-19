from app.extensions import db
from app.models import TrainingResource, User

PASSWORD = "SecureTestPassword123!"

ARTICLE_PAYLOAD = {
    "title": "Improving maize yields",
    "category": "Crop Production",
    "content_type": "ARTICLE",
    "summary": "Practical steps for improving maize production.",
    "content": "Prepare the soil, select suitable seeds and monitor crop growth.",
    "resource_url": None,
}


def create_user(role, email):
    user = User(
        full_name=f"Training {role.title()}",
        email=email,
        role=role,
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


def csrf_headers(client):
    response = client.get("/api/auth/csrf")
    assert response.status_code == 200
    return {"X-CSRFToken": response.get_json()["csrf_token"]}


def create_resource(client, payload=None):
    headers = csrf_headers(client)
    response = client.post(
        "/api/training/admin/resources",
        json=payload or ARTICLE_PAYLOAD,
        headers=headers,
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["data"]


def change_status(client, resource_id, status):
    return client.patch(
        f"/api/training/admin/resources/{resource_id}/status",
        json={"status": status},
        headers=csrf_headers(client),
    )


# ---------------------------------------------------------------------
# Access control
# ---------------------------------------------------------------------


def test_admin_training_endpoints_require_authentication(client):
    response = client.get("/api/training/admin/resources")
    assert response.status_code == 401

    response = client.post(
        "/api/training/admin/resources",
        json=ARTICLE_PAYLOAD,
        headers=csrf_headers(client),
    )
    assert response.status_code == 401


def test_training_management_rejects_staff(client, app_context):
    staff = create_user("staff", "training-staff@example.com")
    authenticate(client, staff)

    response = client.get("/api/training/admin/resources")
    assert response.status_code == 403

    response = client.post(
        "/api/training/admin/resources",
        json=ARTICLE_PAYLOAD,
        headers=csrf_headers(client),
    )
    assert response.status_code == 403


def test_training_management_rejects_customers(client, app_context):
    customer = create_user("customer", "training-customer@example.com")
    authenticate(client, customer)

    response = client.get("/api/training/admin/resources")
    assert response.status_code == 403


# ---------------------------------------------------------------------
# Resource creation and validation
# ---------------------------------------------------------------------


def test_admin_can_create_training_article_as_draft(
    client,
    app_context,
):
    admin = create_user("admin", "training-create-admin@example.com")
    authenticate(client, admin)

    resource = create_resource(client)

    assert resource["title"] == ARTICLE_PAYLOAD["title"]
    assert resource["content_type"] == "ARTICLE"
    assert resource["status"] == "DRAFT"
    assert resource["created_by"] == admin.id
    assert resource["created_by_name"] == admin.full_name
    assert resource["published_at"] is None


def test_client_cannot_set_creator_or_publication_status(
    client,
    app_context,
):
    admin = create_user("admin", "training-spoof-admin@example.com")
    authenticate(client, admin)

    payload = {
        **ARTICLE_PAYLOAD,
        "created_by": 999,
    }

    response = client.post(
        "/api/training/admin/resources",
        json=payload,
        headers=csrf_headers(client),
    )

    assert response.status_code == 400
    assert "created_by" in response.get_json()["error"]

    payload = {
        **ARTICLE_PAYLOAD,
        "status": "PUBLISHED",
    }

    response = client.post(
        "/api/training/admin/resources",
        json=payload,
        headers=csrf_headers(client),
    )

    assert response.status_code == 400
    assert "status" in response.get_json()["error"]


def test_article_requires_content(client, app_context):
    admin = create_user("admin", "training-no-content@example.com")
    authenticate(client, admin)

    payload = {
        **ARTICLE_PAYLOAD,
        "content": "   ",
    }

    response = client.post(
        "/api/training/admin/resources",
        json=payload,
        headers=csrf_headers(client),
    )

    assert response.status_code == 400


def test_external_resources_require_valid_http_url(
    client,
    app_context,
):
    admin = create_user("admin", "training-url-admin@example.com")
    authenticate(client, admin)

    payload = {
        "title": "Poultry management video",
        "category": "Poultry Management",
        "content_type": "VIDEO",
        "summary": "A practical poultry management video.",
        "content": None,
        "resource_url": "javascript:alert(1)",
    }

    response = client.post(
        "/api/training/admin/resources",
        json=payload,
        headers=csrf_headers(client),
    )

    assert response.status_code == 400

    payload["resource_url"] = "https://example.com/poultry-video"

    response = client.post(
        "/api/training/admin/resources",
        json=payload,
        headers=csrf_headers(client),
    )

    assert response.status_code == 201
    assert response.get_json()["data"]["content_type"] == "VIDEO"


def test_training_resource_rejects_invalid_category(
    client,
    app_context,
):
    admin = create_user("admin", "training-category-admin@example.com")
    authenticate(client, admin)

    payload = {
        **ARTICLE_PAYLOAD,
        "category": "Unapproved Category",
    }

    response = client.post(
        "/api/training/admin/resources",
        json=payload,
        headers=csrf_headers(client),
    )

    assert response.status_code == 400


def test_training_resource_rejects_empty_json_body(
    client,
    app_context,
):
    admin = create_user("admin", "training-empty-admin@example.com")
    authenticate(client, admin)

    response = client.post(
        "/api/training/admin/resources",
        json=[],
        headers=csrf_headers(client),
    )

    assert response.status_code == 400


# ---------------------------------------------------------------------
# Public catalogue visibility
# ---------------------------------------------------------------------


def test_public_catalogue_exposes_only_published_resources(
    client,
    app_context,
):
    admin = create_user("admin", "training-public-admin@example.com")
    authenticate(client, admin)

    draft = create_resource(client)

    published = create_resource(
        client,
        {
            **ARTICLE_PAYLOAD,
            "title": "Published poultry guide",
            "category": "Poultry Management",
        },
    )

    response = change_status(client, published["id"], "PUBLISHED")
    assert response.status_code == 200

    response = client.get("/api/training/resources")

    assert response.status_code == 200
    body = response.get_json()
    returned_ids = {item["id"] for item in body["data"]}

    assert published["id"] in returned_ids
    assert draft["id"] not in returned_ids
    assert all("status" not in item for item in body["data"])
    assert all("created_by" not in item for item in body["data"])


def test_public_endpoint_hides_draft_and_archived_resources(
    client,
    app_context,
):
    admin = create_user("admin", "training-hidden-admin@example.com")
    authenticate(client, admin)

    draft = create_resource(client)
    archived = create_resource(
        client,
        {
            **ARTICLE_PAYLOAD,
            "title": "Archived farm guide",
        },
    )

    response = change_status(client, archived["id"], "ARCHIVED")
    assert response.status_code == 200

    draft_response = client.get(
        f"/api/training/resources/{draft['id']}"
    )
    archived_response = client.get(
        f"/api/training/resources/{archived['id']}"
    )

    assert draft_response.status_code == 404
    assert archived_response.status_code == 404


def test_published_resource_is_publicly_accessible(
    client,
    app_context,
):
    admin = create_user("admin", "training-visible-admin@example.com")
    authenticate(client, admin)

    resource = create_resource(client)
    response = change_status(client, resource["id"], "PUBLISHED")
    assert response.status_code == 200

    public_response = client.get(
        f"/api/training/resources/{resource['id']}"
    )

    assert public_response.status_code == 200
    assert public_response.get_json()["data"]["id"] == resource["id"]
    assert public_response.get_json()["data"]["content"] == ARTICLE_PAYLOAD["content"]


# ---------------------------------------------------------------------
# Status lifecycle
# ---------------------------------------------------------------------


def test_training_resource_status_transitions(
    client,
    app_context,
):
    admin = create_user("admin", "training-status-admin@example.com")
    authenticate(client, admin)

    resource = create_resource(client)
    resource_id = resource["id"]

    publish = change_status(client, resource_id, "PUBLISHED")
    assert publish.status_code == 200
    assert publish.get_json()["data"]["status"] == "PUBLISHED"
    assert publish.get_json()["data"]["published_at"] is not None

    unpublish = change_status(client, resource_id, "DRAFT")
    assert unpublish.status_code == 200
    assert unpublish.get_json()["data"]["status"] == "DRAFT"
    assert unpublish.get_json()["data"]["published_at"] is None

    archive = change_status(client, resource_id, "ARCHIVED")
    assert archive.status_code == 200
    assert archive.get_json()["data"]["status"] == "ARCHIVED"

    restore = change_status(client, resource_id, "DRAFT")
    assert restore.status_code == 200
    assert restore.get_json()["data"]["status"] == "DRAFT"


def test_training_resource_rejects_invalid_status_transition(
    client,
    app_context,
):
    admin = create_user("admin", "training-transition-admin@example.com")
    authenticate(client, admin)

    resource = create_resource(client)

    response = change_status(client, resource["id"], "DRAFT")

    assert response.status_code == 400
    assert "already has this status" in response.get_json()["error"]


def test_training_resource_rejects_unknown_status(
    client,
    app_context,
):
    admin = create_user("admin", "training-invalid-status@example.com")
    authenticate(client, admin)

    resource = create_resource(client)

    response = change_status(client, resource["id"], "REVIEW")

    assert response.status_code == 400


def test_status_endpoint_rejects_extra_fields(
    client,
    app_context,
):
    admin = create_user("admin", "training-extra-status@example.com")
    authenticate(client, admin)

    resource = create_resource(client)

    response = client.patch(
        f"/api/training/admin/resources/{resource['id']}/status",
        json={"status": "PUBLISHED", "created_by": 999},
        headers=csrf_headers(client),
    )

    assert response.status_code == 400


# ---------------------------------------------------------------------
# Editing, filtering and pagination
# ---------------------------------------------------------------------


def test_admin_can_update_training_resource(
    client,
    app_context,
):
    admin = create_user("admin", "training-update-admin@example.com")
    authenticate(client, admin)

    resource = create_resource(client)

    response = client.patch(
        f"/api/training/admin/resources/{resource['id']}",
        json={"title": "Updated maize production guide"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["title"] == "Updated maize production guide"
    assert response.get_json()["data"]["summary"] == ARTICLE_PAYLOAD["summary"]


def test_training_update_rejects_empty_payload(
    client,
    app_context,
):
    admin = create_user("admin", "training-empty-update@example.com")
    authenticate(client, admin)

    resource = create_resource(client)

    response = client.patch(
        f"/api/training/admin/resources/{resource['id']}",
        json={},
        headers=csrf_headers(client),
    )

    assert response.status_code == 400


def test_admin_can_filter_training_resources(
    client,
    app_context,
):
    admin = create_user("admin", "training-filter-admin@example.com")
    authenticate(client, admin)

    crop = create_resource(client)
    poultry = create_resource(
        client,
        {
            **ARTICLE_PAYLOAD,
            "title": "Poultry health guide",
            "category": "Poultry Management",
        },
    )

    response = client.get(
        "/api/training/admin/resources?category=Poultry%20Management"
    )

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert [item["id"] for item in data] == [poultry["id"]]
    assert crop["id"] not in [item["id"] for item in data]


def test_training_resource_search_and_pagination(
    client,
    app_context,
):
    admin = create_user("admin", "training-page-admin@example.com")
    authenticate(client, admin)

    create_resource(
        client,
        {
            **ARTICLE_PAYLOAD,
            "title": "Maize planting guide",
        },
    )
    create_resource(
        client,
        {
            **ARTICLE_PAYLOAD,
            "title": "Maize pest management",
        },
    )
    create_resource(
        client,
        {
            **ARTICLE_PAYLOAD,
            "title": "Poultry feeding guide",
            "category": "Poultry Management",
            "summary": "Practical guidance on balanced poultry feeding.",
            "content": "Choose suitable feed and maintain a consistent feeding routine.",
        },
    )

    response = client.get(
        "/api/training/admin/resources?search=maize&page=1&per_page=1"
    )

    assert response.status_code == 200
    body = response.get_json()

    assert len(body["data"]) == 1
    assert body["pagination"]["total"] == 2
    assert body["pagination"]["page"] == 1
    assert body["pagination"]["per_page"] == 1
    assert body["pagination"]["total_pages"] == 2


def test_training_resource_rejects_invalid_filters_and_pagination(
    client,
    app_context,
):
    admin = create_user("admin", "training-invalid-filter@example.com")
    authenticate(client, admin)

    invalid_category = client.get(
        "/api/training/resources?category=Unknown"
    )
    invalid_type = client.get(
        "/api/training/resources?content_type=UNKNOWN"
    )
    invalid_page = client.get(
        "/api/training/resources?page=0"
    )
    invalid_size = client.get(
        "/api/training/resources?per_page=101"
    )

    assert invalid_category.status_code == 400
    assert invalid_type.status_code == 400
    assert invalid_page.status_code == 400
    assert invalid_size.status_code == 400


def test_admin_can_filter_training_resources_by_status(
    client,
    app_context,
):
    admin = create_user("admin", "training-status-filter@example.com")
    authenticate(client, admin)

    draft = create_resource(client)
    published = create_resource(
        client,
        {
            **ARTICLE_PAYLOAD,
            "title": "Published crop guide",
        },
    )
    assert change_status(client, published["id"], "PUBLISHED").status_code == 200

    response = client.get(
        "/api/training/admin/resources?status=DRAFT"
    )

    assert response.status_code == 200
    ids = {item["id"] for item in response.get_json()["data"]}

    assert draft["id"] in ids
    assert published["id"] not in ids


def test_training_resource_not_found_responses(
    client,
    app_context,
):
    admin = create_user("admin", "training-not-found@example.com")
    authenticate(client, admin)

    public_response = client.get("/api/training/resources/99999")
    admin_response = client.get("/api/training/admin/resources/99999")

    assert public_response.status_code == 404
    assert admin_response.status_code == 404
