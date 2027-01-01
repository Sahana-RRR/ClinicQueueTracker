"""Endpoints for Appointments, Multi-Branch Transfer, and Follow-Up Management."""

from datetime import timedelta

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, get_notification_service, require_roles
from app.interfaces.notification_interface import INotificationService
from app.models.domain_models import User
from app.repositories.clinic_repositories import PatientRepository
from app.schemas.api_schemas import (
    AppointmentCancel,
    AppointmentCreate,
    AppointmentReschedule,
    CheckInRequest,
    FollowUpBookRequest,
    FollowUpCreate,
    FollowUpExtendRequest,
    FollowUpStatusUpdate,
    TransferBranchRequest,
)
from app.services.appointment_service import AppointmentService
from app.services.follow_up_service import FollowUpService
from app.utils.constants import STAFF_LIST
from app.utils.exceptions import BadRequestError, ForbiddenError
from app.utils.time_utils import clinic_now_naive, parse_iso_date

router = APIRouter(prefix="/api", tags=["Appointments & Follow-Ups"])


@router.post("/appointments", status_code=status.HTTP_201_CREATED)
def book_appointment(
    req: AppointmentCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    if user.role == "PATIENT":
        own = PatientRepository(db).get_by_user_id(user.id)
        if own is None or own.id != req.patient_id:
            raise ForbiddenError("Patients can only book appointments for themselves", "FORBIDDEN")
    appt = AppointmentService(db, notifier).book_appointment(req, actor=user)
    return {
        "appointmentId": appt.id,
        "appointmentCode": appt.appointment_code,
        "branchId": appt.branch_id,
        "status": appt.status,
        "bookingType": appt.booking_type,
    }


@router.get("/appointments")
def list_day_appointments(
    date: str | None = Query(default=None),
    branch_id: str | None = Query(default=None, alias="branchId"),
    doctor_id: str | None = Query(default=None, alias="doctorId"),
    db: Session = Depends(get_db),
    _staff: User = Depends(require_roles(STAFF_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    target_date = date if date is not None and len(date) > 0 else clinic_now_naive().strftime("%Y-%m-%d")
    try:
        parse_iso_date(target_date)
    except ValueError as exc:
        raise BadRequestError(str(exc), "INVALID_DATE_FORMAT") from exc
    return AppointmentService(db, notifier).list_appointments_for_day(
        appointment_date=target_date,
        branch_id=branch_id,
        doctor_id=doctor_id,
    )


@router.get("/appointments/upcoming")
def list_upcoming_appointments(
    start_date: str | None = Query(default=None, alias="startDate"),
    days: int = Query(default=7, ge=1, le=31),
    branch_id: str | None = Query(default=None, alias="branchId"),
    doctor_id: str | None = Query(default=None, alias="doctorId"),
    db: Session = Depends(get_db),
    _staff: User = Depends(require_roles(STAFF_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    default_start = (clinic_now_naive().date() + timedelta(days=1)).isoformat()
    resolved_start = start_date if start_date is not None and len(start_date) > 0 else default_start
    try:
        parse_iso_date(resolved_start)
    except ValueError as exc:
        raise BadRequestError(str(exc), "INVALID_DATE_FORMAT") from exc
    return AppointmentService(db, notifier).list_upcoming_appointments(
        start_date=resolved_start,
        days=days,
        branch_id=branch_id,
        doctor_id=doctor_id,
    )


@router.get("/appointments/{appointment_id}")
def get_appointment(
    appointment_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    appt = AppointmentService(db, notifier).get_appointment(appointment_id)
    if user.role == "PATIENT":
        own = PatientRepository(db).get_by_user_id(user.id)
        if own is None or own.id != appt.patient_id:
            raise ForbiddenError("Cannot view another patient's appointment", "FORBIDDEN")
    return {
        "appointmentId": appt.id,
        "appointmentCode": appt.appointment_code,
        "patientId": appt.patient_id,
        "doctorId": appt.doctor_id,
        "branchId": appt.branch_id,
        "followUpId": appt.follow_up_id,
        "appointmentDate": appt.appointment_date,
        "appointmentTime": appt.appointment_time,
        "status": appt.status,
        "bookingType": appt.booking_type,
        "isLateArrival": appt.is_late_arrival,
        "isOutsideRecommendedWindow": appt.is_outside_recommended_window,
    }


@router.patch("/appointments/{appointment_id}/reschedule")
def reschedule_appointment(
    appointment_id: str,
    req: AppointmentReschedule,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    appt = AppointmentService(db, notifier).reschedule_appointment(appointment_id, req, actor=user)
    return {
        "appointmentId": appt.id,
        "branchId": appt.branch_id,
        "appointmentDate": appt.appointment_date,
        "appointmentTime": appt.appointment_time,
        "status": appt.status,
        "isOutsideRecommendedWindow": appt.is_outside_recommended_window,
    }


@router.patch("/appointments/{appointment_id}/cancel")
def cancel_appointment(
    appointment_id: str,
    req: AppointmentCancel,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    appt = AppointmentService(db, notifier).cancel_appointment(appointment_id, req, actor=user)
    return {"appointmentId": appt.id, "status": appt.status}


@router.post("/appointments/{appointment_id}/check-in")
def check_in_appointment(
    appointment_id: str,
    req: CheckInRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return AppointmentService(db, notifier).check_in(appointment_id, req, actor=user)


@router.post("/appointments/{appointment_id}/transfer-branch")
def transfer_branch(
    appointment_id: str,
    req: TransferBranchRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    return AppointmentService(db, notifier).transfer_branch(appointment_id, req, actor=user)


# --- Follow-Up Endpoints ---
@router.post("/consultations/{consultation_id}/follow-up", status_code=status.HTTP_201_CREATED)
def recommend_follow_up(
    consultation_id: str,
    req: FollowUpCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    rec = FollowUpService(db, notifier).recommend_follow_up(
        consultation_id, req, actor_id=user.id, actor_role=user.role
    )
    return {
        "followUpId": rec.id,
        "originalConsultationId": rec.original_consultation_id,
        "patientId": rec.patient_id,
        "recommendedDoctorId": rec.recommended_doctor_id,
        "preferredBranchId": rec.preferred_branch_id,
        "recommendedDate": rec.recommended_date,
        "validUntilDate": rec.valid_until_date,
        "status": rec.status,
    }


@router.get("/patients/{patient_id}/follow-ups")
def list_patient_follow_ups(
    patient_id: str,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    if user.role == "PATIENT":
        own = PatientRepository(db).get_by_user_id(user.id)
        if own is None or own.id != patient_id:
            raise ForbiddenError("Patients can only view their own follow-ups", "FORBIDDEN")
    rows = FollowUpService(db, notifier).list_patient_follow_ups(patient_id, status=status)
    out: list[dict] = []
    idx = 0
    while idx < len(rows):
        fu = rows[idx]
        out.append(
            {
                "followUpId": fu.id,
                "originalConsultationId": fu.original_consultation_id,
                "recommendedDoctorId": fu.recommended_doctor_id,
                "preferredBranchId": fu.preferred_branch_id,
                "recommendedDate": fu.recommended_date,
                "validUntilDate": fu.valid_until_date,
                "status": fu.status,
                "bookedAppointmentId": fu.booked_appointment_id,
                "actualVisitDate": fu.actual_visit_date,
                "notes": fu.notes,
            }
        )
        idx = idx + 1
    return out


@router.post("/follow-ups/{follow_up_id}/book", status_code=status.HTTP_201_CREATED)
def book_follow_up(
    follow_up_id: str,
    req: FollowUpBookRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    appt = AppointmentService(db, notifier).book_follow_up(follow_up_id, req, actor=user)
    return {
        "appointmentId": appt.id,
        "appointmentCode": appt.appointment_code,
        "followUpId": appt.follow_up_id,
        "branchId": appt.branch_id,
        "status": appt.status,
        "bookingType": appt.booking_type,
        "isOutsideRecommendedWindow": appt.is_outside_recommended_window,
    }


@router.patch("/follow-ups/{follow_up_id}/status")
def update_follow_up_status(
    follow_up_id: str,
    req: FollowUpStatusUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    rec = FollowUpService(db, notifier).mark_status(
        follow_up_id, req, actor_id=user.id, actor_role=user.role
    )
    return {"followUpId": rec.id, "status": rec.status}


@router.patch("/follow-ups/{follow_up_id}/extend")
def extend_follow_up_validity(
    follow_up_id: str,
    req: FollowUpExtendRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    notifier: INotificationService = Depends(get_notification_service),
):
    rec = FollowUpService(db, notifier).extend_validity(
        follow_up_id, req, actor_id=user.id, actor_role=user.role
    )
    return {
        "followUpId": rec.id,
        "status": rec.status,
        "validUntilDate": rec.valid_until_date,
    }
