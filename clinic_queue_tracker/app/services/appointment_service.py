"""Appointment booking, validation, multi-branch check-in, transfer, and follow-up booking."""

import uuid
from datetime import datetime, timedelta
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
from app.services.clinic_helpers import (
    authorize_patient_record_access,
    remove_waiting_queue_entry,
    validate_open_follow_up,
)
from app.services.queue_service import QueueManagementService
from app.utils.constants import (
    ALREADY_CHECKED_IN_STATUSES,
    DEFAULT_CANCEL_CUTOFF_MINS,
    DEFAULT_CROSS_BRANCH_TRAVEL_BUFFER_MINS,
    DEFAULT_EARLY_CHECKIN_WINDOW_MINS,
    DEFAULT_GRACE_PERIOD_MINS,
    NON_CANCELLABLE_APPOINTMENT_STATUSES,
    PRIORITY_NORMAL,
    PRIORITY_WALK_IN,
    RESCHEDULABLE_APPOINTMENT_STATUSES,
    STAFF_ROLES,
)
from app.utils.custom_algorithms import (
    custom_lowercase,
    custom_sort_by_key,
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
from app.utils.time_utils import clinic_now_naive, ensure_booking_window, parse_iso_date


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

    def _collect_intervals(
        self, appts: list[Appointment], ignore_appointment_id: str | None
    ) -> list[tuple[int, int]]:
        intervals: list[tuple[int, int]] = []
        idx = 0
        while idx < len(appts):
            appt = appts[idx]
            if ignore_appointment_id is not None and appt.id == ignore_appointment_id:
                idx = idx + 1
                continue
            start_min = time_to_minutes(appt.appointment_time)
            intervals.append((start_min, start_min + appt.expected_duration_mins))
            idx = idx + 1
        return intervals

    def _validate_doctor_cross_branch_overlap(
        self,
        doctor_id: str,
        appt_date: str,
        new_start: int,
        new_end: int,
        ignore_appointment_id: str | None,
    ) -> None:
        doc_appts = self.appt_repo.get_active_for_doctor_all_branches_on_date(doctor_id, appt_date)
        doc_intervals = self._collect_intervals(doc_appts, ignore_appointment_id)
        if has_interval_overlap(new_start, new_end, doc_intervals, buffer_mins=0):
            raise ConflictError(
                "Doctor already has an overlapping appointment at this time (same or another branch)",
                "DOCTOR_OVERLAP_CONFLICT",
            )

    def _validate_patient_overlap_and_travel_buffer(
        self,
        patient_id: str,
        branch_id: str,
        appt_date: str,
        new_start: int,
        new_end: int,
        ignore_appointment_id: str | None,
    ) -> None:
        cfg = self.branch_repo.get_settings(branch_id)
        travel_buffer = (
            cfg.cross_branch_travel_buffer_mins
            if cfg is not None
            else DEFAULT_CROSS_BRANCH_TRAVEL_BUFFER_MINS
        )
        patient_appts = self.appt_repo.get_active_for_patient_on_date(patient_id, appt_date)
        same_branch: list[Appointment] = []
        diff_branch: list[Appointment] = []
        idx = 0
        while idx < len(patient_appts):
            pa = patient_appts[idx]
            if pa.branch_id == branch_id:
                same_branch.append(pa)
            else:
                diff_branch.append(pa)
            idx = idx + 1

        if has_interval_overlap(
            new_start, new_end, self._collect_intervals(same_branch, ignore_appointment_id), buffer_mins=0
        ):
            raise ConflictError(
                "Patient already has an overlapping appointment at this time",
                "PATIENT_OVERLAP_CONFLICT",
            )
        if has_interval_overlap(
            new_start,
            new_end,
            self._collect_intervals(diff_branch, ignore_appointment_id),
            buffer_mins=travel_buffer,
        ):
            raise ConflictError(
                f"Cross-branch multispecialty appointments must leave at least {travel_buffer} mins travel buffer",
                "CROSS_BRANCH_TRAVEL_BUFFER_CONFLICT",
            )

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

        ensure_booking_window(appt_date, appt_time, self._now_naive())

        available_slots = self.doc_service.get_available_slots(doctor.id, branch_id, appt_date)
        if not list_contains(available_slots, appt_time):
            raise ConflictError(
                "Requested slot is unavailable, outside branch schedule, or on doctor leave/break",
                "SLOT_UNAVAILABLE",
                {"availableSlots": available_slots},
            )

        new_start = time_to_minutes(appt_time)
        new_end = new_start + doctor.consultation_duration_mins
        self._validate_doctor_cross_branch_overlap(
            doctor.id, appt_date, new_start, new_end, ignore_appointment_id
        )
        self._validate_patient_overlap_and_travel_buffer(
            patient_id, branch_id, appt_date, new_start, new_end, ignore_appointment_id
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
                    f"Appointment confirmed with {doctor.full_name} on {appt.appointment_date} "
                    f"at {appt.appointment_time}."
                ),
                is_essential=True,
            )
        )
        if commit:
            self.db.commit()
        return appt

    def book_follow_up(self, follow_up_id: str, req: FollowUpBookRequest, actor: User) -> Appointment:
        rec = validate_open_follow_up(
            self.fu_repo, follow_up_id, req.appointment_date, action_label="book"
        )
        authorize_patient_record_access(
            self.patient_repo, actor, rec.patient_id, "Patients can only book their own follow-ups"
        )

        target_doc_id = self._resolve_follow_up_doctor(rec, req)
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

    def _resolve_follow_up_doctor(self, rec, req: FollowUpBookRequest) -> str:
        target_doc_id = req.doctor_id if req.doctor_id is not None else rec.recommended_doctor_id
        if target_doc_id == rec.recommended_doctor_id:
            return target_doc_id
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
        return target_doc_id

    def get_appointment(self, appointment_id: str) -> Appointment:
        appt = self.appt_repo.get_by_id(appointment_id)
        if appt is None:
            raise NotFoundError("Appointment not found", "APPOINTMENT_NOT_FOUND")
        return appt

    def _serialize_appointment_row(self, appt: Appointment) -> dict:
        patient = self.patient_repo.get_by_id(appt.patient_id)
        doctor = self.doc_repo.get_by_id(appt.doctor_id)
        branch = self.branch_repo.get_by_id(appt.branch_id)
        q_entry = self.queue_repo.get_by_appointment(appt.id)
        return {
            "appointmentId": appt.id,
            "patientId": appt.patient_id,
            "patientName": patient.full_name if patient is not None else "Unknown",
            "patientPhone": patient.phone if patient is not None else "",
            "doctorId": appt.doctor_id,
            "doctorName": doctor.full_name if doctor is not None else "Unknown",
            "specialization": doctor.specialization if doctor is not None else "",
            "branchId": appt.branch_id,
            "branchName": branch.branch_name if branch is not None else "",
            "appointmentDate": appt.appointment_date,
            "appointmentTime": appt.appointment_time,
            "bookingType": appt.booking_type,
            "status": appt.status,
            "isLateArrival": appt.is_late_arrival,
            "queueEntryId": q_entry.id if q_entry is not None else None,
            "queuePosition": q_entry.queue_position if q_entry is not None else None,
            "priorityLevel": q_entry.priority_level if q_entry is not None else None,
            "queueStatus": q_entry.queue_status if q_entry is not None else None,
            "estimatedWaitMins": q_entry.estimated_wait_mins if q_entry is not None else None,
            "arrivalTime": q_entry.arrival_time.isoformat() if q_entry is not None else None,
            "rejoinCount": q_entry.rejoin_count if q_entry is not None else 0,
        }

    def list_appointments_for_day(
        self,
        appointment_date: str,
        branch_id: str | None = None,
        doctor_id: str | None = None,
    ) -> list[dict]:
        rows = self.appt_repo.list_by_date(appointment_date, branch_id=branch_id)
        filtered: list[Appointment] = []
        idx = 0
        while idx < len(rows):
            appt = rows[idx]
            if doctor_id is None or appt.doctor_id == doctor_id:
                filtered.append(appt)
            idx = idx + 1

        ordered = custom_sort_by_key(
            filtered,
            lambda a: (a.appointment_time, a.created_at),
            descending=False,
        )
        out: list[dict] = []
        idx = 0
        while idx < len(ordered):
            out.append(self._serialize_appointment_row(ordered[idx]))
            idx = idx + 1
        return out

    def list_upcoming_appointments(
        self,
        start_date: str,
        days: int = 7,
        branch_id: str | None = None,
        doctor_id: str | None = None,
    ) -> dict:
        start_dt = parse_iso_date(start_date)
        end_dt = start_dt + timedelta(days=days - 1)
        end_date = end_dt.isoformat()
        rows = self.appt_repo.list_by_date_range(start_date, end_date, branch_id=branch_id)

        filtered: list[Appointment] = []
        idx = 0
        while idx < len(rows):
            appt = rows[idx]
            if doctor_id is None or appt.doctor_id == doctor_id:
                filtered.append(appt)
            idx = idx + 1

        ordered = custom_sort_by_key(
            filtered,
            lambda a: (a.appointment_date, a.appointment_time, a.created_at),
            descending=False,
        )

        counts_by_date: dict[str, dict[str, int]] = {}
        day_idx = 0
        while day_idx < days:
            d_str = (start_dt + timedelta(days=day_idx)).isoformat()
            counts_by_date[d_str] = {"total": 0, "booked": 0}
            day_idx = day_idx + 1

        serialized: list[dict] = []
        total_booked = 0
        idx = 0
        while idx < len(ordered):
            appt = ordered[idx]
            item = self._serialize_appointment_row(appt)
            serialized.append(item)
            bucket = counts_by_date.get(appt.appointment_date)
            if bucket is not None:
                bucket["total"] = bucket["total"] + 1
                if appt.status == "SCHEDULED":
                    bucket["booked"] = bucket["booked"] + 1
                    total_booked = total_booked + 1
            idx = idx + 1

        daily_summary: list[dict] = []
        day_idx = 0
        while day_idx < days:
            d_str = (start_dt + timedelta(days=day_idx)).isoformat()
            bucket = counts_by_date[d_str]
            daily_summary.append(
                {
                    "date": d_str,
                    "totalCount": bucket["total"],
                    "bookedCount": bucket["booked"],
                }
            )
            day_idx = day_idx + 1

        return {
            "startDate": start_date,
            "endDate": end_date,
            "days": days,
            "totalUpcomingBooked": total_booked,
            "dailySummary": daily_summary,
            "appointments": serialized,
        }

    def _authorize_patient_or_staff(self, appt: Appointment, actor: User) -> None:
        if actor.role in STAFF_ROLES:
            return
        authorize_patient_record_access(
            self.patient_repo, actor, appt.patient_id, "Patients can only manage their own appointments"
        )

    def _require_staff(self, actor: User, message: str) -> None:
        if actor.role not in STAFF_ROLES:
            raise ForbiddenError(message, "FORBIDDEN")

    def reschedule_appointment(
        self, appointment_id: str, req: AppointmentReschedule, actor: User
    ) -> Appointment:
        appt = self.get_appointment(appointment_id)
        self._authorize_patient_or_staff(appt, actor)
        if appt.status not in RESCHEDULABLE_APPOINTMENT_STATUSES:
            raise UnprocessableError(
                f"Cannot reschedule appointment in {appt.status} state", "INVALID_STATE_TRANSITION"
            )
        if actor.role == "PATIENT" and appt.status == "SCHEDULED":
            cfg = self.branch_repo.get_settings(appt.branch_id)
            grace_mins = cfg.no_show_grace_mins if cfg is not None else DEFAULT_GRACE_PERIOD_MINS
            slot_dt = datetime.strptime(f"{appt.appointment_date} {appt.appointment_time}", "%Y-%m-%d %H:%M")
            elapsed_mins = (self._now_naive() - slot_dt).total_seconds() / 60.0
            if elapsed_mins > grace_mins:
                raise ForbiddenError(
                    "This appointment slot has already passed and can no longer be rescheduled. "
                    "Please book a new appointment or contact Receptionist.",
                    "RESCHEDULE_CUTOFF_PASSED",
                )

        target_branch = req.branch_id if req.branch_id is not None else appt.branch_id
        current_doc = self.doc_service.get_doctor(appt.doctor_id)
        doctor = self._resolve_reschedule_doctor(current_doc, req.doctor_id)
        self._validate_slot_and_patient(
            appt.patient_id,
            doctor,
            target_branch,
            req.appointment_date,
            req.appointment_time,
            ignore_appointment_id=appt.id,
        )

        prev = {
            "date": appt.appointment_date,
            "time": appt.appointment_time,
            "branch": appt.branch_id,
            "doctorId": appt.doctor_id,
        }
        appt.branch_id = target_branch
        appt.doctor_id = doctor.id
        appt.expected_duration_mins = doctor.consultation_duration_mins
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
            new_value={
                "date": appt.appointment_date,
                "time": appt.appointment_time,
                "branch": appt.branch_id,
                "doctorId": appt.doctor_id,
            },
        )
        self.notifier.send(
            NotificationPayload(
                notification_type="APPOINTMENT_RESCHEDULED",
                patient_id=appt.patient_id,
                message=(
                    f"Appointment rescheduled with {doctor.full_name} to {appt.appointment_date} "
                    f"at {appt.appointment_time}."
                ),
                is_essential=True,
            )
        )
        self.db.commit()
        self.db.refresh(appt)
        return appt

    def _resolve_reschedule_doctor(self, current_doc: Doctor, target_doctor_id: str | None) -> Doctor:
        if target_doctor_id is None or target_doctor_id == current_doc.id:
            return current_doc
        target_doc = self.doc_service.get_doctor(target_doctor_id)
        if not target_doc.is_active or target_doc.availability_status != "AVAILABLE":
            raise ConflictError("Selected doctor is not available", "DOCTOR_UNAVAILABLE")
        if custom_lowercase(target_doc.specialization) != custom_lowercase(current_doc.specialization):
            raise ConflictError(
                f"Rescheduled doctor must be in the same department ({current_doc.specialization})",
                "DIFFERENT_SPECIALIZATION",
            )
        return target_doc

    def cancel_appointment(self, appointment_id: str, req: AppointmentCancel, actor: User) -> Appointment:
        appt = self.get_appointment(appointment_id)
        self._authorize_patient_or_staff(appt, actor)
        if appt.status in NON_CANCELLABLE_APPOINTMENT_STATUSES:
            raise UnprocessableError(
                f"Cannot cancel appointment in {appt.status} state", "INVALID_STATE_TRANSITION"
            )
        if actor.role == "PATIENT":
            self._enforce_cancel_cutoff(appt)

        prev_status = appt.status
        appt.status = "CANCELLED"
        self._reopen_follow_up_on_cancel(appt)
        if remove_waiting_queue_entry(self.queue_repo, appt.id):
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
        doc_for_msg = self.doc_repo.get_by_id(appt.doctor_id)
        doc_label = doc_for_msg.full_name if doc_for_msg is not None else "your doctor"
        self.notifier.send(
            NotificationPayload(
                notification_type="APPOINTMENT_CANCELLED",
                patient_id=appt.patient_id,
                message=(
                    f"Appointment with {doc_label} on {appt.appointment_date} "
                    f"at {appt.appointment_time} has been cancelled."
                ),
                is_essential=True,
            )
        )
        self.db.commit()
        self.db.refresh(appt)
        return appt

    def _enforce_cancel_cutoff(self, appt: Appointment) -> None:
        cfg = self.branch_repo.get_settings(appt.branch_id)
        cutoff_mins = cfg.cancel_cutoff_mins if cfg is not None else DEFAULT_CANCEL_CUTOFF_MINS
        slot_dt = datetime.strptime(f"{appt.appointment_date} {appt.appointment_time}", "%Y-%m-%d %H:%M")
        diff_mins = (slot_dt - self._now_naive()).total_seconds() / 60.0
        if diff_mins < cutoff_mins:
            raise ForbiddenError(
                f"Self-cancellation is not permitted within {cutoff_mins} mins of slot; contact Receptionist",
                "CANCELLATION_CUTOFF_PASSED",
            )

    def _reopen_follow_up_on_cancel(self, appt: Appointment) -> None:
        if appt.follow_up_id is None:
            return
        fu = self.fu_repo.get_by_id(appt.follow_up_id)
        if fu is not None and fu.status == "BOOKED" and fu.booked_appointment_id == appt.id:
            fu.status = "RECOMMENDED"
            fu.booked_appointment_id = None

    def check_in(self, appointment_id: str, req: CheckInRequest, actor: User) -> dict:
        self._require_staff(actor, "Only clinic staff can check in patients")
        appt = self.get_appointment(appointment_id)
        now = self._now_naive()

        if req.checkin_branch_id != appt.branch_id:
            self._raise_branch_mismatch(appt, req.checkin_branch_id, now)
        if appt.status in ALREADY_CHECKED_IN_STATUSES:
            raise ConflictError("Patient is already checked in", "DUPLICATE_CHECK_IN")
        if appt.status != "SCHEDULED":
            raise UnprocessableError(
                f"Cannot check in appointment in {appt.status} state", "INVALID_STATE_TRANSITION"
            )

        delta_mins = self._validate_checkin_window(appt, now)
        if delta_mins > 0:
            appt.is_late_arrival = True

        appt.status = "WAITING"
        q_entry = self.queue_service.add_checked_in_appointment(appt, now, priority_level=PRIORITY_NORMAL)
        self.audit.record(actor.id, "PATIENT_CHECKED_IN", "APPOINTMENT", appt.id, new_value="WAITING")
        doc_for_msg = self.doc_repo.get_by_id(appt.doctor_id)
        doc_label = doc_for_msg.full_name if doc_for_msg is not None else "your doctor"
        self.notifier.send(
            NotificationPayload(
                notification_type="CHECK_IN_CONFIRMED",
                patient_id=appt.patient_id,
                message=(
                    f"Checked in for your appointment with {doc_label}. "
                    f"Queue position: #{q_entry.queue_position}, "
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

    def _raise_branch_mismatch(
        self, appt: Appointment, checkin_branch_id: str, now: datetime
    ) -> None:
        booked_branch = self.branch_repo.get_by_id(appt.branch_id)
        branch_name = booked_branch.branch_name if booked_branch is not None else appt.branch_id
        slot_dt = datetime.strptime(f"{appt.appointment_date} {appt.appointment_time}", "%Y-%m-%d %H:%M")
        cfg = self.branch_repo.get_settings(appt.branch_id)
        grace_mins = cfg.no_show_grace_mins if cfg is not None else DEFAULT_GRACE_PERIOD_MINS
        elapsed = (now - slot_dt).total_seconds() / 60.0
        within_grace = elapsed <= grace_mins
        remaining_grace = int(grace_mins - elapsed) if within_grace else 0
        if remaining_grace < 0:
            remaining_grace = 0
        alt_slots: list[str] = []
        if self.branch_repo.get_by_id(checkin_branch_id) is not None:
            alt_slots = self.doc_service.get_available_slots(
                appt.doctor_id, checkin_branch_id, appt.appointment_date
            )
        raise ConflictError(
            f"Appointment is NOT valid at this branch; booked at '{branch_name}'. "
            "Guide patient to booked branch or invoke transfer-branch.",
            "BRANCH_MISMATCH",
            {
                "bookedBranchId": appt.branch_id,
                "checkinBranchId": checkin_branch_id,
                "appointmentId": appt.id,
                "withinGracePeriod": within_grace,
                "remainingGraceMins": remaining_grace,
                "guidedRedirectAvailable": within_grace,
                "suggestedAlternateBranchSlots": alt_slots,
            },
        )

    def _validate_checkin_window(self, appt: Appointment, now: datetime) -> float:
        slot_dt = datetime.strptime(f"{appt.appointment_date} {appt.appointment_time}", "%Y-%m-%d %H:%M")
        cfg = self.branch_repo.get_settings(appt.branch_id)
        early_window = (
            cfg.early_checkin_window_mins if cfg is not None else DEFAULT_EARLY_CHECKIN_WINDOW_MINS
        )
        grace_mins = cfg.no_show_grace_mins if cfg is not None else DEFAULT_GRACE_PERIOD_MINS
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
        return delta_mins

    def transfer_branch(self, appointment_id: str, req: TransferBranchRequest, actor: User) -> dict:
        """Atomically release Branch A's slot (TRANSFERRED_OUT) and book/walk-in at Branch B."""
        self._require_staff(actor, "Only clinic staff can transfer appointments across branches")
        orig_appt = self.get_appointment(appointment_id)
        if orig_appt.status not in RESCHEDULABLE_APPOINTMENT_STATUSES:
            raise UnprocessableError(
                f"Cannot transfer appointment in {orig_appt.status} state", "INVALID_STATE_TRANSITION"
            )
        if req.target_branch_id == orig_appt.branch_id:
            raise BadRequestError("Target branch matches current branch", "SAME_BRANCH")
        if self.branch_repo.get_by_id(req.target_branch_id) is None:
            raise NotFoundError("Target branch not found", "BRANCH_NOT_FOUND")

        orig_doc = self.doc_service.get_doctor(orig_appt.doctor_id)
        target_doc = self._resolve_transfer_target_doctor(orig_doc, req)

        orig_appt.status = "TRANSFERRED_OUT"
        self._notify_transfer(orig_appt, orig_doc, target_doc, req, actor)

        now = self._now_naive()
        if req.as_walk_in:
            return self._transfer_as_walk_in(orig_appt, target_doc, req.target_branch_id, now)
        return self._transfer_as_scheduled(orig_appt, target_doc, req, actor)

    def _resolve_transfer_target_doctor(
        self, orig_doc: Doctor, req: TransferBranchRequest
    ) -> Doctor:
        if req.target_doctor_id is not None:
            target_doc = self.doc_service.get_doctor(req.target_doctor_id)
            if not target_doc.is_active or target_doc.availability_status == "UNAVAILABLE":
                raise ConflictError("Target doctor is unavailable", "DOCTOR_UNAVAILABLE")
            if len(self.doc_repo.get_schedules(target_doc.id, branch_id=req.target_branch_id)) == 0:
                raise ConflictError(
                    "Target doctor does not have a schedule at the target branch",
                    "DOCTOR_NOT_AT_TARGET_BRANCH",
                )
            return target_doc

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
        return branch_docs[0]

    def _notify_transfer(
        self,
        orig_appt: Appointment,
        orig_doc: Doctor,
        target_doc: Doctor,
        req: TransferBranchRequest,
        actor: User,
    ) -> None:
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

    def _relink_follow_up_appointment(self, follow_up_id: str | None, new_appt_id: str) -> None:
        if follow_up_id is None:
            return
        fu = self.fu_repo.get_by_id(follow_up_id)
        if fu is not None:
            fu.booked_appointment_id = new_appt_id

    def _transfer_as_walk_in(
        self, orig_appt: Appointment, target_doc: Doctor, target_branch_id: str, now: datetime
    ) -> dict:
        new_code = "TRF-" + now.strftime("%Y%m%d%H%M%S") + "-" + str(uuid.uuid4())[:4]
        new_appt = Appointment(
            appointment_code=new_code,
            patient_id=orig_appt.patient_id,
            doctor_id=target_doc.id,
            branch_id=target_branch_id,
            follow_up_id=orig_appt.follow_up_id,
            appointment_date=now.strftime("%Y-%m-%d"),
            appointment_time=now.strftime("%H:%M"),
            expected_duration_mins=target_doc.consultation_duration_mins,
            status="WAITING",
            booking_type="WALK_IN",
        )
        self.appt_repo.create(new_appt)
        q_entry = self.queue_service.add_checked_in_appointment(
            new_appt, now, priority_level=PRIORITY_WALK_IN
        )
        self._relink_follow_up_appointment(orig_appt.follow_up_id, new_appt.id)
        self.db.commit()
        return {
            "transferredFromAppointmentId": orig_appt.id,
            "newAppointmentId": new_appt.id,
            "targetBranchId": target_branch_id,
            "targetDoctorId": target_doc.id,
            "queueEntryId": q_entry.id,
            "queuePosition": q_entry.queue_position,
            "estimatedWaitMins": q_entry.estimated_wait_mins,
        }

    def _transfer_as_scheduled(
        self,
        orig_appt: Appointment,
        target_doc: Doctor,
        req: TransferBranchRequest,
        actor: User,
    ) -> dict:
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
        self._relink_follow_up_appointment(orig_appt.follow_up_id, new_appt.id)
        self.db.commit()
        return {
            "transferredFromAppointmentId": orig_appt.id,
            "newAppointmentId": new_appt.id,
            "targetBranchId": req.target_branch_id,
            "targetDoctorId": target_doc.id,
            "appointmentDate": new_appt.appointment_date,
            "appointmentTime": new_appt.appointment_time,
        }
