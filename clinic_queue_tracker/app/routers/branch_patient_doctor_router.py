"""Endpoints for Branches, Patients, and Doctors."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, get_notification_service, get_optional_user, require_roles
from app.interfaces.notification_interface import INotificationService
from app.models.domain_models import User
from app.repositories.clinic_repositories import DoctorRepository, PatientRepository
from app.schemas.api_schemas import (
    BranchCloseRequest,
    BranchCreate,
    BranchSettingsUpdate,
    DoctorAvailabilityUpdate,
    DoctorBreakCreate,
    DoctorCreate,
    DoctorScheduleCreate,
    DoctorScheduleOverrideCreate,
    PatientCreate,
    PatientUpdate,
)
from app.services.branch_patient_doctor_service import BranchService, DoctorService, PatientService
from app.utils.constants import (
    ADMIN_ONLY_LIST,
    ADMIN_RECEPTIONIST_LIST,
    DOCTOR_ADMIN_LIST,
    MIN_BOOKING_LEAD_TIME_MINS,
    ROLE_ADMIN,
    ROLE_DOCTOR,
    ROLE_PATIENT,
    STAFF_LIST,
)
from app.utils.exceptions import ForbiddenError


def _authorize_doctor_self_or_admin(db: Session, doctor_id: str, actor: User) -> None:
    if actor.role == ROLE_ADMIN:
        return
    doc = DoctorRepository(db).get_by_id(doctor_id)
    if doc is None or doc.user_id != actor.id:
        raise ForbiddenError(
            "Doctors can only modify their own schedule, leave, or availability",
            "CROSS_DOCTOR_DENIED",
        )

router = APIRouter(prefix="/api", tags=["Branches, Patients & Doctors"])


# --- Branches ---
@router.post("/branches", status_code=status.HTTP_201_CREATED)
def create_branch(
    req: BranchCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
):
    return BranchService(db).create_branch(req)


@router.get("/branches")
def list_branches(db: Session = Depends(get_db)):
    branches = BranchService(db).list_branches()
    out: list[dict] = []
    idx = 0
    while idx < len(branches):
        b = branches[idx]
        out.append(
            {
                "branchId": b.id,
                "branchCode": b.branch_code,
                "branchName": b.branch_name,
                "address": b.address,
                "isActive": b.is_active,
            }
        )
        idx = idx + 1
    return out


@router.put("/branches/{branch_id}/settings")
def update_branch_settings(
    branch_id: str,
    req: BranchSettingsUpdate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
):
    cfg = BranchService(db).update_settings(branch_id, req)
    return {
        "branchId": cfg.branch_id,
        "noShowGraceMins": cfg.no_show_grace_mins,
        "earlyCheckinWindowMins": cfg.early_checkin_window_mins,
        "cancelCutoffMins": cfg.cancel_cutoff_mins,
        "crossBranchTravelBufferMins": cfg.cross_branch_travel_buffer_mins,
    }


@router.post("/branches/{branch_id}/close")
def close_branch(
    branch_id: str,
    req: BranchCloseRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    return BranchService(db).close_branch(branch_id, req, actor_id=admin.id, notifier=notifier)


# --- Patients ---
@router.post("/patients", status_code=status.HTTP_201_CREATED)
def create_patient(
    req: PatientCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(ADMIN_RECEPTIONIST_LIST)),
):
    p = PatientService(db).register_patient(req, actor_id=staff.id)
    return {"patientId": p.id, "fullName": p.full_name, "phone": p.phone, "email": p.email}


@router.get("/patients")
def search_patients(
    query: str = Query(default=""),
    db: Session = Depends(get_db),
    _staff: User = Depends(require_roles(STAFF_LIST)),
):
    matches = PatientService(db).search_patients(query)
    out: list[dict] = []
    idx = 0
    while idx < len(matches):
        p = matches[idx]
        out.append(
            {
                "patientId": p.id,
                "fullName": p.full_name,
                "age": p.age,
                "phone": p.phone,
                "email": p.email,
            }
        )
        idx = idx + 1
    return out


@router.get("/patients/{patient_id}")
def get_patient(
    patient_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role == ROLE_PATIENT:
        own = PatientRepository(db).get_by_user_id(user.id)
        if own is None or own.id != patient_id:
            raise ForbiddenError("Patients can only view their own profile", "FORBIDDEN")
    p = PatientService(db).get_patient(patient_id)
    return {
        "patientId": p.id,
        "fullName": p.full_name,
        "age": p.age,
        "phone": p.phone,
        "email": p.email,
        "allowNonessentialNotifications": p.allow_nonessential_notifications,
    }


@router.put("/patients/{patient_id}")
def update_patient(
    patient_id: str,
    req: PatientUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role == "PATIENT":
        own = PatientRepository(db).get_by_user_id(user.id)
        if own is None or own.id != patient_id:
            raise ForbiddenError("Patients can only update their own profile", "FORBIDDEN")
    p = PatientService(db).update_patient(patient_id, req, actor_id=user.id)
    return {
        "patientId": p.id,
        "fullName": p.full_name,
        "phone": p.phone,
        "email": p.email,
        "allowNonessentialNotifications": p.allow_nonessential_notifications,
    }


@router.get("/patients/{patient_id}/history")
def get_patient_history(
    patient_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role == "PATIENT":
        own = PatientRepository(db).get_by_user_id(user.id)
        if own is None or own.id != patient_id:
            raise ForbiddenError("Patients can only view their own history", "FORBIDDEN")
    include_notes = user.role in (ROLE_PATIENT, ROLE_DOCTOR)
    viewer_doctor_id: str | None = None
    if user.role == ROLE_DOCTOR:
        doc = DoctorRepository(db).get_by_user_id(user.id)
        viewer_doctor_id = doc.id if doc is not None else "__none__"
    return PatientService(db).get_history(
        patient_id,
        include_clinical_notes=include_notes,
        viewer_doctor_id=viewer_doctor_id,
    )


# --- Doctors ---
@router.post("/doctors", status_code=status.HTTP_201_CREATED)
def register_doctor(
    req: DoctorCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
):
    return DoctorService(db).register_doctor(req, actor_id=admin.id)


@router.get("/doctors")
def list_doctors(
    specialization: str | None = None,
    available: bool = False,
    branch_id: str | None = Query(default=None, alias="branchId"),
    include_inactive: bool = Query(default=False, alias="includeInactive"),
    db: Session = Depends(get_db),
    actor: User | None = Depends(get_optional_user),
):
    allow_inactive = include_inactive and actor is not None and actor.role == "ADMIN"
    docs = DoctorService(db).list_doctors(
        specialization=specialization,
        available_only=available,
        branch_id=branch_id,
        include_inactive=allow_inactive,
    )
    out: list[dict] = []
    idx = 0
    while idx < len(docs):
        d = docs[idx]
        out.append(
            {
                "doctorId": d.id,
                "fullName": d.full_name,
                "specialization": d.specialization,
                "consultationDurationMins": d.consultation_duration_mins,
                "availabilityStatus": d.availability_status,
                "isActive": d.is_active,
            }
        )
        idx = idx + 1
    return out


@router.get("/doctors/{doctor_id}/schedules")
def list_doctor_schedules(
    doctor_id: str,
    branch_id: str | None = Query(default=None, alias="branchId"),
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(DOCTOR_ADMIN_LIST)),
):
    _authorize_doctor_self_or_admin(db, doctor_id, staff)
    rows = DoctorService(db).list_schedules(doctor_id, branch_id=branch_id)
    out: list[dict] = []
    idx = 0
    while idx < len(rows):
        s = rows[idx]
        out.append(
            {
                "scheduleId": s.id,
                "doctorId": s.doctor_id,
                "branchId": s.branch_id,
                "dayOfWeek": s.day_of_week,
                "startTime": s.start_time,
                "endTime": s.end_time,
                "isWorkingDay": s.is_working_day,
            }
        )
        idx = idx + 1
    return out


@router.post("/doctors/{doctor_id}/schedules", status_code=status.HTTP_201_CREATED)
def add_doctor_schedule(
    doctor_id: str,
    req: DoctorScheduleCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(DOCTOR_ADMIN_LIST)),
):
    _authorize_doctor_self_or_admin(db, doctor_id, staff)
    s = DoctorService(db).add_schedule(doctor_id, req, actor_id=staff.id)
    return {
        "scheduleId": s.id,
        "doctorId": s.doctor_id,
        "branchId": s.branch_id,
        "dayOfWeek": s.day_of_week,
        "startTime": s.start_time,
        "endTime": s.end_time,
    }


@router.get("/doctors/{doctor_id}/schedule-overrides")
def list_doctor_schedule_overrides(
    doctor_id: str,
    branch_id: str | None = Query(default=None, alias="branchId"),
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(DOCTOR_ADMIN_LIST)),
):
    _authorize_doctor_self_or_admin(db, doctor_id, staff)
    rows = DoctorService(db).list_schedule_overrides(doctor_id, branch_id=branch_id)
    out: list[dict] = []
    idx = 0
    while idx < len(rows):
        ov = rows[idx]
        out.append(
            {
                "overrideId": ov.id,
                "doctorId": ov.doctor_id,
                "branchId": ov.branch_id,
                "overrideDate": ov.override_date,
                "startTime": ov.start_time,
                "endTime": ov.end_time,
                "isWorkingDay": ov.is_working_day,
                "reason": ov.reason,
            }
        )
        idx = idx + 1
    return out


@router.post("/doctors/{doctor_id}/schedule-overrides", status_code=status.HTTP_201_CREATED)
def upsert_doctor_schedule_override(
    doctor_id: str,
    req: DoctorScheduleOverrideCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(DOCTOR_ADMIN_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    _authorize_doctor_self_or_admin(db, doctor_id, staff)
    return DoctorService(db, notifier=notifier).upsert_schedule_override(
        doctor_id, req, actor_id=staff.id
    )


@router.delete("/doctors/{doctor_id}/schedule-overrides/{override_id}")
def delete_doctor_schedule_override(
    doctor_id: str,
    override_id: str,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(DOCTOR_ADMIN_LIST)),
):
    _authorize_doctor_self_or_admin(db, doctor_id, staff)
    return DoctorService(db).delete_schedule_override(doctor_id, override_id, actor_id=staff.id)


@router.post("/doctors/{doctor_id}/breaks", status_code=status.HTTP_201_CREATED)
def add_doctor_break(
    doctor_id: str,
    req: DoctorBreakCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(DOCTOR_ADMIN_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    _authorize_doctor_self_or_admin(db, doctor_id, staff)
    return DoctorService(db, notifier=notifier).add_leave_break(doctor_id, req, actor_id=staff.id)


@router.patch("/doctors/{doctor_id}/availability")
def update_doctor_availability(
    doctor_id: str,
    req: DoctorAvailabilityUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(DOCTOR_ADMIN_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    _authorize_doctor_self_or_admin(db, doctor_id, staff)
    return DoctorService(db, notifier=notifier).update_availability(doctor_id, req, actor_id=staff.id)


@router.delete("/doctors/{doctor_id}")
def deactivate_doctor(
    doctor_id: str,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    return DoctorService(db, notifier=notifier).deactivate_doctor(doctor_id, actor_id=admin.id)


@router.patch("/doctors/{doctor_id}/reactivate")
def reactivate_doctor(
    doctor_id: str,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
):
    return DoctorService(db).reactivate_doctor(doctor_id, actor_id=admin.id)


@router.get("/doctors/{doctor_id}/slots")
def get_doctor_slots(
    doctor_id: str,
    branch_id: str = Query(alias="branchId"),
    date: str = Query(),
    for_emergency: bool = Query(default=False, alias="forEmergency"),
    db: Session = Depends(get_db),
):
    lead_mins = 0 if for_emergency else MIN_BOOKING_LEAD_TIME_MINS
    slots, reason = DoctorService(db).get_available_slots_with_reason(
        doctor_id, branch_id, date, min_lead_mins=lead_mins
    )
    return {
        "doctorId": doctor_id,
        "branchId": branch_id,
        "date": date,
        "availableSlots": slots,
        "reason": reason,
    }
