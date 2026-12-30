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
from app.schemas.api_schemas import FollowUpCreate, FollowUpExtendRequest, FollowUpStatusUpdate
from app.services.audit_service import AuditLogService
from app.utils.constants import (
    CLOSED_FOLLOW_UP_STATUSES,
    DEFAULT_FOLLOW_UP_VALIDITY_DAYS,
    DOCTOR_ADMIN_ROLES,
)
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
        self._require_clinical_role(actor_role, "recommend a follow-up")
        cons = self._get_completed_consultation(consultation_id)

        target_branch = req.preferred_branch_id if req.preferred_branch_id is not None else cons.branch_id
        branch_obj = self.branch_repo.get_by_id(target_branch)
        if branch_obj is None:
            raise NotFoundError("Preferred branch not found", "BRANCH_NOT_FOUND")

        target_doctor_id, target_doctor_name = self._resolve_referral_doctor(
            cons.doctor_id, req, target_branch
        )
        valid_until = self._compute_valid_until_date(target_branch, req.recommended_date)

        rec = FollowUpRecommendation(
            original_consultation_id=cons.id,
            patient_id=cons.patient_id,
            recommended_doctor_id=target_doctor_id,
            preferred_branch_id=target_branch,
            recommended_date=req.recommended_date,
            valid_until_date=valid_until,
            notes=req.notes,
            status="RECOMMENDED",
        )
        self.fu_repo.create(rec)

        is_referral = target_doctor_id != cons.doctor_id or target_branch != cons.branch_id
        audit_action = "FOLLOW_UP_CROSS_BRANCH_REFERRAL" if is_referral else "FOLLOW_UP_RECOMMENDED"
        self.audit.record(
            actor_id,
            audit_action,
            "FOLLOW_UP",
            rec.id,
            new_value={
                "recommendedDate": rec.recommended_date,
                "consultationId": cons.id,
                "recommendedDoctorId": target_doctor_id,
                "preferredBranchId": target_branch,
                "isReferral": is_referral,
            },
        )
        self._notify_recommendation(
            cons.patient_id,
            req.recommended_date,
            req.notes,
            branch_obj.branch_name,
            target_doctor_name,
            is_referral,
        )
        self.db.commit()
        return rec

    def _require_clinical_role(self, actor_role: str, action: str) -> None:
        if actor_role not in DOCTOR_ADMIN_ROLES:
            raise ForbiddenError(f"Only DOCTOR or ADMIN can {action}", "FORBIDDEN")

    def _get_completed_consultation(self, consultation_id: str):
        cons = self.cons_repo.get_by_id(consultation_id)
        if cons is None:
            raise NotFoundError("Original consultation not found", "CONSULTATION_NOT_FOUND")
        if cons.status != "COMPLETED":
            raise BadRequestError(
                "Follow-up can only be recommended for a COMPLETED consultation",
                "CONSULTATION_NOT_COMPLETED",
            )
        return cons

    def _resolve_referral_doctor(
        self, default_doctor_id: str, req: FollowUpCreate, target_branch: str
    ) -> tuple[str, str]:
        if req.recommended_doctor_id is not None:
            target_doc = self.doc_repo.get_by_id(req.recommended_doctor_id)
            if target_doc is None or not target_doc.is_active:
                raise NotFoundError("Referred doctor not found or inactive", "DOCTOR_NOT_FOUND")
            return target_doc.id, target_doc.full_name
        if req.target_specialization is not None:
            specialists = self.doc_repo.list_doctors(
                specialization=req.target_specialization,
                available_only=False,
                branch_id=target_branch,
            )
            if len(specialists) == 0:
                raise ConflictError(
                    f"No active {req.target_specialization} specialist found at target branch",
                    "NO_SPECIALIST_AT_TARGET_BRANCH",
                )
            return specialists[0].id, specialists[0].full_name
        return default_doctor_id, ""

    def _compute_valid_until_date(self, branch_id: str, recommended_date: str) -> str:
        cfg = self.branch_repo.get_settings(branch_id)
        validity_days = cfg.follow_up_validity_days if cfg is not None else DEFAULT_FOLLOW_UP_VALIDITY_DAYS
        rec_dt = datetime.strptime(recommended_date, "%Y-%m-%d").date()
        return (rec_dt + timedelta(days=validity_days)).strftime("%Y-%m-%d")

    def _notify_recommendation(
        self,
        patient_id: str,
        recommended_date: str,
        notes: str,
        branch_name: str,
        doctor_name: str,
        is_referral: bool,
    ) -> None:
        message = f"Follow-up recommended on {recommended_date}. Notes: {notes}"
        if is_referral and doctor_name != "":
            message = (
                f"Internal referral follow-up recommended with {doctor_name} at "
                f"{branch_name} on {recommended_date}. Notes: {notes}"
            )
        self.notifier.send(
            NotificationPayload(
                notification_type="FOLLOW_UP_RECOMMENDED",
                patient_id=patient_id,
                message=message,
                is_essential=False,
            )
        )

    def list_patient_follow_ups(self, patient_id: str, status: str | None = None) -> list[FollowUpRecommendation]:
        if self.patient_repo.get_by_id(patient_id) is None:
            raise NotFoundError("Patient not found", "PATIENT_NOT_FOUND")
        return self.fu_repo.list_by_patient(patient_id, status=status)

    def mark_status(
        self, follow_up_id: str, req: FollowUpStatusUpdate, actor_id: str, actor_role: str
    ) -> FollowUpRecommendation:
        self._require_clinical_role(actor_role, "close a follow-up recommendation")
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

    def extend_validity(
        self, follow_up_id: str, req: FollowUpExtendRequest, actor_id: str, actor_role: str
    ) -> FollowUpRecommendation:
        self._require_clinical_role(actor_role, "extend follow-up validity")
        rec = self.fu_repo.get_by_id(follow_up_id)
        if rec is None:
            raise NotFoundError("Follow-up recommendation not found", "FOLLOW_UP_NOT_FOUND")
        if rec.status in CLOSED_FOLLOW_UP_STATUSES:
            raise ConflictError(
                f"Cannot extend follow-up in {rec.status} status", "FOLLOW_UP_CLOSED"
            )

        new_dt = datetime.strptime(req.new_valid_until_date, "%Y-%m-%d").date()
        current_dt = datetime.strptime(rec.valid_until_date, "%Y-%m-%d").date()
        if new_dt <= current_dt:
            raise BadRequestError(
                f"New validity date must be after current valid_until_date ({rec.valid_until_date})",
                "INVALID_VALIDITY_EXTENSION",
            )

        prev = rec.valid_until_date
        rec.valid_until_date = req.new_valid_until_date
        self.audit.record(
            actor_id,
            "FOLLOW_UP_VALIDITY_EXTENDED",
            "FOLLOW_UP",
            rec.id,
            previous_value=prev,
            new_value=req.new_valid_until_date,
            reason=req.reason,
        )
        self.notifier.send(
            NotificationPayload(
                notification_type="FOLLOW_UP_EXTENDED",
                patient_id=rec.patient_id,
                message=f"Your follow-up recommendation validity has been extended to {rec.valid_until_date}.",
                is_essential=False,
            )
        )
        self.db.commit()
        self.db.refresh(rec)
        return rec
