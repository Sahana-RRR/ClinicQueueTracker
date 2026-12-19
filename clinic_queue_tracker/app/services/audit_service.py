"""Immutable audit logging service."""

import json
from sqlalchemy.orm import Session

from app.models.domain_models import AuditLog
from app.repositories.clinic_repositories import AuditLogRepository


class AuditLogService:
    """Records immutable audit events across appointments, queues, consultations, and follow-ups."""

    def __init__(self, db: Session) -> None:
        self.repo = AuditLogRepository(db)

    def record(
        self,
        actor_user_id: str | None,
        action: str,
        entity_type: str,
        entity_id: str,
        previous_value: dict | str | None = None,
        new_value: dict | str | None = None,
        reason: str | None = None,
    ) -> AuditLog:
        prev_str = json.dumps(previous_value) if isinstance(previous_value, dict) else previous_value
        new_str = json.dumps(new_value) if isinstance(new_value, dict) else new_value
        entry = AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            previous_value=prev_str,
            new_value=new_str,
            reason=reason,
        )
        return self.repo.create(entry)

    def list_recent(self, entity_type: str | None = None, limit: int = 50) -> list[AuditLog]:
        return self.repo.list_recent(entity_type=entity_type, limit=limit)
