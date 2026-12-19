"""Follow-Up Recommendation lifecycle service (kept cleanly separate from Appointment)."""

from datetime import datetime, timedelta
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.models.domain_models import FollowUpRecommendation
from app.repositories.clinic_repositories import (
    BranchRepository,
    ConsultationRepository,
    DoctorRepository,
    FollowUpRepository,
    PatientRepository,
)
from app.schemas.api_schemas import FollowUpCreate, FollowUpStatusUpdate
from app.services.audit_service import AuditLogService
from app.utils.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError


class FollowUpService:
    """Manages follow-up recommendations independently of booked appointments."""

    def __init__(self, db: Session, notifier: INotificationService) -> None:
        self.db = db
        self.notifier = notifier
        self.fu_repo = FollowUpRepository(db)
        self.cons_repo = ConsultationRepository(db)
        self.patient_repo = PatientRepository(db)
        self.doc_repo = DoctorRepository(db)
        self.branch_repo = BranchRepository(db)
        self.audit = AuditLogService(db)

    def recommend_follow_up(
        self, consultation_id: str, req: FollowUpCreate, actor_id: str, actor_role: str
    ) -> FollowUpRecommendation:
        if actor_role not in ("DOCTOR", "ADMIN"):
            raise ForbiddenError("Only DOCTOR or ADMIN can recommend a follow-up", "FORBIDDEN")

        cons = self.cons_repo.get_by_id(consultation_id)
        if cons is None:
            raise NotFoundError("Original consultation not found", "CONSULTATION_NOT_FOUND")
        if cons.status != "COMPLETED":
            raise BadRequestError(
                "Follow-up can only be recommended for a COMPLETED consultation",
                "CONSULTATION_NOT_COMPLETED",
            )

        target_branch = req.preferred_branch_id if req.preferred_branch_id is not None else cons.branch_id
        cfg = self.branch_repo.get_settings(target_branch)
        validity_days = cfg.follow_up_validity_days if cfg is not None else 90

        rec_dt = datetime.strptime(req.recommended_date, "%Y-%m-%d").date()
        valid_until = (rec_dt + timedelta(days=validity_days)).strftime("%Y-%m-%d")

        rec = FollowUpRecommendation(
            original_consultation_id=cons.id,
            patient_id=cons.patient_id,
            recommended_doctor_id=cons.doctor_id,
            preferred_branch_id=target_branch,
            recommended_date=req.recommended_date,
            valid_until_date=valid_until,
            notes=req.notes,
            status="RECOMMENDED",
        )
        self.fu_repo.create(rec)
        self.audit.record(
            actor_id,
            "FOLLOW_UP_RECOMMENDED",
            "FOLLOW_UP",
            rec.id,
            new_value={"recommendedDate": rec.recommended_date, "consultationId": cons.id},
        )
        self.notifier.send(
            NotificationPayload(
                notification_type="FOLLOW_UP_RECOMMENDED",
                patient_id=cons.patient_id,
                message=f"Follow-up recommended on {req.recommended_date}. Notes: {req.notes}",
                is_essential=False,
            )
        )
        self.db.commit()
        return rec

    def list_patient_follow_ups(self, patient_id: str, status: str | None = None) -> list[FollowUpRecommendation]:
        if self.patient_repo.get_by_id(patient_id) is None:
            raise NotFoundError("Patient not found", "PATIENT_NOT_FOUND")
        return self.fu_repo.list_by_patient(patient_id, status=status)

    def mark_status(
        self, follow_up_id: str, req: FollowUpStatusUpdate, actor_id: str, actor_role: str
    ) -> FollowUpRecommendation:
        if actor_role not in ("DOCTOR", "ADMIN"):
            raise ForbiddenError("Only DOCTOR or ADMIN can close a follow-up recommendation", "FORBIDDEN")

        rec = self.fu_repo.get_by_id(follow_up_id)
        if rec is None:
            raise NotFoundError("Follow-up recommendation not found", "FOLLOW_UP_NOT_FOUND")
        if rec.status == "COMPLETED":
            raise ConflictError("Completed follow-up cannot be modified", "FOLLOW_UP_COMPLETED")

        prev = rec.status
        rec.status = req.status
        self.audit.record(
            actor_id,
            "FOLLOW_UP_STATUS_UPDATED",
            "FOLLOW_UP",
            rec.id,
            previous_value=prev,
            new_value=req.status,
            reason=req.reason,
        )
        self.db.commit()
        self.db.refresh(rec)
        return rec
