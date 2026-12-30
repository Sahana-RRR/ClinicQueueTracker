"""Authentication and RBAC user management service."""

from sqlalchemy.orm import Session

from app.config import settings
from app.models.domain_models import Patient, User
from app.repositories.clinic_repositories import PatientRepository, UserRepository
from app.schemas.api_schemas import LoginRequest, RegisterRequest, UserProfileUpdate
from app.services.audit_service import AuditLogService
from app.utils.constants import ROLE_ADMIN, ROLE_PATIENT
from app.utils.custom_algorithms import custom_trim, normalize_email
from app.utils.exceptions import BadRequestError, ConflictError, ForbiddenError, UnauthorizedError
from app.utils.security import create_access_token, hash_password, verify_password


class AuthService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.user_repo = UserRepository(db)
        self.patient_repo = PatientRepository(db)
        self.audit = AuditLogService(db)

    def register(self, req: RegisterRequest, actor: User | None = None) -> dict:
        if req.role != ROLE_PATIENT and (actor is None or actor.role != ROLE_ADMIN):
            raise ForbiddenError("Only ADMIN can register staff accounts", "ROLE_ESCALATION_DENIED")

        clean_email = normalize_email(str(req.email))
        if self.user_repo.get_by_email(clean_email) is not None:
            raise ConflictError("Email is already registered", "EMAIL_EXISTS")

        existing_walkin = None
        if req.role == ROLE_PATIENT:
            existing_walkin = self._validate_patient_registration(req)

        user = User(
            home_branch_id=req.home_branch_id,
            name=custom_trim(req.name),
            email=clean_email,
            password_hash=hash_password(req.password),
            role=req.role,
            is_active=True,
        )
        self.user_repo.create(user)

        patient_id = None
        if req.role == ROLE_PATIENT and req.phone is not None and req.age is not None:
            patient_id = self._link_or_create_patient_profile(
                user, clean_email, req.phone, req.age, existing_walkin
            )

        self.audit.record(
            actor_user_id=actor.id if actor is not None else user.id,
            action="USER_REGISTERED",
            entity_type="USER",
            entity_id=user.id,
            new_value={"role": user.role, "email": user.email},
        )
        self.db.commit()
        return {
            "userId": user.id,
            "patientId": patient_id,
            "role": user.role,
            "message": "User registered successfully",
        }

    def _validate_patient_registration(self, req: RegisterRequest) -> Patient | None:
        if req.phone is None or req.age is None:
            raise BadRequestError("Phone and age are required for patient registration", "MISSING_PATIENT_FIELDS")
        existing_phone = self.patient_repo.get_by_phone(req.phone)
        if existing_phone is not None and existing_phone.user_id is not None:
            raise ConflictError("Phone number already registered to another patient", "DUPLICATE_PATIENT")
        return existing_phone

    def _link_or_create_patient_profile(
        self,
        user: User,
        clean_email: str,
        phone: str,
        age: int,
        existing_walkin: Patient | None,
    ) -> str:
        if existing_walkin is not None and existing_walkin.user_id is None:
            existing_walkin.user_id = user.id
            existing_walkin.email = clean_email
            return existing_walkin.id
        patient = Patient(
            user_id=user.id,
            full_name=user.name,
            age=age,
            phone=phone,
            email=clean_email,
        )
        self.patient_repo.create(patient)
        return patient.id

    def login(self, req: LoginRequest) -> dict:
        clean_email = normalize_email(str(req.email))
        user = self.user_repo.get_by_email(clean_email)
        if user is None or not verify_password(req.password, user.password_hash):
            raise UnauthorizedError("Invalid email or password", "INVALID_CREDENTIALS")
        if not user.is_active:
            raise UnauthorizedError("User account is deactivated", "ACCOUNT_INACTIVE")

        token = create_access_token(user.id, user.role)
        return {
            "token": token,
            "role": user.role,
            "userId": user.id,
            "expiresInSeconds": settings.jwt_expire_minutes * 60,
        }

    def update_profile(self, user: User, req: UserProfileUpdate) -> User:
        if req.name is not None:
            user.name = custom_trim(req.name)
        if req.home_branch_id is not None:
            user.home_branch_id = req.home_branch_id
        self.db.commit()
        self.db.refresh(user)
        return user
