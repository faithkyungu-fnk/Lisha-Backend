from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models import User, VeterinaryBooking, VeterinaryBookingEvent

DEFAULT_DURATION_MINUTES = 60
MIN_DURATION_MINUTES = 15
MAX_DURATION_MINUTES = 480

ACTIVE_APPOINTMENT_STATUSES = ("CONFIRMED", "IN_PROGRESS")

ALLOWED_TRANSITIONS = {
    "REQUESTED": {"CANCELLED", "REJECTED"},
    "CONFIRMED": {"CANCELLED", "REJECTED", "IN_PROGRESS"},
    "IN_PROGRESS": {"COMPLETED"},
    "COMPLETED": set(),
    "CANCELLED": set(),
    "REJECTED": set(),
}

CUSTOMER_FIELDS = {
    "animal_type",
    "animal_count",
    "farm_location",
    "symptoms",
    "requested_service",
    "existing_vet",
    "last_vet_visit",
    "grazing_method",
    "previous_treatment",
    "preferred_datetime",
    "customer_notes",
}

STRING_LIMITS = {
    "animal_type": 80,
    "farm_location": 300,
    "symptoms": 5000,
    "requested_service": 120,
    "existing_vet": 150,
    "grazing_method": 80,
    "previous_treatment": 3000,
    "customer_notes": 1000,
}


class VeterinaryBookingError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _timestamp(value):
    return value.isoformat() if value is not None else None


def _as_utc(value):
    """Normalize aware or database-returned naive datetimes to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_datetime(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise VeterinaryBookingError(
            f"{field_name} must be an ISO 8601 datetime with a timezone."
        )

    try:
        parsed = datetime.fromisoformat(
            value.strip()
        )
    except ValueError:
        raise VeterinaryBookingError(
            f"{field_name} must be a valid ISO 8601 datetime."
        ) from None

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise VeterinaryBookingError(
            f"{field_name} must include a timezone."
        )

    parsed = parsed.astimezone(UTC)

    if parsed <= datetime.now(UTC):
        raise VeterinaryBookingError(
            f"{field_name} must be a future date and time."
        )

    return parsed


def _parse_date(value, field_name):
    if value is None or value == "":
        return None

    if not isinstance(value, str):
        raise VeterinaryBookingError(
            f"{field_name} must use YYYY-MM-DD format."
        )

    try:
        return date.fromisoformat(value)
    except ValueError:
        raise VeterinaryBookingError(
            f"{field_name} must use YYYY-MM-DD format."
        ) from None


def _validate_string(payload, field, required=False):
    value = payload.get(field)

    if value is None:
        if required:
            raise VeterinaryBookingError(f"{field} is required.")
        return None

    if not isinstance(value, str):
        raise VeterinaryBookingError(f"{field} must be text.")

    value = value.strip()

    if required and not value:
        raise VeterinaryBookingError(f"{field} is required.")

    if len(value) > STRING_LIMITS[field]:
        raise VeterinaryBookingError(
            f"{field} must not exceed {STRING_LIMITS[field]} characters."
        )

    return value or None


def _validate_positive_integer(value, field, minimum, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise VeterinaryBookingError(f"{field} must be an integer.")

    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise VeterinaryBookingError(
                f"{field} must be at least {minimum}."
            )
        raise VeterinaryBookingError(
            f"{field} must be between {minimum} and {maximum}."
        )

    return value


def _booking_data(booking, include_internal=False, include_events=False):
    customer = booking.customer
    assigned_staff = booking.assigned_staff

    result = {
        "id": booking.id,
        "customer": {
            "id": customer.id,
            "full_name": customer.full_name,
            "email": customer.email,
            "phone": customer.phone,
        },
        "animal_type": booking.animal_type,
        "animal_count": booking.animal_count,
        "farm_location": booking.farm_location,
        "symptoms": booking.symptoms,
        "requested_service": booking.requested_service,
        "existing_vet": booking.existing_vet,
        "last_vet_visit": (
            booking.last_vet_visit.isoformat()
            if booking.last_vet_visit else None
        ),
        "grazing_method": booking.grazing_method,
        "previous_treatment": booking.previous_treatment,
        "preferred_datetime": _timestamp(booking.preferred_datetime),
        "scheduled_at": _timestamp(booking.scheduled_at),
        "duration_minutes": booking.duration_minutes,
        "status": booking.status,
        "customer_notes": booking.customer_notes,
        "assigned_staff": (
            {
                "id": assigned_staff.id,
                "full_name": assigned_staff.full_name,
                "email": assigned_staff.email,
                "phone": assigned_staff.phone,
            }
            if assigned_staff else None
        ),
        "created_at": _timestamp(booking.created_at),
        "updated_at": _timestamp(booking.updated_at),
    }

    if include_internal:
        result["staff_notes"] = booking.staff_notes

    if include_events:
        result["events"] = [
            {
                "id": event.id,
                "event_type": event.event_type,
                "previous_status": event.previous_status,
                "new_status": event.new_status,
                "note": event.note,
                "actor": {
                    "id": event.actor.id,
                    "full_name": event.actor.full_name,
                },
                "created_at": _timestamp(event.created_at),
            }
            for event in booking.events
        ]

    return result


def _record_event(
    booking,
    actor,
    event_type,
    previous_status=None,
    new_status=None,
    note=None,
):
    db.session.add(
        VeterinaryBookingEvent(
            booking=booking,
            actor=actor,
            event_type=event_type,
            previous_status=previous_status,
            new_status=new_status,
            note=note,
        )
    )


def _commit():
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise VeterinaryBookingError(
            "The booking could not be saved because of a data conflict.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise


def _get_booking(booking_id, lock=False):
    query = select(VeterinaryBooking).where(
        VeterinaryBooking.id == booking_id
    )

    if lock:
        query = query.with_for_update()

    booking = db.session.execute(query).scalar_one_or_none()

    if booking is None:
        raise VeterinaryBookingError("Veterinary booking not found.", 404)

    return booking


def _validate_staff_assignment(staff_id, lock=False):
    query = select(User).where(
        User.id == staff_id,
        User.role == "staff",
        User.is_active.is_(True),
    )

    if lock:
        query = query.with_for_update()

    staff = db.session.execute(query).scalar_one_or_none()

    if staff is None:
        raise VeterinaryBookingError(
            "The selected staff member is not active or does not exist.",
            409,
        )

    return staff


def _check_staff_availability(
    staff_id,
    scheduled_at,
    duration_minutes,
    exclude_booking_id=None,
):
    """
    Check overlapping active appointments.

    The maximum duration is eight hours, so appointments starting more
    than eight hours before the proposed start cannot overlap it.
    The staff row is locked before this query by the scheduling operation.
    """
    proposed_start = _as_utc(scheduled_at)
    proposed_end = proposed_start + timedelta(minutes=duration_minutes)
    earliest_candidate = proposed_start - timedelta(
        minutes=MAX_DURATION_MINUTES
    )

    query = select(VeterinaryBooking).where(
        VeterinaryBooking.assigned_staff_id == staff_id,
        VeterinaryBooking.status.in_(ACTIVE_APPOINTMENT_STATUSES),
        VeterinaryBooking.scheduled_at >= earliest_candidate,
        VeterinaryBooking.scheduled_at < proposed_end,
    )

    if exclude_booking_id is not None:
        query = query.where(
            VeterinaryBooking.id != exclude_booking_id
        )

    existing_bookings = db.session.execute(query).scalars().all()

    for existing in existing_bookings:
        existing_start = _as_utc(existing.scheduled_at)
        existing_end = existing_start + timedelta(
            minutes=existing.duration_minutes
        )

        if existing_start < proposed_end and existing_end > proposed_start:
            raise VeterinaryBookingError(
                "The selected staff member already has an appointment "
                "during that time.",
                409,
            )


def _validate_pagination(page, per_page):
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise VeterinaryBookingError(
            "page must be a positive integer."
        )

    if (
        isinstance(per_page, bool)
        or not isinstance(per_page, int)
        or not 1 <= per_page <= 100
    ):
        raise VeterinaryBookingError(
            "per_page must be between 1 and 100."
        )


def create_customer_booking(customer, payload):
    if not isinstance(payload, dict):
        raise VeterinaryBookingError("A JSON object is required.")

    unknown_fields = set(payload) - CUSTOMER_FIELDS
    if unknown_fields:
        raise VeterinaryBookingError(
            f"Unsupported fields: {', '.join(sorted(unknown_fields))}."
        )

    if customer.role != "customer" or not customer.is_active:
        raise VeterinaryBookingError(
            "An active customer account is required.",
            403,
        )

    animal_count = _validate_positive_integer(
        payload.get("animal_count", 1),
        "animal_count",
        1,
        1000,
    )

    preferred_datetime = None
    if payload.get("preferred_datetime") is not None:
        preferred_datetime = _parse_datetime(
            payload["preferred_datetime"],
            "preferred_datetime",
        )

    booking = VeterinaryBooking(
        customer_id=customer.id,
        animal_type=_validate_string(
            payload, "animal_type", required=True
        ),
        animal_count=animal_count,
        farm_location=_validate_string(
            payload, "farm_location", required=True
        ),
        symptoms=_validate_string(
            payload, "symptoms", required=True
        ),
        requested_service=_validate_string(
            payload, "requested_service", required=True
        ),
        existing_vet=_validate_string(payload, "existing_vet"),
        last_vet_visit=_parse_date(
            payload.get("last_vet_visit"),
            "last_vet_visit",
        ),
        grazing_method=_validate_string(payload, "grazing_method"),
        previous_treatment=_validate_string(
            payload, "previous_treatment"
        ),
        preferred_datetime=preferred_datetime,
        customer_notes=_validate_string(payload, "customer_notes"),
        status="REQUESTED",
        duration_minutes=DEFAULT_DURATION_MINUTES,
    )

    db.session.add(booking)

    _record_event(
        booking,
        customer,
        "CREATED",
        new_status="REQUESTED",
    )

    _commit()
    return _booking_data(booking)


def list_customer_bookings(
    customer_id,
    page=1,
    per_page=20,
):
    _validate_pagination(page, per_page)

    query = select(VeterinaryBooking).where(
        VeterinaryBooking.customer_id == customer_id
    )

    total = db.session.scalar(
        select(func.count()).select_from(
            query.with_only_columns(
                VeterinaryBooking.id
            ).order_by(None).subquery()
        )
    ) or 0

    bookings = db.session.execute(
        query.options(
            selectinload(VeterinaryBooking.customer),
            selectinload(VeterinaryBooking.assigned_staff),
        )
        .order_by(
            VeterinaryBooking.created_at.desc(),
            VeterinaryBooking.id.desc(),
        )
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).scalars().all()

    return {
        "data": [_booking_data(item) for item in bookings],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def get_customer_booking(customer_id, booking_id):
    booking = db.session.execute(
        select(VeterinaryBooking).where(
            VeterinaryBooking.id == booking_id,
            VeterinaryBooking.customer_id == customer_id,
        )
    ).scalar_one_or_none()

    if booking is None:
        raise VeterinaryBookingError("Veterinary booking not found.", 404)

    return _booking_data(booking)


def cancel_customer_booking(customer, booking_id):
    booking = db.session.execute(
        select(VeterinaryBooking)
        .where(
            VeterinaryBooking.id == booking_id,
            VeterinaryBooking.customer_id == customer.id,
        )
        .with_for_update()
    ).scalar_one_or_none()

    if booking is None:
        raise VeterinaryBookingError("Veterinary booking not found.", 404)

    if booking.status not in {"REQUESTED", "CONFIRMED"}:
        raise VeterinaryBookingError(
            "This booking can no longer be cancelled.",
            409,
        )

    previous_status = booking.status
    booking.status = "CANCELLED"

    _record_event(
        booking,
        customer,
        "STATUS_CHANGED",
        previous_status=previous_status,
        new_status="CANCELLED",
        note="Cancelled by customer.",
    )

    _commit()
    return _booking_data(booking)


def list_admin_veterinary_bookings(
    status=None,
    assigned_staff_id=None,
    search=None,
    page=1,
    per_page=20,
):
    _validate_pagination(page, per_page)

    if status is not None and status not in {
        "REQUESTED", "CONFIRMED", "IN_PROGRESS",
        "COMPLETED", "CANCELLED", "REJECTED",
    }:
        raise VeterinaryBookingError("Invalid booking status.")

    if assigned_staff_id is not None:
        assigned_staff_id = _validate_positive_integer(
            assigned_staff_id,
            "assigned_staff_id",
            1,
        )

    if search is not None:
        if not isinstance(search, str) or len(search) > 100:
            raise VeterinaryBookingError(
                "Search must not exceed 100 characters."
            )
        search = search.strip() or None

    query = select(VeterinaryBooking).join(
        User,
        VeterinaryBooking.customer_id == User.id,
    )

    if status:
        query = query.where(VeterinaryBooking.status == status)

    if assigned_staff_id is not None:
        query = query.where(
            VeterinaryBooking.assigned_staff_id == assigned_staff_id
        )

    if search:
        term = f"%{search}%"
        query = query.where(
            or_(
                User.full_name.ilike(term),
                User.email.ilike(term),
                User.phone.ilike(term),
                VeterinaryBooking.animal_type.ilike(term),
                VeterinaryBooking.farm_location.ilike(term),
                VeterinaryBooking.requested_service.ilike(term),
            )
        )

    total = db.session.scalar(
        select(func.count()).select_from(
            query.with_only_columns(
                VeterinaryBooking.id
            ).order_by(None).subquery()
        )
    ) or 0

    bookings = db.session.execute(
        query.options(
            selectinload(VeterinaryBooking.customer),
            selectinload(VeterinaryBooking.assigned_staff),
        )
        .order_by(
            VeterinaryBooking.created_at.desc(),
            VeterinaryBooking.id.desc(),
        )
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).scalars().all()

    return {
        "data": [
            _booking_data(item, include_internal=True)
            for item in bookings
        ],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def get_admin_veterinary_booking(booking_id):
    booking = _get_booking(booking_id)
    return _booking_data(
        booking,
        include_internal=True,
        include_events=True,
    )


def schedule_veterinary_booking(actor, booking_id, payload):
    if not isinstance(payload, dict):
        raise VeterinaryBookingError("A JSON object is required.")

    allowed_fields = {
        "assigned_staff_id",
        "scheduled_at",
        "duration_minutes",
    }

    if set(payload) - allowed_fields:
        raise VeterinaryBookingError(
            "Only assigned_staff_id, scheduled_at and duration_minutes "
            "may be provided."
        )

    if "assigned_staff_id" not in payload or "scheduled_at" not in payload:
        raise VeterinaryBookingError(
            "assigned_staff_id and scheduled_at are required."
        )

    staff_id = _validate_positive_integer(
        payload["assigned_staff_id"],
        "assigned_staff_id",
        1,
    )
    scheduled_at = _parse_datetime(
        payload["scheduled_at"],
        "scheduled_at",
    )

    booking = _get_booking(booking_id, lock=True)

    if booking.status not in {"REQUESTED", "CONFIRMED"}:
        raise VeterinaryBookingError(
            "Only requested or confirmed bookings can be scheduled.",
            409,
        )

    duration = payload.get(
        "duration_minutes",
        booking.duration_minutes,
    )
    duration = _validate_positive_integer(
        duration,
        "duration_minutes",
        MIN_DURATION_MINUTES,
        MAX_DURATION_MINUTES,
    )

    # Lock the target staff row before checking availability. Every
    # scheduling operation takes this lock before its conflict query.
    staff = _validate_staff_assignment(staff_id, lock=True)

    _check_staff_availability(
        staff.id,
        scheduled_at,
        duration,
        exclude_booking_id=booking.id,
    )

    previous_status = booking.status
    previous_staff_id = booking.assigned_staff_id
    previous_scheduled_at = booking.scheduled_at
    previous_duration = booking.duration_minutes

    booking.assigned_staff_id = staff.id
    booking.scheduled_at = scheduled_at
    booking.duration_minutes = duration
    booking.status = "CONFIRMED"

    if previous_staff_id != staff.id:
        _record_event(
            booking,
            actor,
            "ASSIGNED",
            note=f"Assigned to {staff.full_name}.",
        )

    if (
        previous_scheduled_at is None
        or _as_utc(previous_scheduled_at) != scheduled_at
        or previous_duration != duration
    ):
        _record_event(
            booking,
            actor,
            "SCHEDULE_CHANGED",
            note=(
                f"Scheduled for {scheduled_at.isoformat()} "
                f"({duration} minutes)."
            ),
        )

    if previous_status != "CONFIRMED":
        _record_event(
            booking,
            actor,
            "STATUS_CHANGED",
            previous_status=previous_status,
            new_status="CONFIRMED",
        )

    _commit()
    return _booking_data(booking, include_internal=True)


def update_veterinary_booking_status(actor, booking_id, new_status):
    valid_statuses = {
        "CANCELLED",
        "REJECTED",
        "IN_PROGRESS",
        "COMPLETED",
    }

    if not isinstance(new_status, str) or new_status not in valid_statuses:
        raise VeterinaryBookingError("Invalid target booking status.")

    booking = _get_booking(booking_id, lock=True)
    previous_status = booking.status

    if new_status not in ALLOWED_TRANSITIONS[previous_status]:
        raise VeterinaryBookingError(
            f"A booking cannot transition from {previous_status} "
            f"to {new_status}.",
            409,
        )

    if (
        new_status in {"IN_PROGRESS", "COMPLETED"}
        and (
            booking.assigned_staff_id is None
            or booking.scheduled_at is None
        )
    ):
        raise VeterinaryBookingError(
            "The booking must be assigned and scheduled first.",
            409,
        )

    booking.status = new_status

    _record_event(
        booking,
        actor,
        "STATUS_CHANGED",
        previous_status=previous_status,
        new_status=new_status,
    )

    _commit()
    return _booking_data(booking, include_internal=True)


def update_veterinary_booking_notes(actor, booking_id, payload):
    if not isinstance(payload, dict) or set(payload) != {"staff_notes"}:
        raise VeterinaryBookingError(
            "Provide only the staff_notes field."
        )

    notes = payload["staff_notes"]

    if notes is not None:
        if not isinstance(notes, str):
            raise VeterinaryBookingError("staff_notes must be text.")

        notes = notes.strip() or None

        if notes is not None and len(notes) > 2000:
            raise VeterinaryBookingError(
                "staff_notes must not exceed 2000 characters."
            )

    booking = _get_booking(booking_id, lock=True)
    booking.staff_notes = notes

    _record_event(
        booking,
        actor,
        "NOTE_ADDED",
        note="Staff notes updated.",
    )

    _commit()
    return _booking_data(booking, include_internal=True)
