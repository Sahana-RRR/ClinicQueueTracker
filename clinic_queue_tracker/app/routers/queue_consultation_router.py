"""Endpoints for Queue Management, Emergency Priority, and Consultations."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, get_notification_service, require_roles
from app.interfaces.notification_interface import INotificationService
from app.models.domain_models import User
from app.repositories.clinic_repositories import AppointmentRepository, PatientRepository
from app.schemas.api_schemas import (
    ConsultationCompleteRequest,
    ConsultationCorrectRequest,
    ConsultationDelayRequest,
    ConsultationStartRequest,
    EmergencyQueueRequest,
    ManualReorderRequest,
    PriorityUpdateRequest,
    QueueLeaveRequest,
    TransitDelayRequest,
    WalkInRequest,
)
from app.services.consultation_service import ConsultationService
from app.services.queue_service import QueueManagementService
from app.utils.constants import STAFF_LIST
from app.utils.exceptions import ForbiddenError, NotFoundError

router = APIRouter(prefix="/api", tags=["Queue & Consultations"])


@router.post("/queue/walk-in", status_code=status.HTTP_201_CREATED)
def register_walk_in(
    req: WalkInRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return QueueManagementService(db, notifier).register_walk_in(req, actor=user)


@router.post("/queue/emergency", status_code=status.HTTP_201_CREATED)
def register_emergency(
    req: EmergencyQueueRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return QueueManagementService(db, notifier).register_emergency(req, actor=user)


@router.patch("/queue/{queue_entry_id}/priority")
def update_queue_priority(
    queue_entry_id: str,
    req: PriorityUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    entry = QueueManagementService(db, notifier).update_priority(queue_entry_id, req, actor=user)
    return {
        "queueEntryId": entry.id,
        "priorityLevel": entry.priority_level,
        "queuePosition": entry.queue_position,
        "estimatedWaitMins": entry.estimated_wait_mins,
    }


@router.patch("/queue/{queue_entry_id}/reorder")
def manual_reorder_queue(
    queue_entry_id: str,
    req: ManualReorderRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return QueueManagementService(db, notifier).manual_reorder(queue_entry_id, req, actor=user)


@router.post("/queue/{queue_entry_id}/leave")
def leave_queue(
    queue_entry_id: str,
    req: QueueLeaveRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return QueueManagementService(db, notifier).leave_queue(queue_entry_id, req, actor=user)


@router.post("/queue/{queue_entry_id}/rejoin")
def rejoin_queue(
    queue_entry_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return QueueManagementService(db, notifier).rejoin_queue(queue_entry_id, actor=user)


@router.get("/doctors/{doctor_id}/queue")
def get_doctor_queue(
    doctor_id: str,
    branch_id: str = Query(alias="branchId"),
    db: Session = Depends(get_db),
    _staff: User = Depends(require_roles(STAFF_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    return QueueManagementService(db, notifier).get_doctor_queue(branch_id, doctor_id)


@router.post("/doctors/{doctor_id}/transit-delay")
def record_doctor_transit_delay(
    doctor_id: str,
    req: TransitDelayRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return QueueManagementService(db, notifier).record_transit_delay(doctor_id, req, actor=user)


@router.get("/appointments/{appointment_id}/queue-status")
def get_appointment_queue_status(
    appointment_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    if user.role == "PATIENT":
        appt = AppointmentRepository(db).get_by_id(appointment_id)
        if appt is None:
            raise NotFoundError("Appointment not found", "APPOINTMENT_NOT_FOUND")
        own = PatientRepository(db).get_by_user_id(user.id)
        if own is None or own.id != appt.patient_id:
            raise ForbiddenError("Patients can only track their own appointment queue status", "FORBIDDEN")
    return QueueManagementService(db, notifier).get_appointment_queue_status(appointment_id)


# --- Consultations ---
@router.post("/doctors/{doctor_id}/consultations/start", status_code=status.HTTP_201_CREATED)
def start_consultation(
    doctor_id: str,
    req: ConsultationStartRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return ConsultationService(db, notifier).start_next_consultation(
        doctor_id=doctor_id, branch_id=req.branch_id, actor=user
    )


@router.patch("/consultations/{consultation_id}/delay")
def record_consultation_delay(
    consultation_id: str,
    req: ConsultationDelayRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return ConsultationService(db, notifier).record_delay(consultation_id, req, actor=user)


@router.post("/consultations/{consultation_id}/complete")
def complete_consultation(
    consultation_id: str,
    req: ConsultationCompleteRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return ConsultationService(db, notifier).complete_consultation(consultation_id, req, actor=user)


@router.patch("/consultations/{consultation_id}/correct")
def correct_consultation(
    consultation_id: str,
    req: ConsultationCorrectRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    cons = ConsultationService(db, notifier).correct_consultation(consultation_id, req, actor=user)
    return {
        "consultationId": cons.id,
        "outcomeNotes": cons.outcome_notes,
        "actualDurationMins": cons.actual_duration_mins,
        "correctionCount": cons.correction_count,
    }
