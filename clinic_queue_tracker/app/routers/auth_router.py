"""Authentication & profile endpoints."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, get_optional_user, require_roles
from app.models.domain_models import User
from app.repositories.clinic_repositories import DoctorRepository, PatientRepository, UserRepository
from app.schemas.api_schemas import LoginRequest, RegisterRequest, TokenResponse, UserProfileUpdate
from app.services.auth_service import AuthService
from app.utils.constants import ADMIN_ONLY_LIST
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
):
    if user_id == admin.id:
        raise BadRequestError("Admin cannot deactivate their own account", "CANNOT_DEACTIVATE_SELF")
    repo = UserRepository(db)
    target = repo.get_by_id(user_id)
    if target is None:
        raise NotFoundError("User not found", "USER_NOT_FOUND")
    target.is_active = False
    db.commit()
    return {"userId": target.id, "isActive": False}
