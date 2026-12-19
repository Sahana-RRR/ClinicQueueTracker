"""Authentication & profile endpoints."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, get_optional_user
from app.models.domain_models import User
from app.schemas.api_schemas import LoginRequest, RegisterRequest, TokenResponse, UserProfileUpdate
from app.services.auth_service import AuthService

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
def get_my_profile(user: User = Depends(get_current_user)):
    return {
        "userId": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "homeBranchId": user.home_branch_id,
        "isActive": user.is_active,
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
