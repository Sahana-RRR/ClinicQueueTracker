"""Consultation management service handling start, delays, completion, and audited corrections."""

from datetime import datetime
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.models.domain_models import Consultation, User
from app.repositories.clinic_repositories import (
    AppointmentRepository,
    ConsultationRepository,
    DoctorRepository,
    FollowUpRepository,
    PatientRepository,
    QueueRepository,
)
from app.schemas.api_schemas import (
    ConsultationCompleteRequest,
    ConsultationCorrectRequest,
    ConsultationDelayRequest,
)
from app.services.audit_service import AuditLogService
from app.services.clinic_helpers import snapshot_queue_positions
from app.services.waiting_time_service import WaitingTimeService
from app.utils.constants import ACTIVE_CONSULTATION_STATUSES, DOCTOR_ADMIN_ROLES, STAFF_ROLES
from app.utils.custom_algorithms import CustomPriorityQueue
from app.utils.exceptions import ConflictError, ForbiddenError, NotFoundError, UnprocessableError
from app.utils.time_utils import clinic_now_naive


class ConsultationService:
    def __init__(self, db: Session, notifier: INotificationService) -> None:
        self.db = db
        self.notifier = notifier
        self.cons_repo = ConsultationRepository(db)
        self.appt_repo = AppointmentRepository(db)
        self.doc_repo = DoctorRepository(db)
        self.patient_repo = PatientRepository(db)
        self.queue_repo = QueueRepository(db)
        self.fu_repo = FollowUpRepository(db)
        self.wait_service = WaitingTimeService(db, notifier)
        self.audit = AuditLogService(db)

    def _now_naive(self) -> datetime:
        return clinic_now_naive()

    def _require_doctor_or_admin(self, actor: User, action: str) -> None:
        if actor.role not in DOCTOR_ADMIN_ROLES:
            raise ForbiddenError(f"Only DOCTOR or ADMIN can {action}", "FORBIDDEN")

    def _ensure_own_doctor_record(self, actor: User, doc, message: str) -> None:
        if actor.role == "DOCTOR" and (doc is None or doc.user_id != actor.id):
            raise ForbiddenError(message, "CROSS_DOCTOR_DENIED")

    def start_next_consultation(self, doctor_id: str, branch_id: str, actor: User) -> dict:
        self._require_doctor_or_admin(actor, "start consultations")
        doc = self.doc_repo.get_by_id(doctor_id)
        if doc is None:
            raise NotFoundError("Doctor not found", "DOCTOR_NOT_FOUND")
        self._ensure_own_doctor_record(
            actor, doc, "Doctors can only start consultations in their own queue"
        )
        if self.cons_repo.get_active_for_doctor(doctor_id) is not None:
            raise ConflictError(
                "Doctor already has an active consultation in progress; complete it first",
                "ACTIVE_CONSULTATION_EXISTS",
            )

        waiting = self.queue_repo.get_waiting_for_doctor(branch_id, doctor_id)
        if len(waiting) == 0:
            raise ConflictError("No waiting patients in queue", "EMPTY_QUEUE")

        now = self._now_naive()
        next_entry = waiting[0]
        next_entry.queue_status = "IN_CONSULTATION"
        next_entry.queue_position = 0
        appt = self.appt_repo.get_by_id(next_entry.appointment_id)
        if appt is not None:
            appt.status = "IN_CONSULTATION"
        doc.availability_status = "BUSY"

        cons = Consultation(
            appointment_id=next_entry.appointment_id,
            doctor_id=doctor_id,
            patient_id=next_entry.patient_id,
            branch_id=branch_id,
            started_at=now,
            expected_duration_mins=next_entry.expected_duration_mins,
            status="IN_PROGRESS",
        )
        self.cons_repo.create(cons)
        self._renumber_remaining_queue(branch_id, doctor_id, now)

        history_summary = self._build_previous_consultation_summaries(next_entry.patient_id, cons.id)
        linked_follow_up = self._build_linked_follow_up_context(appt)
        self.audit.record(actor.id, "CONSULTATION_STARTED", "CONSULTATION", cons.id, new_value=cons.patient_id)
        self.db.commit()
        patient = self.patient_repo.get_by_id(cons.patient_id)
        return {
            "consultationId": cons.id,
            "appointmentId": cons.appointment_id,
            "patientId": cons.patient_id,
            "patientName": patient.full_name if patient is not None else "Unknown Patient",
            "patientAge": patient.age if patient is not None else None,
            "patientPhone": patient.phone if patient is not None else "",
            "doctorId": cons.doctor_id,
            "branchId": cons.branch_id,
            "status": cons.status,
            "linkedFollowUpContext": linked_follow_up,
            "previousConsultations": history_summary,
        }

    def _renumber_remaining_queue(self, branch_id: str, doctor_id: str, now: datetime) -> None:
        remaining = self.queue_repo.get_waiting_for_doctor(branch_id, doctor_id)
        prev_positions = snapshot_queue_positions(remaining)
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(remaining)
        self.wait_service.recalculate_doctor_queue(
            branch_id, doctor_id, reference_time=now, previous_positions=prev_positions
        )

    def _build_previous_consultation_summaries(
        self, patient_id: str, current_consultation_id: str
    ) -> list[dict]:
        past_consultations = self.cons_repo.list_by_patient(patient_id)
        history_summary: list[dict] = []
        idx = 0
        while idx < len(past_consultations):
            pc = past_consultations[idx]
            if pc.id != current_consultation_id and pc.status == "COMPLETED":
                history_summary.append(
                    {
                        "consultationId": pc.id,
                        "doctorId": pc.doctor_id,
                        "branchId": pc.branch_id,
                        "startedAt": pc.started_at.isoformat(),
                        "outcomeNotes": pc.outcome_notes,
                    }
                )
            idx = idx + 1
        return history_summary

    def _build_linked_follow_up_context(self, appt) -> dict | None:
        if appt is None or appt.follow_up_id is None:
            return None
        fu = self.fu_repo.get_by_id(appt.follow_up_id)
        if fu is None:
            return None
        return {
            "followUpId": fu.id,
            "originalConsultationId": fu.original_consultation_id,
            "recommendedDate": fu.recommended_date,
            "notes": fu.notes,
            "isOutsideRecommendedWindow": appt.is_outside_recommended_window,
        }

    def record_delay(
        self, consultation_id: str, req: ConsultationDelayRequest, actor: User
    ) -> dict:
        if actor.role not in STAFF_ROLES:
            raise ForbiddenError("Unauthorized to record consultation delay", "FORBIDDEN")

        cons = self.cons_repo.get_by_id(consultation_id)
        if cons is None:
            raise NotFoundError("Consultation not found", "CONSULTATION_NOT_FOUND")
        if cons.status not in ACTIVE_CONSULTATION_STATUSES:
            raise UnprocessableError("Can only record delay on an active consultation", "INVALID_STATE")

        cons.delay_mins = cons.delay_mins + req.extra_delay_mins
        cons.status = "DELAYED"
        deltas = self.wait_service.recalculate_doctor_queue(cons.branch_id, cons.doctor_id)

        self.audit.record(
            actor.id,
            "CONSULTATION_DELAY_RECORDED",
            "CONSULTATION",
            cons.id,
            new_value={"delayMins": cons.delay_mins},
            reason=req.reason,
        )
        self.db.commit()
        return {
            "consultationId": cons.id,
            "status": cons.status,
            "totalDelayMins": cons.delay_mins,
            "updatedQueue": deltas,
        }

    def complete_consultation(
        self, consultation_id: str, req: ConsultationCompleteRequest, actor: User
    ) -> dict:
        self._require_doctor_or_admin(actor, "complete consultations")
        cons = self.cons_repo.get_by_id(consultation_id)
        if cons is None:
            raise NotFoundError("Consultation not found", "CONSULTATION_NOT_FOUND")

        doc = self.doc_repo.get_by_id(cons.doctor_id)
        if actor.role == "DOCTOR" and doc is not None and doc.user_id != actor.id:
            raise ForbiddenError("Doctors can only complete their own consultations", "CROSS_DOCTOR_DENIED")
        if cons.status == "COMPLETED":
            raise ConflictError("Consultation is already completed", "ALREADY_COMPLETED")

        now = self._now_naive()
        cons.ended_at = now
        cons.actual_duration_mins = self._compute_actual_duration_mins(
            cons.started_at, now, req.actual_duration_mins
        )
        cons.outcome_notes = req.outcome_notes
        cons.status = "COMPLETED"

        self._complete_linked_appointment_and_follow_up(cons.appointment_id, now)
        q_entry = self.queue_repo.get_by_appointment(cons.appointment_id)
        if q_entry is not None:
            q_entry.queue_status = "COMPLETED"
        if doc is not None:
            doc.availability_status = "AVAILABLE"

        self.wait_service.recalculate_doctor_queue(cons.branch_id, cons.doctor_id, reference_time=now)
        self._notify_next_waiting_patient(cons.branch_id, cons.doctor_id)
        self.audit.record(actor.id, "CONSULTATION_COMPLETED", "CONSULTATION", cons.id)
        self.db.commit()
        return {
            "consultationId": cons.id,
            "appointmentId": cons.appointment_id,
            "status": cons.status,
            "actualDurationMins": cons.actual_duration_mins,
            "outcomeNotes": cons.outcome_notes,
        }

    def _compute_actual_duration_mins(
        self, started_at: datetime, ended_at: datetime, override_mins: int | None
    ) -> int:
        if override_mins is not None:
            return override_mins
        elapsed_mins = int((ended_at - started_at).total_seconds() // 60)
        return elapsed_mins if elapsed_mins >= 1 else 1

    def _complete_linked_appointment_and_follow_up(
        self, appointment_id: str, completed_at: datetime
    ) -> None:
        appt = self.appt_repo.get_by_id(appointment_id)
        if appt is None:
            return
        appt.status = "COMPLETED"
        # Follow-up recommendation becomes COMPLETED ONLY when linked consultation completes
        if appt.follow_up_id is not None:
            fu = self.fu_repo.get_by_id(appt.follow_up_id)
            if fu is not None:
                fu.status = "COMPLETED"
                fu.actual_visit_date = completed_at.strftime("%Y-%m-%d")

    def _notify_next_waiting_patient(self, branch_id: str, doctor_id: str) -> None:
        remaining = self.queue_repo.get_waiting_for_doctor(branch_id, doctor_id)
        if len(remaining) == 0:
            return
        self.notifier.send(
            NotificationPayload(
                notification_type="CONSULTATION_TURN_APPROACHING",
                patient_id=remaining[0].patient_id,
                message="You are next in line! Please proceed toward the consultation room.",
                is_essential=True,
            )
        )

    def correct_consultation(
        self, consultation_id: str, req: ConsultationCorrectRequest, actor: User
    ) -> Consultation:
        self._require_doctor_or_admin(actor, "correct consultation records")
        cons = self.cons_repo.get_by_id(consultation_id)
        if cons is None:
            raise NotFoundError("Consultation not found", "CONSULTATION_NOT_FOUND")
        doc = self.doc_repo.get_by_id(cons.doctor_id)
        self._ensure_own_doctor_record(
            actor, doc, "Doctors can only correct their own consultation records"
        )

        prev = {"outcomeNotes": cons.outcome_notes, "actualDurationMins": cons.actual_duration_mins}
        cons.outcome_notes = req.outcome_notes
        if req.actual_duration_mins is not None:
            cons.actual_duration_mins = req.actual_duration_mins
        cons.correction_count = cons.correction_count + 1

        self.audit.record(
            actor.id,
            "CONSULTATION_CORRECTED",
            "CONSULTATION",
            cons.id,
            previous_value=prev,
            new_value={"outcomeNotes": cons.outcome_notes, "actualDurationMins": cons.actual_duration_mins},
            reason=req.reason,
        )
        self.db.commit()
        self.db.refresh(cons)
        return cons
