from datetime import UTC, datetime

from app.extensions import db


class TrainingResource(db.Model):
    __tablename__ = "training_resources"

    id = db.Column(db.Integer, primary_key=True)

    title = db.Column(db.String(180), nullable=False)
    category = db.Column(db.String(100), nullable=False)
    content_type = db.Column(db.String(20), nullable=False)

    summary = db.Column(db.String(500), nullable=False)
    content = db.Column(db.Text, nullable=True)
    resource_url = db.Column(db.String(1000), nullable=True)

    status = db.Column(
        db.String(20),
        nullable=False,
        default="DRAFT",
        server_default="DRAFT",
    )

    created_by = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    published_at = db.Column(db.DateTime(timezone=True), nullable=True)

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

    creator = db.relationship("User")

    __table_args__ = (
        db.CheckConstraint(
            "length(trim(title)) > 0",
            name="ck_training_resource_title_not_empty",
        ),
        db.CheckConstraint(
            "length(trim(category)) > 0",
            name="ck_training_resource_category_not_empty",
        ),
        db.CheckConstraint(
            "length(trim(summary)) > 0",
            name="ck_training_resource_summary_not_empty",
        ),
        db.CheckConstraint(
            "content_type IN ('ARTICLE', 'VIDEO', 'PDF', 'LINK')",
            name="ck_training_resource_content_type_valid",
        ),
        db.CheckConstraint(
            "status IN ('DRAFT', 'PUBLISHED', 'ARCHIVED')",
            name="ck_training_resource_status_valid",
        ),
        db.CheckConstraint(
            "(content_type = 'ARTICLE' AND "
            "content IS NOT NULL AND length(trim(content)) > 0) "
            "OR "
            "(content_type IN ('VIDEO', 'PDF', 'LINK') AND "
            "resource_url IS NOT NULL AND length(trim(resource_url)) > 0)",
            name="ck_training_resource_content_valid",
        ),
        db.Index(
            "ix_training_resources_status_category",
            "status",
            "category",
        ),
        db.Index(
            "ix_training_resources_status_created",
            "status",
            "created_at",
        ),
    )

    def __repr__(self):
        return f"<TrainingResource {self.id} {self.title!r}>"
