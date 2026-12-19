from datetime import UTC, datetime

from app.extensions import db


class VeterinaryBooking(db.Model):
    __tablename__ = "veterinary_bookings"

    id = db.Column(db.Integer, primary_key=True)

    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    assigned_staff_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )

    animal_type = db.Column(db.String(80), nullable=False)
    animal_count = db.Column(db.Integer, nullable=False, default=1)

    farm_location = db.Column(db.String(300), nullable=False)
    symptoms = db.Column(db.Text, nullable=False)
    requested_service = db.Column(db.String(120), nullable=False)

    existing_vet = db.Column(db.String(150), nullable=True)
    last_vet_visit = db.Column(db.Date, nullable=True)
    grazing_method = db.Column(db.String(80), nullable=True)
    previous_treatment = db.Column(db.Text, nullable=True)

    preferred_datetime = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )
    scheduled_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )

    duration_minutes = db.Column(
        db.Integer,
        nullable=False,
        default=60,
        server_default="60",
    )

    status = db.Column(
        db.String(20),
        nullable=False,
        default="REQUESTED",
        server_default="REQUESTED",
    )

    customer_notes = db.Column(db.String(1000), nullable=True)
    staff_notes = db.Column(db.String(2000), nullable=True)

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
        backref="veterinary_bookings",
    )
    assigned_staff = db.relationship(
        "User",
        foreign_keys=[assigned_staff_id],
        backref="assigned_veterinary_bookings",
    )
    events = db.relationship(
        "VeterinaryBookingEvent",
        back_populates="booking",
        order_by="VeterinaryBookingEvent.created_at",
        passive_deletes=True,
    )

    __table_args__ = (
        db.CheckConstraint(
            "animal_count > 0",
            name="ck_vet_booking_animal_count_positive",
        ),
        db.CheckConstraint(
            "duration_minutes BETWEEN 15 AND 480",
            name="ck_vet_booking_duration_valid",
        ),
        db.CheckConstraint(
            "status IN ('REQUESTED', 'CONFIRMED', 'IN_PROGRESS', "
            "'COMPLETED', 'CANCELLED', 'REJECTED')",
            name="ck_vet_booking_status_valid",
        ),
        db.CheckConstraint(
            "length(trim(animal_type)) > 0",
            name="ck_vet_booking_animal_type_not_empty",
        ),
        db.CheckConstraint(
            "length(trim(farm_location)) > 0",
            name="ck_vet_booking_location_not_empty",
        ),
        db.CheckConstraint(
            "length(trim(symptoms)) > 0",
            name="ck_vet_booking_symptoms_not_empty",
        ),
        db.CheckConstraint(
            "length(trim(requested_service)) > 0",
            name="ck_vet_booking_service_not_empty",
        ),
        db.Index(
            "ix_vet_booking_status_created",
            "status",
            "created_at",
        ),
        db.Index(
            "ix_vet_booking_staff_schedule",
            "assigned_staff_id",
            "scheduled_at",
        ),
    )

    def __repr__(self):
        return (
            f"<VeterinaryBooking id={self.id} "
            f"customer={self.customer_id} status={self.status}>"
        )


class VeterinaryBookingEvent(db.Model):
    __tablename__ = "veterinary_booking_events"

    id = db.Column(db.Integer, primary_key=True)

    booking_id = db.Column(
        db.Integer,
        db.ForeignKey("veterinary_bookings.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    actor_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    event_type = db.Column(db.String(30), nullable=False)
    previous_status = db.Column(db.String(20), nullable=True)
    new_status = db.Column(db.String(20), nullable=True)
    note = db.Column(db.String(1000), nullable=True)

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    booking = db.relationship(
        "VeterinaryBooking",
        back_populates="events",
    )
    actor = db.relationship("User")

    __table_args__ = (
        db.CheckConstraint(
            "event_type IN ('CREATED', 'STATUS_CHANGED', "
            "'ASSIGNED', 'SCHEDULE_CHANGED', 'NOTE_ADDED')",
            name="ck_vet_booking_event_type_valid",
        ),
        db.CheckConstraint(
            "previous_status IS NULL OR previous_status IN "
            "('REQUESTED', 'CONFIRMED', 'IN_PROGRESS', "
            "'COMPLETED', 'CANCELLED', 'REJECTED')",
            name="ck_vet_booking_event_previous_status_valid",
        ),
        db.CheckConstraint(
            "new_status IS NULL OR new_status IN "
            "('REQUESTED', 'CONFIRMED', 'IN_PROGRESS', "
            "'COMPLETED', 'CANCELLED', 'REJECTED')",
            name="ck_vet_booking_event_new_status_valid",
        ),
    )

    def __repr__(self):
        return (
            f"<VeterinaryBookingEvent booking={self.booking_id} "
            f"type={self.event_type}>"
        )
