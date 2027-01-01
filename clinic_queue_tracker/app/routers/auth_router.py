"""Authentication & profile endpoints."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, get_notification_service, get_optional_user, require_roles
from app.interfaces.notification_interface import INotificationService
from app.models.domain_models import User
from app.repositories.clinic_repositories import DoctorRepository, PatientRepository, UserRepository
from app.schemas.api_schemas import LoginRequest, RegisterRequest, TokenResponse, UserProfileUpdate
from app.services.audit_service import AuditLogService
from app.services.auth_service import AuthService
from app.services.branch_patient_doctor_service import DoctorService
from app.utils.constants import ADMIN_ONLY_LIST, ROLE_ADMIN, ROLE_DOCTOR, STAFF_LIST
from app.utils.exceptions import BadRequestError, NotFoundError

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register_user(
    req: RegisterRequest,
    db: Session = Depends(get_db),
    actor: User | None = Depends(get_optional_user),
):
    return AuthService(db).register(req, actor=actor)


@router.post("/login", response_model=TokenResponse)
def login_user(req: LoginRequest, db: Session = Depends(get_db)):
    return AuthService(db).login(req)


@router.get("/me")
def get_my_profile(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    patient = PatientRepository(db).get_by_user_id(user.id) if user.role == "PATIENT" else None
    doctor = DoctorRepository(db).get_by_user_id(user.id) if user.role == "DOCTOR" else None
    return {
        "userId": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "homeBranchId": user.home_branch_id,
        "isActive": user.is_active,
        "patientId": patient.id if patient is not None else None,
        "doctorId": doctor.id if doctor is not None else None,
    }


@router.put("/me")
def update_my_profile(
    req: UserProfileUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    updated = AuthService(db).update_profile(user, req)
    return {
        "userId": updated.id,
        "name": updated.name,
        "homeBranchId": updated.home_branch_id,
    }


@router.get("/clinical-confirmers")
def list_clinical_confirmers(
    _staff: User = Depends(require_roles(STAFF_LIST)),
    db: Session = Depends(get_db),
):
    """Return active DOCTOR and ADMIN names so staff can select a confirmer without pasting IDs."""
    repo = UserRepository(db)
    combined = repo.list_by_role(ROLE_DOCTOR) + repo.list_by_role(ROLE_ADMIN)
    out: list[dict] = []
    idx = 0
    while idx < len(combined):
        u = combined[idx]
        if u.is_active:
            out.append({"userId": u.id, "name": u.name, "role": u.role})
        idx = idx + 1
    return out


@router.get("/users")
def list_users_by_role(
    role: str = Query(default="RECEPTIONIST"),
    _admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
    db: Session = Depends(get_db),
):
    rows = UserRepository(db).list_by_role(role)
    out: list[dict] = []
    idx = 0
    while idx < len(rows):
        u = rows[idx]
        out.append(
            {
                "userId": u.id,
                "name": u.name,
                "email": u.email,
                "role": u.role,
                "homeBranchId": u.home_branch_id,
                "isActive": u.is_active,
            }
        )
        idx = idx + 1
    return out


@router.delete("/users/{user_id}")
def deactivate_user(
    user_id: str,
    admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
    db: Session = Depends(get_db),
    notifier: INotificationService = Depends(get_notification_service),
):
    if user_id == admin.id:
        raise BadRequestError("Admin cannot deactivate their own account", "CANNOT_DEACTIVATE_SELF")
    repo = UserRepository(db)
    target = repo.get_by_id(user_id)
    if target is None:
        raise NotFoundError("User not found", "USER_NOT_FOUND")
    if target.role == ROLE_DOCTOR:
        doc = DoctorRepository(db).get_by_user_id(target.id)
        if doc is not None:
            DoctorService(db, notifier=notifier).deactivate_doctor(doc.id, actor_id=admin.id)
            return {"userId": target.id, "isActive": False}
    target.is_active = False
    AuditLogService(db).record(
        admin.id,
        "USER_DEACTIVATED",
        "USER",
        target.id,
        previous_value={"isActive": True},
        new_value={"isActive": False},
    )
    db.commit()
    return {"userId": target.id, "isActive": False}


@router.patch("/users/{user_id}/reactivate")
def reactivate_user(
    user_id: str,
    admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
    db: Session = Depends(get_db),
):
    repo = UserRepository(db)
    target = repo.get_by_id(user_id)
    if target is None:
        raise NotFoundError("User not found", "USER_NOT_FOUND")
    if target.role == ROLE_DOCTOR:
        doc = DoctorRepository(db).get_by_user_id(target.id)
        if doc is not None:
            DoctorService(db).reactivate_doctor(doc.id, actor_id=admin.id)
            return {"userId": target.id, "isActive": True}
    target.is_active = True
    AuditLogService(db).record(
        admin.id,
        "USER_REACTIVATED",
        "USER",
        target.id,
        previous_value={"isActive": False},
        new_value={"isActive": True},
    )
    db.commit()
    return {"userId": target.id, "isActive": True}
