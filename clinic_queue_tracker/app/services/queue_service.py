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
from app.services.clinic_helpers import (
    authorize_patient_record_access,
    remove_waiting_queue_entry,
    resolve_emergency_confirmer,
    snapshot_queue_positions,
    validate_open_follow_up,
)
from app.services.waiting_time_service import WaitingTimeService
from app.utils.constants import (
    ACTIVE_QUEUE_STATUSES,
    DOCTOR_ADMIN_ROLES,
    MAX_SAME_DAY_REJOINS,
    PRIORITY_EMERGENCY,
    PRIORITY_NORMAL,
    PRIORITY_WALK_IN,
    REASSIGNABLE_APPOINTMENT_STATUSES,
    STAFF_ROLES,
)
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

    def _now_naive(self) -> datetime:
        return clinic_now_naive()

    def _require_staff(self, actor: User, message: str) -> None:
        if actor.role not in STAFF_ROLES:
            raise ForbiddenError(message, "FORBIDDEN")

    def _get_waiting_entry_or_raise(self, queue_entry_id: str, error_message: str) -> QueueEntry:
        entry = self.queue_repo.get_by_id(queue_entry_id)
        if entry is None:
            raise NotFoundError("Queue entry not found", "QUEUE_ENTRY_NOT_FOUND")
        if entry.queue_status != "WAITING":
            raise ConflictError(error_message, "INVALID_QUEUE_STATE")
        return entry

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
        prev_positions = snapshot_queue_positions(existing_waiting)
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(existing_waiting)

        new_entry = QueueEntry(
            appointment_id=appointment.id,
            patient_id=appointment.patient_id,
            doctor_id=appointment.doctor_id,
            branch_id=appointment.branch_id,
            queue_position=1,
            priority_level=priority_level,
            priority_rank=PRIORITY_RANKS[priority_level],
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
        self, appointment: Appointment, arrival_time: datetime, priority_level: str = PRIORITY_NORMAL
    ) -> QueueEntry:
        existing = self.queue_repo.get_by_appointment(appointment.id)
        if existing is not None and existing.queue_status in ACTIVE_QUEUE_STATUSES:
            raise ConflictError("Patient is already in the active queue", "DUPLICATE_CHECK_IN")
        return self._enqueue_with_custom_priority(appointment, priority_level, arrival_time)

    def register_walk_in(self, req: WalkInRequest, actor: User) -> dict:
        self._require_staff(actor, "Only clinic staff can register walk-ins")
        doc = self._validate_walk_in_entities(req)
        now = self._now_naive()
        today_str = now.strftime("%Y-%m-%d")

        linked_fu = None
        is_outside_window = False
        if req.follow_up_id is not None:
            linked_fu = validate_open_follow_up(
                self.fu_repo,
                req.follow_up_id,
                today_str,
                patient_id=req.patient_id,
                action_label="register walk-in for",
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

        entry = self._enqueue_with_custom_priority(appt, PRIORITY_WALK_IN, now)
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

    def _validate_walk_in_entities(self, req: WalkInRequest) -> Doctor:
        if self.patient_repo.get_by_id(req.patient_id) is None:
            raise NotFoundError("Patient not found", "PATIENT_NOT_FOUND")
        doc = self.doc_repo.get_by_id(req.doctor_id)
        if doc is None or not doc.is_active:
            raise NotFoundError("Doctor not found or inactive", "DOCTOR_NOT_FOUND")
        if doc.availability_status == "UNAVAILABLE":
            raise ConflictError("Doctor is currently unavailable", "DOCTOR_UNAVAILABLE")
        if self.branch_repo.get_by_id(req.branch_id) is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")
        return doc

    def register_emergency(self, req: EmergencyQueueRequest, actor: User) -> dict:
        if actor.role not in STAFF_ROLES:
            raise ForbiddenError("Patients cannot self-assign emergency priority", "EMERGENCY_FORBIDDEN")

        confirmed_by = resolve_emergency_confirmer(self.user_repo, actor, req.confirmed_by_staff_id)
        doc = self._validate_emergency_entities(req)
        now = self._now_naive()

        # Emergency patient arriving at wrong branch auto-cancels conflicting bookings elsewhere
        self._release_conflicting_branch_appointments(req.patient_id, req.branch_id, now, actor.id)

        if req.existing_appointment_id is not None:
            escalated = self._try_escalate_existing_entry(req, confirmed_by, actor.id)
            if escalated is not None:
                return escalated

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
        # Active IN_CONSULTATION record is NEVER interrupted; emergency enters front of WAITING
        entry = self._enqueue_with_custom_priority(appt, req.priority_level, now, confirmed_by=confirmed_by)
        notified_count = self._notify_waiting_after_emergency(req.branch_id, req.doctor_id, entry.id)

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

    def _validate_emergency_entities(self, req: EmergencyQueueRequest) -> Doctor:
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
        return doc

    def _release_conflicting_branch_appointments(
        self, patient_id: str, emergency_branch_id: str, now: datetime, actor_id: str
    ) -> None:
        active_today = self.appt_repo.get_active_for_patient_on_date(patient_id, now.strftime("%Y-%m-%d"))
        idx = 0
        while idx < len(active_today):
            other_appt = active_today[idx]
            if (
                other_appt.branch_id != emergency_branch_id
                and other_appt.status in REASSIGNABLE_APPOINTMENT_STATUSES
            ):
                self._auto_cancel_for_wrong_branch_emergency(other_appt, patient_id, actor_id)
            idx = idx + 1

    def _auto_cancel_for_wrong_branch_emergency(
        self, other_appt: Appointment, patient_id: str, actor_id: str
    ) -> None:
        prev_status = other_appt.status
        other_appt.status = "CANCELLED"
        other_waiting = self.queue_repo.get_waiting_for_doctor(other_appt.branch_id, other_appt.doctor_id)
        other_prev_pos = snapshot_queue_positions(other_waiting)
        if remove_waiting_queue_entry(self.queue_repo, other_appt.id):
            self.wait_service.recalculate_doctor_queue(
                other_appt.branch_id, other_appt.doctor_id, previous_positions=other_prev_pos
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
                patient_id=patient_id,
                message=(
                    f"Your pending appointment {other_appt.appointment_code} at another branch "
                    "was auto-cancelled due to your emergency check-in."
                ),
                is_essential=True,
            )
        )
        self.audit.record(
            actor_id,
            "AUTO_CANCELLED_ON_WRONG_BRANCH_EMERGENCY",
            "APPOINTMENT",
            other_appt.id,
            previous_value=prev_status,
            new_value="CANCELLED",
            reason="Emergency registered at alternate branch",
        )

    def _try_escalate_existing_entry(
        self, req: EmergencyQueueRequest, confirmed_by: str, actor_id: str
    ) -> dict | None:
        existing_entry = self.queue_repo.get_by_appointment(req.existing_appointment_id)
        if existing_entry is None or existing_entry.queue_status != "WAITING":
            return None

        waiting = self.queue_repo.get_waiting_for_doctor(existing_entry.branch_id, existing_entry.doctor_id)
        prev_positions = snapshot_queue_positions(waiting)
        existing_entry.priority_level = req.priority_level
        existing_entry.priority_rank = PRIORITY_RANKS[req.priority_level]
        existing_entry.priority_confirmed_by = confirmed_by
        pq = CustomPriorityQueue()
        pq.load_entries(waiting)
        self.wait_service.recalculate_doctor_queue(
            existing_entry.branch_id, existing_entry.doctor_id, previous_positions=prev_positions
        )
        self.audit.record(
            actor_id,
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

    def _notify_waiting_after_emergency(
        self, branch_id: str, doctor_id: str, emergency_entry_id: str
    ) -> int:
        waiting_after = self.queue_repo.get_waiting_for_doctor(branch_id, doctor_id)
        notified_count = 0
        idx = 0
        while idx < len(waiting_after):
            w_entry = waiting_after[idx]
            if w_entry.id != emergency_entry_id:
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
            idx = idx + 1
        return notified_count

    def update_priority(self, queue_entry_id: str, req: PriorityUpdateRequest, actor: User) -> QueueEntry:
        self._require_staff(actor, "Unauthorized to change queue priority")
        confirmed_by: str | None = None
        if req.priority_level == PRIORITY_EMERGENCY:
            confirmed_by = resolve_emergency_confirmer(
                self.user_repo,
                actor,
                req.confirmed_by_staff_id,
                missing_message="Clinical confirmation required for EMERGENCY",
            )

        entry = self._get_waiting_entry_or_raise(
            queue_entry_id, "Can only change priority of WAITING queue entries"
        )
        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        prev_positions = snapshot_queue_positions(waiting)
        prev = entry.priority_level
        entry.priority_level = req.priority_level
        entry.priority_rank = PRIORITY_RANKS[req.priority_level]
        if confirmed_by is not None:
            entry.priority_confirmed_by = confirmed_by

        pq = CustomPriorityQueue()
        pq.load_entries(waiting)
        self.wait_service.recalculate_doctor_queue(
            entry.branch_id, entry.doctor_id, previous_positions=prev_positions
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
        if actor.role not in DOCTOR_ADMIN_ROLES:
            raise ForbiddenError("Only DOCTOR or ADMIN can manually reorder the queue", "FORBIDDEN")

        entry = self._get_waiting_entry_or_raise(queue_entry_id, "Only WAITING entries can be reordered")
        if actor.role == "DOCTOR":
            doc = self.doc_repo.get_by_id(entry.doctor_id)
            if doc is None or doc.user_id != actor.id:
                raise ForbiddenError("Doctors can only reorder their own queue", "CROSS_DOCTOR_DENIED")

        prev_pos = entry.queue_position
        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        prev_positions = snapshot_queue_positions(waiting)
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(waiting)
        pq.move_to_position(entry.id, req.new_position)
        self.wait_service.recalculate_doctor_queue(
            entry.branch_id, entry.doctor_id, previous_positions=prev_positions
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
        authorize_patient_record_access(
            self.patient_repo, actor, entry.patient_id, "Patients can only leave their own queue entry"
        )
        if entry.queue_status != "WAITING":
            raise ConflictError("Only WAITING entries can leave the queue", "INVALID_QUEUE_STATE")

        waiting_before = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        prev_positions = snapshot_queue_positions(waiting_before)
        entry.queue_status = "LEFT_QUEUE"
        entry.queue_position = 0
        appt = self.appt_repo.get_by_id(entry.appointment_id)
        if appt is not None:
            appt.status = "LEFT_WITHOUT_CONSULTATION"

        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(waiting)
        self.wait_service.recalculate_doctor_queue(
            entry.branch_id, entry.doctor_id, previous_positions=prev_positions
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
        self._require_staff(actor, "Only clinic staff can process queue re-entry")
        entry = self._validate_rejoin_candidate(queue_entry_id)
        now = self._now_naive()
        if entry.arrival_time.date() != now.date():
            raise ConflictError("Queue rejoin is only allowed on the same day", "REJOIN_WINDOW_EXPIRED")

        waiting_before = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        prev_positions = snapshot_queue_positions(waiting_before)
        entry.queue_status = "WAITING"
        entry.arrival_time = now
        entry.rejoin_count = entry.rejoin_count + 1
        appt = self.appt_repo.get_by_id(entry.appointment_id)
        if appt is not None:
            appt.status = "WAITING"

        self._reinsert_entry_preserving_order(entry)
        self.wait_service.recalculate_doctor_queue(
            entry.branch_id, entry.doctor_id, previous_positions=prev_positions
        )
        self.audit.record(
            actor.id, "PATIENT_REJOINED_QUEUE", "QUEUE", entry.id, previous_value="LEFT_QUEUE", new_value="WAITING"
        )
        self.db.commit()
        return {
            "queueEntryId": entry.id,
            "queuePosition": entry.queue_position,
            "estimatedWaitMins": entry.estimated_wait_mins,
            "rejoinCount": entry.rejoin_count,
        }

    def _validate_rejoin_candidate(self, queue_entry_id: str) -> QueueEntry:
        entry = self.queue_repo.get_by_id(queue_entry_id)
        if entry is None:
            raise NotFoundError("Queue entry not found", "QUEUE_ENTRY_NOT_FOUND")
        if entry.queue_status != "LEFT_QUEUE":
            raise ConflictError("Patient is not in LEFT_QUEUE state", "INVALID_REJOIN_STATE")
        if entry.rejoin_count >= MAX_SAME_DAY_REJOINS:
            raise ConflictError("Patient has already rejoined once today", "MAX_REJOIN_EXCEEDED")
        return entry

    def _reinsert_entry_preserving_order(self, entry: QueueEntry) -> None:
        waiting = self.queue_repo.get_waiting_for_doctor(entry.branch_id, entry.doctor_id)
        others: list[QueueEntry] = []
        idx = 0
        while idx < len(waiting):
            if waiting[idx].id != entry.id:
                others.append(waiting[idx])
            idx = idx + 1
        pq = CustomPriorityQueue()
        pq.load_ordered_entries(others)
        pq.insert_preserving_order(entry)

    def get_doctor_queue(self, branch_id: str, doctor_id: str) -> list[dict]:
        active = self.queue_repo.get_active_for_doctor(branch_id, doctor_id)
        output: list[dict] = []
        idx = 0
        while idx < len(active):
            q = active[idx]
            patient = self.patient_repo.get_by_id(q.patient_id)
            output.append(
                {
                    "queueEntryId": q.id,
                    "appointmentId": q.appointment_id,
                    "patientId": q.patient_id,
                    "patientName": patient.full_name if patient is not None else "Unknown Patient",
                    "patientPhone": patient.phone if patient is not None else "",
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
        patients_ahead = entry.queue_position - 1 if entry.queue_status == "WAITING" and entry.queue_position > 1 else 0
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
        self._require_staff(actor, "Unauthorized to record cross-branch transit delay")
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

        updated = self._apply_transit_delay_to_waiting(
            doc, from_branch.branch_name, to_branch.branch_name, req
        )
        self.audit.record(
            actor.id,
            "DOCTOR_TRANSIT_DELAY_RECORDED",
            "DOCTOR",
            doctor_id,
            new_value={
                "fromBranchId": req.from_branch_id,
                "toBranchId": req.to_branch_id,
                "delayMins": req.delay_mins,
                "notifiedPatientsCount": len(updated),
            },
            reason=req.reason,
        )
        self.db.commit()
        return {
            "doctorId": doctor_id,
            "fromBranchId": req.from_branch_id,
            "toBranchId": req.to_branch_id,
            "delayMins": req.delay_mins,
            "notifiedPatientsCount": len(updated),
            "updatedQueue": updated,
        }

    def _apply_transit_delay_to_waiting(
        self, doc: Doctor, from_branch_name: str, to_branch_name: str, req: TransitDelayRequest
    ) -> list[dict]:
        waiting_target = self.queue_repo.get_waiting_for_doctor(req.to_branch_id, doc.id)
        updated: list[dict] = []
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
                        f"{from_branch_name} to {to_branch_name}. "
                        f"Updated wait: {entry.estimated_wait_mins} mins (Position #{entry.queue_position})."
                    ),
                    is_essential=True,
                )
            )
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
        return updated
