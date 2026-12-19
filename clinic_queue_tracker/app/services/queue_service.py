"""Queue Management & Priority Queue Engine backed by CustomPriorityQueue."""

import uuid
from datetime import datetime, timezone
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.models.domain_models import (
    PRIORITY_RANKS,
    Appointment,
    Doctor,
    QueueEntry,
    User,
)
from app.repositories.clinic_repositories import (
    AppointmentRepository,
    BranchRepository,
    ConsultationRepository,
    DoctorRepository,
    PatientRepository,
    QueueRepository,
    UserRepository,
)
from app.schemas.api_schemas import (
    EmergencyQueueRequest,
    ManualReorderRequest,
    PriorityUpdateRequest,
    QueueLeaveRequest,
    WalkInRequest,
)
from app.services.audit_service import AuditLogService
from app.services.waiting_time_service import WaitingTimeService
from app.utils.custom_algorithms import CustomPriorityQueue
from app.utils.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError


class QueueManagementService:
    """Coordinates check-in queuing, walk-ins, emergencies, leave/rejoin, and manual reorders."""

    def __init__(self, db: Session, notifier: INotificationService) -> None:
        self.db = db
        self.notifier = notifier
        self.queue_repo = QueueRepository(db)
        self.appt_repo = AppointmentRepository(db)
        self.doc_repo = DoctorRepository(db)
        self.patient_repo = PatientRepository(db)
        self.branch_repo = BranchRepository(db)
        self.user_repo = UserRepository(db)
        self.cons_repo = ConsultationRepository(db)
        self.wait_service = WaitingTimeService(db, notifier)
        self.audit = AuditLogService(db)

    def _now_naive(self) -> datetime:
        return datetime.now(timezone.utc).replace(tzinfo=None)

    def _enqueue_with_custom_priority(
        self,
        appointment: Appointment,
        priority_level: str,
        arrival_time: datetime,
        confirmed_by: str | None = None,
    ) -> QueueEntry:
        existing_waiting = self.queue_repo.get_waiting_for_doctor(
            appointment.branch_id, appointment.doctor_id
        )
        pq = CustomPriorityQueue()
        pq.load_entries(existing_waiting)

        rank = PRIORITY_RANKS[priority_level]
        new_entry = QueueEntry(
            appointment_id=appointment.id,
            patient_id=appointment.patient_id,
            doctor_id=appointment.doctor_id,
            branch_id=appointment.branch_id,
            queue_position=1,
            priority_level=priority_level,
            priority_rank=rank,
            expected_duration_mins=appointment.expected_duration_mins,
            arrival_time=arrival_time,
            estimated_wait_mins=0,
            queue_status="WAITING",
            priority_confirmed_by=confirmed_by,
        )
        self.queue_repo.create(new_entry)
        pq.insert(new_entry)
        self.db.flush()
        self.wait_service.recalculate_doctor_queue(appointment.branch_id, appointment.doctor_id)
        return new_entry

    def add_checked_in_appointment(
        self, appointment: Appointment, arrival_time: datetime, priority_level: str = "NORMAL"
    ) -> QueueEntry:
        existing = self.queue_repo.get_by_appointment(appointment.id)
        if existing is not None and existing.queue_status in ("WAITING", "IN_CONSULTATION"):
            raise ConflictError("Patient is already in the active queue", "DUPLICATE_CHECK_IN")
        return self._enqueue_with_custom_priority(appointment, priority_level, arrival_time)

    def register_walk_in(self, req: WalkInRequest, actor: User) -> dict:
        if actor.role not in ("RECEPTIONIST", "ADMIN", "DOCTOR"):
            raise ForbiddenError("Only clinic staff can register walk-ins", "FORBIDDEN")
        if self.patient_repo.get_by_id(req.patient_id) is None:
            raise NotFoundError("Patient not found", "PATIENT_NOT_FOUND")
        doc = self.doc_repo.get_by_id(req.doctor_id)
        if doc is None or not doc.is_active:
            raise NotFoundError("Doctor not found or inactive", "DOCTOR_NOT_FOUND")
        if doc.availability_status == "UNAVAILABLE":
            raise ConflictError("Doctor is currently unavailable", "DOCTOR_UNAVAILABLE")
        if self.branch_repo.get_by_id(req.branch_id) is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")

        now = self._now_naive()
        code = "WLK-" + now.strftime("%Y%m%d%H%M%S") + "-" + str(uuid.uuid4())[:4]
        appt = Appointment(
            appointment_code=code,
            patient_id=req.patient_id,
            doctor_id=req.doctor_id,
            branch_id=req.branch_id,
            follow_up_id=req.follow_up_id,
            appointment_date=now.strftime("%Y-%m-%d"),
            appointment_time=now.strftime("%H:%M"),
            expected_duration_mins=doc.consultation_duration_mins,
            status="WAITING",
            booking_type="WALK_IN",
        )
        self.appt_repo.create(appt)
        entry = self._enqueue_with_custom_priority(appt, "WALK_IN", now)
        self.audit.record(actor.id, "WALK_IN_REGISTERED", "QUEUE", entry.id, new_value=appt.id)
        self.notifier.send(
            NotificationPayload(
                notification_type="QUEUE_JOINED",
                patient_id=req.patient_id,
                message=f"Walk-in checked in at position #{entry.queue_position}. Est wait: {entry.estimated_wait_mins} mins.",
                is_essential=True,
            )
        )
        self.db.commit()
        return {
            "appointmentId": appt.id,
            "queueEntryId": entry.id,
            "queuePosition": entry.queue_position,
            "priorityLevel": entry.priority_level,
            "estimatedWaitMins": entry.estimated_wait_mins,
        }

    def register_emergency(self, req: EmergencyQueueRequest, actor: User) -> dict:
        if actor.role not in ("RECEPTIONIST", "DOCTOR", "ADMIN"):
            raise ForbiddenError("Patients cannot self-assign emergency priority", "EMERGENCY_FORBIDDEN")

        confirmed_by = actor.id
        if actor.role == "RECEPTIONIST":
            if req.confirmed_by_staff_id is None:
                raise ForbiddenError(
                    "Receptionist emergency insertion requires clinical staff confirmation (confirmed_by_staff_id)",
                    "CLINICAL_CONFIRMATION_REQUIRED",
                )
            staff = self.user_repo.get_by_id(req.confirmed_by_staff_id)
            if staff is None or not staff.is_active or staff.role not in ("DOCTOR", "ADMIN"):
                raise ForbiddenError("Invalid clinical confirmation staff ID", "INVALID_CLINICAL_CONFIRMER")
            confirmed_by = staff.id

        if self.patient_repo.get_by_id(req.patient_id) is None:
            raise NotFoundError("Patient not found", "PATIENT_NOT_FOUND")
        if self.branch_repo.get_by_id(req.branch_id) is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")

        doc = self.doc_repo.get_by_id(req.doctor_id)
        if doc is None or not doc.is_active or doc.availability_status == "UNAVAILABLE":
            raise ConflictError(
                "Target doctor unavailable for emergency; escalate to clinic admin / alternate specialist immediately",
                "NO_DOCTOR_AVAILABLE_ESCALATE",
            )

        now = self._now_naive()
        # Scenario: Emergency patient arrives at wrong branch while holding another active branch booking
        active_today = self.appt_repo.get_active_for_patient_on_date(req.patient_id, now.strftime("%Y-%m-%d"))
        a_idx = 0
        while a_idx < len(active_today):
            other_appt = active_today[a_idx]
            if other_appt.branch_id != req.branch_id and other_appt.status == "SCHEDULED":
                other_appt.status = "CANCELLED"
                self.audit.record(
                    actor.id,
                    "AUTO_CANCELLED_ON_WRONG_BRANCH_EMERGENCY",
                    "APPOINTMENT",
                    other_appt.id,
                    previous_value="SCHEDULED",
                    new_value="CANCELLED",
                    reason="Emergency registered at alternate branch",
                )
            a_idx = a_idx + 1

        if req.existing_appointment_id is not None:
            existing_entry = self.queue_repo.get_by_appointment(req.existing_appointment_id)
            if existing_entry is not None and existing_entry.queue_status == "WAITING":
                existing_entry.priority_level = req.priority_level
                existing_entry.priority_rank = PRIORITY_RANKS[req.priority_level]
                existing_entry.priority_confirmed_by = confirmed_by
                waiting = self.queue_repo.get_waiting_for_doctor(existing_entry.branch_id, existing_entry.doctor_id)
                pq = CustomPriorityQueue()
                pq.load_entries(waiting)
                self.wait_service.recalculate_doctor_queue(existing_entry.branch_id, existing_entry.doctor_id)
                self.audit.record(
                    actor.id,
                    "QUEUE_ESCALATED_TO_EMERGENCY",
                    "QUEUE",
                    existing_entry.id,
                    new_value=req.priority_level,
                    reason=req.reason,
                )
                self.db.commit()
                return {
                    "queueEntryId": existing_entry.id,
                    "doctorId": existing_entry.doctor_id,
                    "branchId": existing_entry.branch_id,
                    "queuePosition": existing_entry.queue_position,
                    "priorityLevel": existing_entry.priority_level,
                    "estimatedWaitMins": existing_entry.estimated_wait_mins,
                    "activeConsultationPreempted": False,
                }

        code = "EMG-" + now.strftime("%Y%m%d%H%M%S") + "-" + str(uuid.uuid4())[:4]
        appt = Appointment(
            appointment_code=code,
            patient_id=req.patient_id,
            doctor_id=req.doctor_id,
            branch_id=req.branch_id,
            appointment_date=now.strftime("%Y-%m-%d"),
            appointment_time=now.strftime("%H:%M"),
            expected_duration_mins=doc.consultation_duration_mins,
            status="WAITING",
            booking_type="EMERGENCY",
        )
        self.appt_repo.create(appt)
        # Note: Active IN_CONSULTATION record is NEVER interrupted; emergency enters queue_position=1 of WAITING
        entry = self._enqueue_with_custom_priority(appt, req.priority_level, now, confirmed_by=confirmed_by)

        waiting_after = self.queue_repo.get_waiting_for_doctor(req.branch_id, req.doctor_id)
        notified_count = 0
        w_idx = 0
        while w_idx < len(waiting_after):
            w_entry = waiting_after[w_idx]
            if w_entry.id != entry.id:
                self.notifier.send(
                    NotificationPayload(
                        notification_type="EMERGENCY_QUEUE_ALERT",
                        patient_id=w_entry.patient_id,
                        message=(
                            f"An emergency case was inserted ahead. Your updated queue position is "
                            f"#{w_entry.queue_position} (Est wait: {w_entry.estimated_wait_mins} mins)."
                        ),
                        is_essential=True,
                    )
                )
                notified_count = notified_count + 1
            w_idx = w_idx + 1

        self.audit.record(
            actor.id,
            "EMERGENCY_INSERTED",
            "QUEUE",
            entry.id,
            new_value={"priority": req.priority_level, "position": entry.queue_position},
            reason=req.reason,
        )
        self.db.commit()
        return {
            "appointmentId": appt.id,
            "queueEntryId": entry.id,
            "doctorId": req.doctor_id,
            "branchId": req.branch_id,
            "queuePosition": entry.queue_position,
            "priorityLevel": entry.priority_level,
            "estimatedWaitMins": entry.estimated_wait_mins,
            "affectedPatientsNotified": notified_count,
            "activeConsultationPreempted": False,
        }

    def update_priority(self, queue_entry_id: str, req: PriorityUpdateRequest, actor: User) -> QueueEntry:
        if actor.role not in ("DOCTOR", "ADMIN", "RECEPTIONIST"):
            raise ForbiddenError("Unauthorized to change queue priority", "FORBIDDEN")
        if req.priority_level == "EMERGENCY" and actor.role == "RECEPTIONIST":
            if req.confirmed_by_staff_id is None:
                raise ForbiddenError("Clinical confirmation required for EMERGENCY", "CLINICAL_CONFIRMATION_REQUIRED")

        entry = self.queue_repo.get_by_id(queue_entry_id)
        if entry is None:
            raise NotFoundError("Queue entry not found", "QUEUE_ENTRY_NOT_FOUND")
        if entry.queue_status != "WAITING":
            raise ConflictError("Can only change priority of WAITING queue entries", "INVALID_QUEUE_STATE")

        prev = entry.priority_level
        entry.priority_level = req.priority_level
        entry.priority_rank = PRIORITY_RANKS[req.priority_level]

        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        pq = CustomPriorityQueue()
        pq.load_entries(waiting)
        self.wait_service.recalculate_doctor_queue(entry.branch_id, entry.doctor_id)

        self.audit.record(
            actor.id,
            "QUEUE_PRIORITY_CHANGED",
            "QUEUE",
            entry.id,
            previous_value=prev,
            new_value=req.priority_level,
            reason=req.reason,
        )
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def manual_reorder(self, queue_entry_id: str, req: ManualReorderRequest, actor: User) -> list[dict]:
        if actor.role not in ("DOCTOR", "ADMIN"):
            raise ForbiddenError("Only DOCTOR or ADMIN can manually reorder the queue", "FORBIDDEN")

        entry = self.queue_repo.get_by_id(queue_entry_id)
        if entry is None:
            raise NotFoundError("Queue entry not found", "QUEUE_ENTRY_NOT_FOUND")
        if entry.queue_status != "WAITING":
            raise ConflictError("Only WAITING entries can be reordered", "INVALID_QUEUE_STATE")

        prev_pos = entry.queue_position
        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        pq = CustomPriorityQueue()
        pq.load_entries(waiting)
        pq.move_to_position(entry.id, req.new_position)
        self.wait_service.recalculate_doctor_queue(entry.branch_id, entry.doctor_id)

        self.audit.record(
            actor.id,
            "QUEUE_MANUALLY_REORDERED",
            "QUEUE",
            entry.id,
            previous_value=str(prev_pos),
            new_value=str(entry.queue_position),
            reason=req.reason,
        )
        self.db.commit()
        return self.get_doctor_queue(entry.branch_id, entry.doctor_id)

    def leave_queue(self, queue_entry_id: str, req: QueueLeaveRequest, actor: User) -> dict:
        entry = self.queue_repo.get_by_id(queue_entry_id)
        if entry is None:
            raise NotFoundError("Queue entry not found", "QUEUE_ENTRY_NOT_FOUND")
        if entry.queue_status != "WAITING":
            raise ConflictError("Only WAITING entries can leave the queue", "INVALID_QUEUE_STATE")

        entry.queue_status = "LEFT_QUEUE"
        entry.queue_position = 0
        appt = self.appt_repo.get_by_id(entry.appointment_id)
        if appt is not None:
            appt.status = "LEFT_WITHOUT_CONSULTATION"

        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        pq = CustomPriorityQueue()
        pq.load_entries(waiting)
        self.wait_service.recalculate_doctor_queue(entry.branch_id, entry.doctor_id)

        self.audit.record(
            actor.id,
            "PATIENT_LEFT_QUEUE",
            "QUEUE",
            entry.id,
            previous_value="WAITING",
            new_value="LEFT_WITHOUT_CONSULTATION",
            reason=req.reason,
        )
        self.db.commit()
        return {"queueEntryId": entry.id, "status": "LEFT_WITHOUT_CONSULTATION"}

    def rejoin_queue(self, queue_entry_id: str, actor: User) -> dict:
        if actor.role not in ("RECEPTIONIST", "ADMIN", "DOCTOR"):
            raise ForbiddenError("Only clinic staff can process queue re-entry", "FORBIDDEN")

        entry = self.queue_repo.get_by_id(queue_entry_id)
        if entry is None:
            raise NotFoundError("Queue entry not found", "QUEUE_ENTRY_NOT_FOUND")
        if entry.queue_status != "LEFT_QUEUE":
            raise ConflictError("Patient is not in LEFT_QUEUE state", "INVALID_REJOIN_STATE")
        if entry.rejoin_count >= 1:
            raise ConflictError("Patient has already rejoined once today", "MAX_REJOIN_EXCEEDED")

        now = self._now_naive()
        entry.queue_status = "WAITING"
        entry.arrival_time = now
        entry.rejoin_count = entry.rejoin_count + 1
        appt = self.appt_repo.get_by_id(entry.appointment_id)
        if appt is not None:
            appt.status = "WAITING"

        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        pq = CustomPriorityQueue()
        pq.load_entries(waiting)
        self.wait_service.recalculate_doctor_queue(entry.branch_id, entry.doctor_id)

        self.audit.record(actor.id, "PATIENT_REJOINED_QUEUE", "QUEUE", entry.id, new_value="WAITING")
        self.db.commit()
        return {
            "queueEntryId": entry.id,
            "queuePosition": entry.queue_position,
            "estimatedWaitMins": entry.estimated_wait_mins,
            "rejoinCount": entry.rejoin_count,
        }

    def get_doctor_queue(self, branch_id: str, doctor_id: str) -> list[dict]:
        active = self.queue_repo.get_active_for_doctor(branch_id, doctor_id)
        output: list[dict] = []
        idx = 0
        while idx < len(active):
            q = active[idx]
            output.append(
                {
                    "queueEntryId": q.id,
                    "appointmentId": q.appointment_id,
                    "patientId": q.patient_id,
                    "doctorId": q.doctor_id,
                    "branchId": q.branch_id,
                    "queuePosition": q.queue_position,
                    "priorityLevel": q.priority_level,
                    "queueStatus": q.queue_status,
                    "estimatedWaitMins": q.estimated_wait_mins,
                    "arrivalTime": q.arrival_time.isoformat(),
                }
            )
            idx = idx + 1
        return output

    def get_appointment_queue_status(self, appointment_id: str) -> dict:
        entry = self.queue_repo.get_by_appointment(appointment_id)
        if entry is None:
            raise NotFoundError("Patient is not queued for this appointment", "QUEUE_ENTRY_NOT_FOUND")
        patients_ahead = 0
        if entry.queue_status == "WAITING" and entry.queue_position > 1:
            patients_ahead = entry.queue_position - 1
        return {
            "appointmentId": appointment_id,
            "queueEntryId": entry.id,
            "queueStatus": entry.queue_status,
            "queuePosition": entry.queue_position,
            "patientsAhead": patients_ahead,
            "estimatedWaitMins": entry.estimated_wait_mins,
            "priorityLevel": entry.priority_level,
        }
