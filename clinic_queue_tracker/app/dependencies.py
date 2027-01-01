"""FastAPI dependencies for authentication, RBAC, and Dependency Inversion."""

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.interfaces.notification_interface import INotificationService
from app.models.domain_models import User
from app.repositories.clinic_repositories import UserRepository
from app.services.notification_service import (
    CompositeNotificationService,
    ConsoleNotificationService,
    EmailNotificationService,
)
from app.utils.custom_algorithms import list_contains
from app.utils.exceptions import ForbiddenError, UnauthorizedError
from app.utils.security import decode_access_token

bearer_scheme = HTTPBearer(auto_error=False)


def get_notification_service(db: Session = Depends(get_db)) -> INotificationService:
    """Send exactly one notification per event (real SMTP when enabled, else Console)."""
    active_channel: INotificationService = (
        EmailNotificationService(db)
        if settings.smtp_enabled
        else ConsoleNotificationService(db)
    )
    return CompositeNotificationService(db=db, channels=[active_channel])


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or credentials.credentials == "":
        raise UnauthorizedError("Missing bearer token", "MISSING_TOKEN")
    payload = decode_access_token(credentials.credentials)
    user_id = payload.get("sub")
    if user_id is None:
        raise UnauthorizedError("Invalid token subject", "INVALID_TOKEN")
    user = UserRepository(db).get_by_id(user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("Account is inactive or not found", "ACCOUNT_INACTIVE")
    return user


def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User | None:
    if credentials is None or credentials.credentials == "":
        return None
    return get_current_user(credentials, db)


def require_roles(allowed_roles: list[str]):
    """RBAC guard factory enforcing role membership."""

    def _checker(user: User = Depends(get_current_user)) -> User:
        if not list_contains(allowed_roles, user.role):
            raise ForbiddenError(
                f"Role '{user.role}' is not authorized for this operation",
                "INSUFFICIENT_ROLE",
            )
        return user

    return _checker
