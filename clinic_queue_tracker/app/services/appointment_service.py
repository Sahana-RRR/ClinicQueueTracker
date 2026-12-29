"""Appointment booking, validation, multi-branch check-in, transfer, and follow-up booking."""

import uuid
from datetime import datetime
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.models.domain_models import Appointment, Doctor, User
from app.repositories.clinic_repositories import (
    AppointmentRepository,
    BranchRepository,
    DoctorRepository,
    FollowUpRepository,
    PatientRepository,
    QueueRepository,
)
from app.schemas.api_schemas import (
    AppointmentCancel,
    AppointmentCreate,
    AppointmentReschedule,
    CheckInRequest,
    FollowUpBookRequest,
    TransferBranchRequest,
)
from app.services.audit_service import AuditLogService
from app.services.branch_patient_doctor_service import DoctorService
from app.services.queue_service import QueueManagementService
from app.utils.custom_algorithms import (
    custom_lowercase,
    has_interval_overlap,
    list_contains,
    time_to_minutes,
)
from app.utils.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from app.utils.time_utils import clinic_now_naive


class AppointmentService:
    def __init__(self, db: Session, notifier: INotificationService) -> None:
        self.db = db
        self.notifier = notifier
        self.appt_repo = AppointmentRepository(db)
        self.doc_repo = DoctorRepository(db)
        self.patient_repo = PatientRepository(db)
        self.branch_repo = BranchRepository(db)
        self.fu_repo = FollowUpRepository(db)
        self.queue_repo = QueueRepository(db)
        self.doc_service = DoctorService(db)
        self.queue_service = QueueManagementService(db, notifier)
        self.audit = AuditLogService(db)

    def _now_naive(self) -> datetime:
        return clinic_now_naive()

    def _validate_slot_and_patient(
        self,
        patient_id: str,
        doctor: Doctor,
        branch_id: str,
        appt_date: str,
        appt_time: str,
        ignore_appointment_id: str | None = None,
    ) -> None:
        if self.patient_repo.get_by_id(patient_id) is None:
            raise NotFoundError("Patient not found", "PATIENT_NOT_FOUND")
        if not doctor.is_active or doctor.availability_status == "UNAVAILABLE":
            raise ConflictError("Doctor is unavailable", "DOCTOR_UNAVAILABLE")

        # Validate slot exists in branch schedule & not on leave/break
        available_slots = self.doc_service.get_available_slots(doctor.id, branch_id, appt_date)
        if not list_contains(available_slots, appt_time):
            raise ConflictError(
                "Requested slot is unavailable, outside branch schedule, or on doctor leave/break",
                "SLOT_UNAVAILABLE",
                {"availableSlots": available_slots},
            )

        # Validate patient cross-doctor overlap & cross-branch travel buffer
        cfg = self.branch_repo.get_settings(branch_id)
        travel_buffer = cfg.cross_branch_travel_buffer_mins if cfg is not None else 60
        new_start = time_to_minutes(appt_time)
        new_end = new_start + doctor.consultation_duration_mins

        # Validate doctor-side overlap across ALL branches (prevents double-booking doctor at two branches)
        doc_appts = self.appt_repo.get_active_for_doctor_all_branches_on_date(doctor.id, appt_date)
        doc_intervals: list[tuple[int, int]] = []
        d_idx = 0
        while d_idx < len(doc_appts):
            da = doc_appts[d_idx]
            if ignore_appointment_id is not None and da.id == ignore_appointment_id:
                d_idx = d_idx + 1
                continue
            dst = time_to_minutes(da.appointment_time)
            den = dst + da.expected_duration_mins
            doc_intervals.append((dst, den))
            d_idx = d_idx + 1
        if has_interval_overlap(new_start, new_end, doc_intervals, buffer_mins=0):
            raise ConflictError(
                "Doctor already has an overlapping appointment at this time (same or another branch)",
                "DOCTOR_OVERLAP_CONFLICT",
            )

        patient_appts = self.appt_repo.get_active_for_patient_on_date(patient_id, appt_date)
        same_branch_intervals: list[tuple[int, int]] = []
        diff_branch_intervals: list[tuple[int, int]] = []

        idx = 0
        while idx < len(patient_appts):
            pa = patient_appts[idx]
            if ignore_appointment_id is not None and pa.id == ignore_appointment_id:
                idx = idx + 1
                continue
            st = time_to_minutes(pa.appointment_time)
            en = st + pa.expected_duration_mins
            if pa.branch_id == branch_id:
                same_branch_intervals.append((st, en))
            else:
                diff_branch_intervals.append((st, en))
            idx = idx + 1

        if has_interval_overlap(new_start, new_end, same_branch_intervals, buffer_mins=0):
            raise ConflictError(
                "Patient already has an overlapping appointment at this time",
                "PATIENT_OVERLAP_CONFLICT",
            )
        if has_interval_overlap(new_start, new_end, diff_branch_intervals, buffer_mins=travel_buffer):
            raise ConflictError(
                f"Cross-branch multispecialty appointments must leave at least {travel_buffer} mins travel buffer",
                "CROSS_BRANCH_TRAVEL_BUFFER_CONFLICT",
            )

    def book_appointment(
        self,
        req: AppointmentCreate,
        actor: User,
        follow_up_id: str | None = None,
        booking_type: str = "SCHEDULED",
        is_outside_window: bool = False,
        commit: bool = True,
    ) -> Appointment:
        doctor = self.doc_service.get_doctor(req.doctor_id)
        self._validate_slot_and_patient(
            req.patient_id, doctor, req.branch_id, req.appointment_date, req.appointment_time
        )

        code = "APT-" + req.appointment_date.replace("-", "") + "-" + str(uuid.uuid4())[:6]
        appt = Appointment(
            appointment_code=code,
            patient_id=req.patient_id,
            doctor_id=req.doctor_id,
            branch_id=req.branch_id,
            follow_up_id=follow_up_id,
            appointment_date=req.appointment_date,
            appointment_time=req.appointment_time,
            expected_duration_mins=doctor.consultation_duration_mins,
            status="SCHEDULED",
            booking_type=booking_type,
            is_outside_recommended_window=is_outside_window,
        )
        try:
            self.appt_repo.create(appt)
            self.db.flush()
        except IntegrityError as exc:
            self.db.rollback()
            raise ConflictError(
                "This doctor slot was just booked by another request", "DOUBLE_BOOKING_CONFLICT"
            ) from exc

        self.audit.record(
            actor.id,
            "APPOINTMENT_BOOKED",
            "APPOINTMENT",
            appt.id,
            new_value={"branchId": appt.branch_id, "date": appt.appointment_date, "time": appt.appointment_time},
        )
        self.notifier.send(
            NotificationPayload(
                notification_type="APPOINTMENT_CONFIRMED",
                patient_id=appt.patient_id,
                message=(
                    f"Appointment {appt.appointment_code} confirmed for {appt.appointment_date} "
                    f"at {appt.appointment_time}."
                ),
                is_essential=True,
            )
        )
        if commit:
            self.db.commit()
        return appt

    def book_follow_up(self, follow_up_id: str, req: FollowUpBookRequest, actor: User) -> Appointment:
        rec = self.fu_repo.get_by_id(follow_up_id)
        if rec is None:
            raise NotFoundError("Follow-up recommendation not found", "FOLLOW_UP_NOT_FOUND")
        if actor.role == "PATIENT":
            own = self.patient_repo.get_by_user_id(actor.id)
            if own is None or own.id != rec.patient_id:
                raise ForbiddenError("Patients can only book their own follow-ups", "FORBIDDEN")
        if rec.status == "BOOKED":
            raise ConflictError(
                "This follow-up recommendation is already booked", "FOLLOW_UP_ALREADY_BOOKED"
            )
        if rec.status in ("COMPLETED", "NOT_REQUIRED", "CANCELLED"):
            raise ConflictError(
                f"Cannot book follow-up in {rec.status} status", "FOLLOW_UP_CLOSED"
            )
        if req.appointment_date > rec.valid_until_date:
            raise BadRequestError(
                f"Follow-up recommendation expired on {rec.valid_until_date}",
                "FOLLOW_UP_EXPIRED",
            )

        target_doc_id = req.doctor_id if req.doctor_id is not None else rec.recommended_doctor_id
        if target_doc_id != rec.recommended_doctor_id:
            if not req.patient_approved_alternative_doctor:
                raise ConflictError(
                    "Switching from recommended doctor requires explicit patient approval",
                    "ALTERNATIVE_DOCTOR_APPROVAL_REQUIRED",
                )
            rec_doc = self.doc_service.get_doctor(rec.recommended_doctor_id)
            alt_doc = self.doc_service.get_doctor(target_doc_id)
            if custom_lowercase(alt_doc.specialization) != custom_lowercase(rec_doc.specialization):
                raise ConflictError(
                    f"Alternative doctor must match recommended specialization ({rec_doc.specialization})",
                    "DIFFERENT_SPECIALIZATION",
                )

        is_outside_window = req.appointment_date > rec.recommended_date
        appt = self.book_appointment(
            AppointmentCreate(
                patient_id=rec.patient_id,
                doctor_id=target_doc_id,
                branch_id=req.branch_id,
                appointment_date=req.appointment_date,
                appointment_time=req.appointment_time,
            ),
            actor=actor,
            follow_up_id=rec.id,
            booking_type="FOLLOW_UP",
            is_outside_window=is_outside_window,
            commit=False,
        )
        rec.status = "BOOKED"
        rec.booked_appointment_id = appt.id
        self.db.commit()
        return appt

    def get_appointment(self, appointment_id: str) -> Appointment:
        appt = self.appt_repo.get_by_id(appointment_id)
        if appt is None:
            raise NotFoundError("Appointment not found", "APPOINTMENT_NOT_FOUND")
        return appt

    def _authorize_patient_or_staff(self, appt: Appointment, actor: User) -> None:
        if actor.role in ("ADMIN", "RECEPTIONIST", "DOCTOR"):
            return
        patient = self.patient_repo.get_by_user_id(actor.id)
        if patient is None or patient.id != appt.patient_id:
            raise ForbiddenError("Patients can only manage their own appointments", "FORBIDDEN")

    def reschedule_appointment(
        self, appointment_id: str, req: AppointmentReschedule, actor: User
    ) -> Appointment:
        appt = self.get_appointment(appointment_id)
        self._authorize_patient_or_staff(appt, actor)
        if appt.status not in ("SCHEDULED", "REQUIRES_REASSIGNMENT"):
            raise UnprocessableError(
                f"Cannot reschedule appointment in {appt.status} state", "INVALID_STATE_TRANSITION"
            )

        target_branch = req.branch_id if req.branch_id is not None else appt.branch_id
        doctor = self.doc_service.get_doctor(appt.doctor_id)
        self._validate_slot_and_patient(
            appt.patient_id,
            doctor,
            target_branch,
            req.appointment_date,
            req.appointment_time,
            ignore_appointment_id=appt.id,
        )

        prev = {"date": appt.appointment_date, "time": appt.appointment_time, "branch": appt.branch_id}
        appt.branch_id = target_branch
        appt.appointment_date = req.appointment_date
        appt.appointment_time = req.appointment_time
        appt.status = "SCHEDULED"

        if appt.follow_up_id is not None:
            fu = self.fu_repo.get_by_id(appt.follow_up_id)
            if fu is not None:
                appt.is_outside_recommended_window = req.appointment_date > fu.recommended_date

        self.audit.record(
            actor.id,
            "APPOINTMENT_RESCHEDULED",
            "APPOINTMENT",
            appt.id,
            previous_value=prev,
            new_value={"date": appt.appointment_date, "time": appt.appointment_time, "branch": appt.branch_id},
        )
        self.notifier.send(
            NotificationPayload(
                notification_type="APPOINTMENT_RESCHEDULED",
                patient_id=appt.patient_id,
                message=f"Appointment {appt.appointment_code} rescheduled to {appt.appointment_date} {appt.appointment_time}.",
                is_essential=True,
            )
        )
        self.db.commit()
        self.db.refresh(appt)
        return appt

    def cancel_appointment(self, appointment_id: str, req: AppointmentCancel, actor: User) -> Appointment:
        appt = self.get_appointment(appointment_id)
        self._authorize_patient_or_staff(appt, actor)

        if appt.status in ("COMPLETED", "CANCELLED", "NO_SHOW", "IN_CONSULTATION", "TRANSFERRED_OUT"):
            raise UnprocessableError(
                f"Cannot cancel appointment in {appt.status} state", "INVALID_STATE_TRANSITION"
            )

        if actor.role == "PATIENT":
            cfg = self.branch_repo.get_settings(appt.branch_id)
            cutoff_mins = cfg.cancel_cutoff_mins if cfg is not None else 120
            slot_dt = datetime.strptime(f"{appt.appointment_date} {appt.appointment_time}", "%Y-%m-%d %H:%M")
            diff_mins = (slot_dt - self._now_naive()).total_seconds() / 60.0
            if diff_mins < cutoff_mins:
                raise ForbiddenError(
                    f"Self-cancellation is not permitted within {cutoff_mins} mins of slot; contact Receptionist",
                    "CANCELLATION_CUTOFF_PASSED",
                )

        prev_status = appt.status
        appt.status = "CANCELLED"

        if appt.follow_up_id is not None:
            fu = self.fu_repo.get_by_id(appt.follow_up_id)
            if fu is not None and fu.status == "BOOKED" and fu.booked_appointment_id == appt.id:
                fu.status = "RECOMMENDED"
                fu.booked_appointment_id = None

        q_entry = self.queue_repo.get_by_appointment(appt.id)
        if q_entry is not None and q_entry.queue_status == "WAITING":
            q_entry.queue_status = "REMOVED"
            q_entry.queue_position = 0
            self.queue_service.wait_service.recalculate_doctor_queue(appt.branch_id, appt.doctor_id)

        self.audit.record(
            actor.id,
            "APPOINTMENT_CANCELLED",
            "APPOINTMENT",
            appt.id,
            previous_value=prev_status,
            new_value="CANCELLED",
            reason=req.reason,
        )
        self.notifier.send(
            NotificationPayload(
                notification_type="APPOINTMENT_CANCELLED",
                patient_id=appt.patient_id,
                message=f"Appointment {appt.appointment_code} has been cancelled.",
                is_essential=True,
            )
        )
        self.db.commit()
        self.db.refresh(appt)
        return appt

    def check_in(self, appointment_id: str, req: CheckInRequest, actor: User) -> dict:
        if actor.role not in ("RECEPTIONIST", "ADMIN", "DOCTOR"):
            raise ForbiddenError("Only clinic staff can check in patients", "FORBIDDEN")

        appt = self.get_appointment(appointment_id)

        now_check = self._now_naive()
        # Multi-branch validation: Appointment booked at Branch A is NOT valid at Branch B
        if req.checkin_branch_id != appt.branch_id:
            booked_branch = self.branch_repo.get_by_id(appt.branch_id)
            branch_name = booked_branch.branch_name if booked_branch is not None else appt.branch_id
            slot_dt_check = datetime.strptime(f"{appt.appointment_date} {appt.appointment_time}", "%Y-%m-%d %H:%M")
            cfg_check = self.branch_repo.get_settings(appt.branch_id)
            grace_check = cfg_check.no_show_grace_mins if cfg_check is not None else 15
            elapsed_check = (now_check - slot_dt_check).total_seconds() / 60.0
            within_grace = elapsed_check <= grace_check
            remaining_grace = int(grace_check - elapsed_check) if within_grace else 0
            if remaining_grace < 0:
                remaining_grace = 0
            alt_slots: list[str] = []
            if self.branch_repo.get_by_id(req.checkin_branch_id) is not None:
                alt_slots = self.doc_service.get_available_slots(
                    appt.doctor_id, req.checkin_branch_id, appt.appointment_date
                )
            raise ConflictError(
                f"Appointment is NOT valid at this branch; booked at '{branch_name}'. "
                "Guide patient to booked branch or invoke transfer-branch.",
                "BRANCH_MISMATCH",
                {
                    "bookedBranchId": appt.branch_id,
                    "checkinBranchId": req.checkin_branch_id,
                    "appointmentId": appt.id,
                    "withinGracePeriod": within_grace,
                    "remainingGraceMins": remaining_grace,
                    "guidedRedirectAvailable": within_grace,
                    "suggestedAlternateBranchSlots": alt_slots,
                },
            )

        if appt.status in ("CHECKED_IN", "WAITING", "IN_CONSULTATION"):
            raise ConflictError("Patient is already checked in", "DUPLICATE_CHECK_IN")
        if appt.status != "SCHEDULED":
            raise UnprocessableError(
                f"Cannot check in appointment in {appt.status} state", "INVALID_STATE_TRANSITION"
            )

        now = now_check
        slot_dt = datetime.strptime(f"{appt.appointment_date} {appt.appointment_time}", "%Y-%m-%d %H:%M")
        cfg = self.branch_repo.get_settings(appt.branch_id)
        early_window = cfg.early_checkin_window_mins if cfg is not None else 30
        grace_mins = cfg.no_show_grace_mins if cfg is not None else 15

        delta_mins = (now - slot_dt).total_seconds() / 60.0
        if delta_mins < -early_window:
            raise BadRequestError(
                f"Too early for check-in; window opens {early_window} mins before {appt.appointment_time}",
                "EARLY_CHECK_IN_WINDOW",
            )
        if delta_mins > grace_mins:
            raise UnprocessableError(
                f"Arrival exceeds {grace_mins}-min grace period; register as WALK_IN or reschedule",
                "GRACE_PERIOD_EXCEEDED",
            )

        if delta_mins > 0:
            appt.is_late_arrival = True

        appt.status = "WAITING"
        q_entry = self.queue_service.add_checked_in_appointment(appt, now, priority_level="NORMAL")
        self.audit.record(actor.id, "PATIENT_CHECKED_IN", "APPOINTMENT", appt.id, new_value="WAITING")
        self.notifier.send(
            NotificationPayload(
                notification_type="CHECK_IN_CONFIRMED",
                patient_id=appt.patient_id,
                message=(
                    f"Checked in for {appt.appointment_code}. Queue position: #{q_entry.queue_position}, "
                    f"Est wait: {q_entry.estimated_wait_mins} mins."
                ),
                is_essential=True,
            )
        )
        self.db.commit()
        return {
            "appointmentId": appt.id,
            "status": appt.status,
            "isLateArrival": appt.is_late_arrival,
            "queueEntryId": q_entry.id,
            "queuePosition": q_entry.queue_position,
            "estimatedWaitMins": q_entry.estimated_wait_mins,
        }

    def transfer_branch(self, appointment_id: str, req: TransferBranchRequest, actor: User) -> dict:
        """Atomically release Branch A's slot (TRANSFERRED_OUT) and book/walk-in at Branch B."""
        if actor.role not in ("RECEPTIONIST", "ADMIN", "DOCTOR"):
            raise ForbiddenError("Only clinic staff can transfer appointments across branches", "FORBIDDEN")

        orig_appt = self.get_appointment(appointment_id)
        if orig_appt.status not in ("SCHEDULED", "REQUIRES_REASSIGNMENT"):
            raise UnprocessableError(
                f"Cannot transfer appointment in {orig_appt.status} state", "INVALID_STATE_TRANSITION"
            )
        if req.target_branch_id == orig_appt.branch_id:
            raise BadRequestError("Target branch matches current branch", "SAME_BRANCH")
        if self.branch_repo.get_by_id(req.target_branch_id) is None:
            raise NotFoundError("Target branch not found", "BRANCH_NOT_FOUND")

        orig_doc = self.doc_service.get_doctor(orig_appt.doctor_id)
        target_doc: Doctor | None = None
        if req.target_doctor_id is not None:
            target_doc = self.doc_service.get_doctor(req.target_doctor_id)
            if not target_doc.is_active or target_doc.availability_status == "UNAVAILABLE":
                raise ConflictError("Target doctor is unavailable", "DOCTOR_UNAVAILABLE")
            target_schedules = self.doc_repo.get_schedules(target_doc.id, branch_id=req.target_branch_id)
            if len(target_schedules) == 0:
                raise ConflictError(
                    "Target doctor does not have a schedule at the target branch",
                    "DOCTOR_NOT_AT_TARGET_BRANCH",
                )
        else:
            branch_docs = self.doc_repo.list_doctors(
                specialization=orig_doc.specialization,
                available_only=True,
                branch_id=req.target_branch_id,
            )
            if len(branch_docs) == 0:
                raise ConflictError(
                    f"No available {orig_doc.specialization} specialist at target branch",
                    "NO_SPECIALIST_AT_TARGET_BRANCH",
                )
            target_doc = branch_docs[0]

        orig_appt.status = "TRANSFERRED_OUT"
        self.audit.record(
            actor.id,
            "APPOINTMENT_TRANSFERRED_OUT",
            "APPOINTMENT",
            orig_appt.id,
            previous_value=orig_appt.branch_id,
            new_value=req.target_branch_id,
            reason=req.reason,
        )
        self.notifier.send(
            NotificationPayload(
                notification_type="APPOINTMENT_TRANSFERRED_OUT",
                user_id=orig_doc.user_id,
                message=(
                    f"Appointment {orig_appt.appointment_code} ({orig_appt.appointment_date} "
                    f"{orig_appt.appointment_time}) was transferred to another branch; slot released."
                ),
                is_essential=True,
            )
        )
        self.notifier.send(
            NotificationPayload(
                notification_type="APPOINTMENT_TRANSFERRED",
                patient_id=orig_appt.patient_id,
                message=(
                    f"Your appointment {orig_appt.appointment_code} has been transferred to branch "
                    f"{req.target_branch_id} with {target_doc.full_name}."
                ),
                is_essential=True,
            )
        )

        now = self._now_naive()
        if req.as_walk_in:
            new_code = "TRF-" + now.strftime("%Y%m%d%H%M%S") + "-" + str(uuid.uuid4())[:4]
            new_appt = Appointment(
                appointment_code=new_code,
                patient_id=orig_appt.patient_id,
                doctor_id=target_doc.id,
                branch_id=req.target_branch_id,
                follow_up_id=orig_appt.follow_up_id,
                appointment_date=now.strftime("%Y-%m-%d"),
                appointment_time=now.strftime("%H:%M"),
                expected_duration_mins=target_doc.consultation_duration_mins,
                status="WAITING",
                booking_type="WALK_IN",
            )
            self.appt_repo.create(new_appt)
            q_entry = self.queue_service.add_checked_in_appointment(new_appt, now, priority_level="WALK_IN")
            if orig_appt.follow_up_id is not None:
                fu = self.fu_repo.get_by_id(orig_appt.follow_up_id)
                if fu is not None:
                    fu.booked_appointment_id = new_appt.id
            self.db.commit()
            return {
                "transferredFromAppointmentId": orig_appt.id,
                "newAppointmentId": new_appt.id,
                "targetBranchId": req.target_branch_id,
                "targetDoctorId": target_doc.id,
                "queueEntryId": q_entry.id,
                "queuePosition": q_entry.queue_position,
                "estimatedWaitMins": q_entry.estimated_wait_mins,
            }

        target_date = req.appointment_date if req.appointment_date is not None else orig_appt.appointment_date
        if req.appointment_time is None:
            slots = self.doc_service.get_available_slots(target_doc.id, req.target_branch_id, target_date)
            if len(slots) == 0:
                self.db.rollback()
                raise ConflictError("No available slots at target branch", "NO_SLOTS_AT_TARGET_BRANCH")
            target_time = slots[0]
        else:
            target_time = req.appointment_time

        new_appt = self.book_appointment(
            AppointmentCreate(
                patient_id=orig_appt.patient_id,
                doctor_id=target_doc.id,
                branch_id=req.target_branch_id,
                appointment_date=target_date,
                appointment_time=target_time,
            ),
            actor=actor,
            follow_up_id=orig_appt.follow_up_id,
            booking_type=orig_appt.booking_type,
            commit=False,
        )
        if orig_appt.follow_up_id is not None:
            fu = self.fu_repo.get_by_id(orig_appt.follow_up_id)
            if fu is not None:
                fu.booked_appointment_id = new_appt.id
        self.db.commit()
        return {
            "transferredFromAppointmentId": orig_appt.id,
            "newAppointmentId": new_appt.id,
            "targetBranchId": req.target_branch_id,
            "targetDoctorId": target_doc.id,
            "appointmentDate": new_appt.appointment_date,
            "appointmentTime": new_appt.appointment_time,
        }
