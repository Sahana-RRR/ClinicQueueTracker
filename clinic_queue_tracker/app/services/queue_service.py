"""Queue Management & Priority Queue Engine backed by CustomPriorityQueue."""

import uuid
from datetime import datetime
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
    FollowUpRepository,
    PatientRepository,
    QueueRepository,
    UserRepository,
)
from app.schemas.api_schemas import (
    EmergencyQueueRequest,
    ManualReorderRequest,
    PriorityUpdateRequest,
    QueueLeaveRequest,
    TransitDelayRequest,
    WalkInRequest,
)
from app.services.audit_service import AuditLogService
from app.services.waiting_time_service import WaitingTimeService
from app.utils.custom_algorithms import CustomPriorityQueue
from app.utils.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.utils.time_utils import clinic_now_naive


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
        self.fu_repo = FollowUpRepository(db)
        self.wait_service = WaitingTimeService(db, notifier)
        self.audit = AuditLogService(db)

    def _snapshot_positions(self, entries: list[QueueEntry]) -> dict[str, int]:
        positions: dict[str, int] = {}
        idx = 0
        while idx < len(entries):
            positions[entries[idx].id] = entries[idx].queue_position
            idx = idx + 1
        return positions

    def _now_naive(self) -> datetime:
        return clinic_now_naive()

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
        prev_positions = self._snapshot_positions(existing_waiting)
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(existing_waiting)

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
        pq.insert_preserving_order(new_entry)
        self.db.flush()
        self.wait_service.recalculate_doctor_queue(
            appointment.branch_id,
            appointment.doctor_id,
            previous_positions=prev_positions,
        )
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
        today_str = now.strftime("%Y-%m-%d")
        linked_fu = None
        is_outside_window = False
        if req.follow_up_id is not None:
            linked_fu = self.fu_repo.get_by_id(req.follow_up_id)
            if linked_fu is None:
                raise NotFoundError("Follow-up recommendation not found", "FOLLOW_UP_NOT_FOUND")
            if linked_fu.patient_id != req.patient_id:
                raise ConflictError("Follow-up recommendation belongs to a different patient", "FOLLOW_UP_MISMATCH")
            if linked_fu.status == "BOOKED":
                raise ConflictError(
                    "This follow-up recommendation is already booked",
                    "FOLLOW_UP_ALREADY_BOOKED",
                )
            if linked_fu.status in ("COMPLETED", "NOT_REQUIRED", "CANCELLED"):
                raise ConflictError(
                    f"Cannot register walk-in for follow-up in {linked_fu.status} status",
                    "FOLLOW_UP_CLOSED",
                )
            if today_str > linked_fu.valid_until_date:
                raise BadRequestError(
                    f"Follow-up recommendation expired on {linked_fu.valid_until_date}",
                    "FOLLOW_UP_EXPIRED",
                )
            is_outside_window = today_str > linked_fu.recommended_date

        code = "WLK-" + now.strftime("%Y%m%d%H%M%S") + "-" + str(uuid.uuid4())[:4]
        appt = Appointment(
            appointment_code=code,
            patient_id=req.patient_id,
            doctor_id=req.doctor_id,
            branch_id=req.branch_id,
            follow_up_id=req.follow_up_id,
            appointment_date=today_str,
            appointment_time=now.strftime("%H:%M"),
            expected_duration_mins=doc.consultation_duration_mins,
            status="WAITING",
            booking_type="WALK_IN",
            is_outside_recommended_window=is_outside_window,
        )
        self.appt_repo.create(appt)
        if linked_fu is not None:
            linked_fu.status = "BOOKED"
            linked_fu.booked_appointment_id = appt.id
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
            if other_appt.branch_id != req.branch_id and other_appt.status in (
                "SCHEDULED",
                "CHECKED_IN",
                "WAITING",
            ):
                prev_status = other_appt.status
                other_appt.status = "CANCELLED"
                other_q = self.queue_repo.get_by_appointment(other_appt.id)
                if other_q is not None and other_q.queue_status == "WAITING":
                    other_waiting = self.queue_repo.get_waiting_for_doctor(
                        other_appt.branch_id, other_appt.doctor_id
                    )
                    other_prev_pos = self._snapshot_positions(other_waiting)
                    other_q.queue_status = "REMOVED"
                    other_q.queue_position = 0
                    self.wait_service.recalculate_doctor_queue(
                        other_appt.branch_id,
                        other_appt.doctor_id,
                        previous_positions=other_prev_pos,
                    )
                other_doc = self.doc_repo.get_by_id(other_appt.doctor_id)
                if other_doc is not None:
                    self.notifier.send(
                        NotificationPayload(
                            notification_type="AUTO_CANCELLED_ON_EMERGENCY",
                            user_id=other_doc.user_id,
                            message=(
                                f"Appointment {other_appt.appointment_code} was auto-cancelled because "
                                "the patient was admitted as an emergency at another branch."
                            ),
                            is_essential=True,
                        )
                    )
                self.notifier.send(
                    NotificationPayload(
                        notification_type="AUTO_CANCELLED_ON_EMERGENCY",
                        patient_id=req.patient_id,
                        message=(
                            f"Your pending appointment {other_appt.appointment_code} at another branch "
                            "was auto-cancelled due to your emergency check-in."
                        ),
                        is_essential=True,
                    )
                )
                self.audit.record(
                    actor.id,
                    "AUTO_CANCELLED_ON_WRONG_BRANCH_EMERGENCY",
                    "APPOINTMENT",
                    other_appt.id,
                    previous_value=prev_status,
                    new_value="CANCELLED",
                    reason="Emergency registered at alternate branch",
                )
            a_idx = a_idx + 1

        if req.existing_appointment_id is not None:
            existing_entry = self.queue_repo.get_by_appointment(req.existing_appointment_id)
            if existing_entry is not None and existing_entry.queue_status == "WAITING":
                waiting = self.queue_repo.get_waiting_for_doctor(existing_entry.branch_id, existing_entry.doctor_id)
                prev_positions = self._snapshot_positions(waiting)
                existing_entry.priority_level = req.priority_level
                existing_entry.priority_rank = PRIORITY_RANKS[req.priority_level]
                existing_entry.priority_confirmed_by = confirmed_by
                pq = CustomPriorityQueue()
                pq.load_entries(waiting)
                self.wait_service.recalculate_doctor_queue(
                    existing_entry.branch_id,
                    existing_entry.doctor_id,
                    previous_positions=prev_positions,
                )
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
        confirmed_by: str | None = None
        if req.priority_level == "EMERGENCY":
            if actor.role == "RECEPTIONIST":
                if req.confirmed_by_staff_id is None:
                    raise ForbiddenError("Clinical confirmation required for EMERGENCY", "CLINICAL_CONFIRMATION_REQUIRED")
                staff = self.user_repo.get_by_id(req.confirmed_by_staff_id)
                if staff is None or not staff.is_active or staff.role not in ("DOCTOR", "ADMIN"):
                    raise ForbiddenError("Invalid clinical confirmation staff ID", "INVALID_CLINICAL_CONFIRMER")
                confirmed_by = staff.id
            else:
                confirmed_by = actor.id

        entry = self.queue_repo.get_by_id(queue_entry_id)
        if entry is None:
            raise NotFoundError("Queue entry not found", "QUEUE_ENTRY_NOT_FOUND")
        if entry.queue_status != "WAITING":
            raise ConflictError("Can only change priority of WAITING queue entries", "INVALID_QUEUE_STATE")

        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        prev_positions = self._snapshot_positions(waiting)
        prev = entry.priority_level
        entry.priority_level = req.priority_level
        entry.priority_rank = PRIORITY_RANKS[req.priority_level]
        if confirmed_by is not None:
            entry.priority_confirmed_by = confirmed_by

        pq = CustomPriorityQueue()
        pq.load_entries(waiting)
        self.wait_service.recalculate_doctor_queue(
            entry.branch_id,
            entry.doctor_id,
            previous_positions=prev_positions,
        )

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
        if actor.role == "DOCTOR":
            doc = self.doc_repo.get_by_id(entry.doctor_id)
            if doc is None or doc.user_id != actor.id:
                raise ForbiddenError("Doctors can only reorder their own queue", "CROSS_DOCTOR_DENIED")
        if entry.queue_status != "WAITING":
            raise ConflictError("Only WAITING entries can be reordered", "INVALID_QUEUE_STATE")

        prev_pos = entry.queue_position
        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        prev_positions = self._snapshot_positions(waiting)
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(waiting)
        pq.move_to_position(entry.id, req.new_position)
        self.wait_service.recalculate_doctor_queue(
            entry.branch_id,
            entry.doctor_id,
            previous_positions=prev_positions,
        )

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
        if actor.role == "PATIENT":
            own = self.patient_repo.get_by_user_id(actor.id)
            if own is None or own.id != entry.patient_id:
                raise ForbiddenError("Patients can only leave their own queue entry", "FORBIDDEN")
        if entry.queue_status != "WAITING":
            raise ConflictError("Only WAITING entries can leave the queue", "INVALID_QUEUE_STATE")

        waiting_before = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        prev_positions = self._snapshot_positions(waiting_before)
        entry.queue_status = "LEFT_QUEUE"
        entry.queue_position = 0
        appt = self.appt_repo.get_by_id(entry.appointment_id)
        if appt is not None:
            appt.status = "LEFT_WITHOUT_CONSULTATION"

        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(waiting)
        self.wait_service.recalculate_doctor_queue(
            entry.branch_id,
            entry.doctor_id,
            previous_positions=prev_positions,
        )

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
        if entry.arrival_time.date() != now.date():
            raise ConflictError("Queue rejoin is only allowed on the same day", "REJOIN_WINDOW_EXPIRED")

        waiting_before = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        prev_positions = self._snapshot_positions(waiting_before)
        entry.queue_status = "WAITING"
        entry.arrival_time = now
        entry.rejoin_count = entry.rejoin_count + 1
        appt = self.appt_repo.get_by_id(entry.appointment_id)
        if appt is not None:
            appt.status = "WAITING"

        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        others: list[QueueEntry] = []
        o_idx = 0
        while o_idx < len(waiting):
            if waiting[o_idx].id != entry.id:
                others.append(waiting[o_idx])
            o_idx = o_idx + 1
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(others)
        pq.insert_preserving_order(entry)
        self.wait_service.recalculate_doctor_queue(
            entry.branch_id,
            entry.doctor_id,
            previous_positions=prev_positions,
        )

        self.audit.record(
            actor.id,
            "PATIENT_REJOINED_QUEUE",
            "QUEUE",
            entry.id,
            previous_value="LEFT_QUEUE",
            new_value="WAITING",
        )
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

    def record_transit_delay(
        self, doctor_id: str, req: TransitDelayRequest, actor: User
    ) -> dict:
        if actor.role not in ("DOCTOR", "RECEPTIONIST", "ADMIN"):
            raise ForbiddenError("Unauthorized to record cross-branch transit delay", "FORBIDDEN")

        doc = self.doc_repo.get_by_id(doctor_id)
        if doc is None or not doc.is_active:
            raise NotFoundError("Doctor not found or inactive", "DOCTOR_NOT_FOUND")
        if actor.role == "DOCTOR" and doc.user_id != actor.id:
            raise ForbiddenError("Doctors can only record transit delays for their own queue", "CROSS_DOCTOR_DENIED")
        if req.from_branch_id == req.to_branch_id:
            raise BadRequestError("Source and destination branches must differ", "SAME_BRANCH")

        from_branch = self.branch_repo.get_by_id(req.from_branch_id)
        to_branch = self.branch_repo.get_by_id(req.to_branch_id)
        if from_branch is None or to_branch is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")

        waiting_target = self.queue_repo.get_waiting_for_doctor(req.to_branch_id, doctor_id)
        updated: list[dict] = []
        notified_count = 0
        idx = 0
        while idx < len(waiting_target):
            entry = waiting_target[idx]
            prev_wait = entry.estimated_wait_mins
            entry.estimated_wait_mins = entry.estimated_wait_mins + req.delay_mins
            entry.last_notified_wait_mins = entry.estimated_wait_mins
            self.notifier.send(
                NotificationPayload(
                    notification_type="DOCTOR_TRANSIT_DELAY",
                    patient_id=entry.patient_id,
                    message=(
                        f"{doc.full_name} is delayed by {req.delay_mins} mins in transit from "
                        f"{from_branch.branch_name} to {to_branch.branch_name}. "
                        f"Updated wait: {entry.estimated_wait_mins} mins (Position #{entry.queue_position})."
                    ),
                    is_essential=True,
                )
            )
            notified_count = notified_count + 1
            updated.append(
                {
                    "queueEntryId": entry.id,
                    "patientId": entry.patient_id,
                    "queuePosition": entry.queue_position,
                    "previousWaitMins": prev_wait,
                    "estimatedWaitMins": entry.estimated_wait_mins,
                }
            )
            idx = idx + 1

        self.audit.record(
            actor.id,
            "DOCTOR_TRANSIT_DELAY_RECORDED",
            "DOCTOR",
            doctor_id,
            new_value={
                "fromBranchId": req.from_branch_id,
                "toBranchId": req.to_branch_id,
                "delayMins": req.delay_mins,
                "notifiedPatientsCount": notified_count,
            },
            reason=req.reason,
        )
        self.db.commit()
        return {
            "doctorId": doctor_id,
            "fromBranchId": req.from_branch_id,
            "toBranchId": req.to_branch_id,
            "delayMins": req.delay_mins,
            "notifiedPatientsCount": notified_count,
            "updatedQueue": updated,
        }
