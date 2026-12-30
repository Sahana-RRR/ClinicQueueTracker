"""Shared domain helper functions used across multiple services."""

from app.models.domain_models import FollowUpRecommendation, QueueEntry, User
from app.repositories.clinic_repositories import (
    FollowUpRepository,
    PatientRepository,
    QueueRepository,
    UserRepository,
)
from app.utils.constants import (
    CLOSED_FOLLOW_UP_STATUSES,
    DOCTOR_ADMIN_ROLES,
    ROLE_PATIENT,
    ROLE_RECEPTIONIST,
)
from app.utils.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError


def remove_waiting_queue_entry(queue_repo: QueueRepository, appointment_id: str) -> bool:
    """Remove a WAITING queue entry for an appointment and return True if removed."""
    q_entry = queue_repo.get_by_appointment(appointment_id)
    if q_entry is None or q_entry.queue_status != "WAITING":
        return False
    q_entry.queue_status = "REMOVED"
    q_entry.queue_position = 0
    q_entry.estimated_wait_mins = 0
    return True


def validate_open_follow_up(
    fu_repo: FollowUpRepository,
    follow_up_id: str,
    target_date: str,
    patient_id: str | None = None,
    action_label: str = "book",
) -> FollowUpRecommendation:
    """Load and validate that a follow-up recommendation is open, unbooked, and unexpired."""
    rec = fu_repo.get_by_id(follow_up_id)
    if rec is None:
        raise NotFoundError("Follow-up recommendation not found", "FOLLOW_UP_NOT_FOUND")
    if patient_id is not None and rec.patient_id != patient_id:
        raise ConflictError(
            "Follow-up recommendation belongs to a different patient", "FOLLOW_UP_MISMATCH"
        )
    if rec.status == "BOOKED":
        raise ConflictError(
            "This follow-up recommendation is already booked", "FOLLOW_UP_ALREADY_BOOKED"
        )
    if rec.status in CLOSED_FOLLOW_UP_STATUSES:
        raise ConflictError(
            f"Cannot {action_label} follow-up in {rec.status} status", "FOLLOW_UP_CLOSED"
        )
    if target_date > rec.valid_until_date:
        raise BadRequestError(
            f"Follow-up recommendation expired on {rec.valid_until_date}",
            "FOLLOW_UP_EXPIRED",
        )
    return rec


def resolve_emergency_confirmer(
    user_repo: UserRepository,
    actor: User,
    confirmed_by_staff_id: str | None,
    missing_message: str = (
        "Receptionist emergency insertion requires clinical staff confirmation "
        "(confirmed_by_staff_id)"
    ),
) -> str:
    """Return the user ID confirming an EMERGENCY priority change."""
    if actor.role != ROLE_RECEPTIONIST:
        return actor.id
    if confirmed_by_staff_id is None:
        raise ForbiddenError(missing_message, "CLINICAL_CONFIRMATION_REQUIRED")
    staff = user_repo.get_by_id(confirmed_by_staff_id)
    if staff is None or not staff.is_active or staff.role not in DOCTOR_ADMIN_ROLES:
        raise ForbiddenError("Invalid clinical confirmation staff ID", "INVALID_CLINICAL_CONFIRMER")
    return staff.id


def authorize_patient_record_access(
    patient_repo: PatientRepository,
    actor: User,
    patient_id: str,
    message: str = "Patients can only access their own records",
) -> None:
    """Ensure PATIENT actors can only access their own patient record."""
    if actor.role != ROLE_PATIENT:
        return
    own = patient_repo.get_by_user_id(actor.id)
    if own is None or own.id != patient_id:
        raise ForbiddenError(message, "FORBIDDEN")


def snapshot_queue_positions(entries: list[QueueEntry]) -> dict[str, int]:
    """Capture current queue_entry_id -> queue_position mapping for change detection."""
    positions: dict[str, int] = {}
    idx = 0
    while idx < len(entries):
        positions[entries[idx].id] = entries[idx].queue_position
        idx = idx + 1
    return positions
