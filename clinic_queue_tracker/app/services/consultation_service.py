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
    QueueRepository,
)
from app.schemas.api_schemas import (
    ConsultationCompleteRequest,
    ConsultationCorrectRequest,
    ConsultationDelayRequest,
)
from app.services.audit_service import AuditLogService
from app.services.waiting_time_service import WaitingTimeService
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
        self.queue_repo = QueueRepository(db)
        self.fu_repo = FollowUpRepository(db)
        self.wait_service = WaitingTimeService(db, notifier)
        self.audit = AuditLogService(db)

    def _now_naive(self) -> datetime:
        return clinic_now_naive()

    def start_next_consultation(self, doctor_id: str, branch_id: str, actor: User) -> dict:
        if actor.role not in ("DOCTOR", "ADMIN"):
            raise ForbiddenError("Only DOCTOR or ADMIN can start consultations", "FORBIDDEN")

        doc = self.doc_repo.get_by_id(doctor_id)
        if doc is None:
            raise NotFoundError("Doctor not found", "DOCTOR_NOT_FOUND")
        if actor.role == "DOCTOR" and doc.user_id != actor.id:
            raise ForbiddenError("Doctors can only start consultations in their own queue", "CROSS_DOCTOR_DENIED")

        active = self.cons_repo.get_active_for_doctor(doctor_id)
        if active is not None:
            raise ConflictError(
                "Doctor already has an active consultation in progress; complete it first",
                "ACTIVE_CONSULTATION_EXISTS",
            )

        waiting = self.queue_repo.get_waiting_for_doctor(branch_id, doctor_id)
        if len(waiting) == 0:
            raise ConflictError("No waiting patients in queue", "EMPTY_QUEUE")

        next_entry = waiting[0]
        next_entry.queue_status = "IN_CONSULTATION"
        next_entry.queue_position = 0

        appt = self.appt_repo.get_by_id(next_entry.appointment_id)
        if appt is not None:
            appt.status = "IN_CONSULTATION"

        doc.availability_status = "BUSY"
        now = self._now_naive()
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

        # Re-number remaining waiting patients and recalculate wait times
        remaining = self.queue_repo.get_waiting_for_doctor(branch_id, doctor_id)
        prev_positions: dict[str, int] = {}
        p_idx = 0
        while p_idx < len(remaining):
            prev_positions[remaining[p_idx].id] = remaining[p_idx].queue_position
            p_idx = p_idx + 1
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(remaining)
        self.wait_service.recalculate_doctor_queue(
            branch_id, doctor_id, reference_time=now, previous_positions=prev_positions
        )

        # Retrieve previous consultation history & linked follow-up context for the doctor
        past_consultations = self.cons_repo.list_by_patient(next_entry.patient_id)
        history_summary: list[dict] = []
        idx = 0
        while idx < len(past_consultations):
            pc = past_consultations[idx]
            if pc.id != cons.id and pc.status == "COMPLETED":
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

        linked_follow_up = None
        if appt is not None and appt.follow_up_id is not None:
            fu = self.fu_repo.get_by_id(appt.follow_up_id)
            if fu is not None:
                linked_follow_up = {
                    "followUpId": fu.id,
                    "originalConsultationId": fu.original_consultation_id,
                    "recommendedDate": fu.recommended_date,
                    "notes": fu.notes,
                    "isOutsideRecommendedWindow": appt.is_outside_recommended_window,
                }

        self.audit.record(actor.id, "CONSULTATION_STARTED", "CONSULTATION", cons.id, new_value=cons.patient_id)
        self.db.commit()
        return {
            "consultationId": cons.id,
            "appointmentId": cons.appointment_id,
            "patientId": cons.patient_id,
            "doctorId": cons.doctor_id,
            "branchId": cons.branch_id,
            "status": cons.status,
            "linkedFollowUpContext": linked_follow_up,
            "previousConsultations": history_summary,
        }

    def record_delay(
        self, consultation_id: str, req: ConsultationDelayRequest, actor: User
    ) -> dict:
        if actor.role not in ("DOCTOR", "RECEPTIONIST", "ADMIN"):
            raise ForbiddenError("Unauthorized to record consultation delay", "FORBIDDEN")

        cons = self.cons_repo.get_by_id(consultation_id)
        if cons is None:
            raise NotFoundError("Consultation not found", "CONSULTATION_NOT_FOUND")
        if cons.status not in ("IN_PROGRESS", "DELAYED"):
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
        if actor.role not in ("DOCTOR", "ADMIN"):
            raise ForbiddenError("Only DOCTOR or ADMIN can complete consultations", "FORBIDDEN")

        cons = self.cons_repo.get_by_id(consultation_id)
        if cons is None:
            raise NotFoundError("Consultation not found", "CONSULTATION_NOT_FOUND")

        doc = self.doc_repo.get_by_id(cons.doctor_id)
        if actor.role == "DOCTOR" and doc is not None and doc.user_id != actor.id:
            raise ForbiddenError("Doctors can only complete their own consultations", "CROSS_DOCTOR_DENIED")
        if cons.status == "COMPLETED":
            raise ConflictError("Consultation is already completed", "ALREADY_COMPLETED")

        now = self._now_naive()
        if req.actual_duration_mins is not None:
            actual_mins = req.actual_duration_mins
        else:
            elapsed_mins = int((now - cons.started_at).total_seconds() // 60)
            actual_mins = elapsed_mins if elapsed_mins >= 1 else 1

        cons.ended_at = now
        cons.actual_duration_mins = actual_mins
        cons.outcome_notes = req.outcome_notes
        cons.status = "COMPLETED"

        appt = self.appt_repo.get_by_id(cons.appointment_id)
        if appt is not None:
            appt.status = "COMPLETED"
            # Rule #15: Follow-up recommendation becomes COMPLETED ONLY when linked consultation completes
            if appt.follow_up_id is not None:
                fu = self.fu_repo.get_by_id(appt.follow_up_id)
                if fu is not None:
                    fu.status = "COMPLETED"
                    fu.actual_visit_date = now.strftime("%Y-%m-%d")

        q_entry = self.queue_repo.get_by_appointment(cons.appointment_id)
        if q_entry is not None:
            q_entry.queue_status = "COMPLETED"

        if doc is not None:
            doc.availability_status = "AVAILABLE"

        self.wait_service.recalculate_doctor_queue(cons.branch_id, cons.doctor_id, reference_time=now)
        remaining = self.queue_repo.get_waiting_for_doctor(cons.branch_id, cons.doctor_id)
        if len(remaining) > 0:
            next_up = remaining[0]
            self.notifier.send(
                NotificationPayload(
                    notification_type="CONSULTATION_TURN_APPROACHING",
                    patient_id=next_up.patient_id,
                    message="You are next in line! Please proceed toward the consultation room.",
                    is_essential=True,
                )
            )

        self.audit.record(actor.id, "CONSULTATION_COMPLETED", "CONSULTATION", cons.id)
        self.db.commit()
        return {
            "consultationId": cons.id,
            "appointmentId": cons.appointment_id,
            "status": cons.status,
            "actualDurationMins": cons.actual_duration_mins,
            "outcomeNotes": cons.outcome_notes,
        }

    def correct_consultation(
        self, consultation_id: str, req: ConsultationCorrectRequest, actor: User
    ) -> Consultation:
        if actor.role not in ("DOCTOR", "ADMIN"):
            raise ForbiddenError("Only DOCTOR or ADMIN can correct consultation records", "FORBIDDEN")

        cons = self.cons_repo.get_by_id(consultation_id)
        if cons is None:
            raise NotFoundError("Consultation not found", "CONSULTATION_NOT_FOUND")
        doc = self.doc_repo.get_by_id(cons.doctor_id)
        if actor.role == "DOCTOR" and (doc is None or doc.user_id != actor.id):
            raise ForbiddenError(
                "Doctors can only correct their own consultation records", "CROSS_DOCTOR_DENIED"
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
