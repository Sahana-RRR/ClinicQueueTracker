"""Services for Branch, Patient, and Doctor management (multi-branch aware)."""

from datetime import datetime, timedelta
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.models.domain_models import (
    Branch,
    ClinicSettings,
    Doctor,
    DoctorLeaveBreak,
    DoctorSchedule,
    DoctorScheduleOverride,
    Patient,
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
    BranchCloseRequest,
    BranchCreate,
    BranchSettingsUpdate,
    DoctorAvailabilityUpdate,
    DoctorBreakCreate,
    DoctorCreate,
    DoctorScheduleCreate,
    DoctorScheduleOverrideCreate,
    PatientCreate,
    PatientUpdate,
)
from app.services.audit_service import AuditLogService
from app.services.clinic_helpers import remove_waiting_queue_entry
from app.utils.constants import (
    DEFAULT_CLINIC_CLOSE_MINS,
    DEFAULT_CLINIC_OPEN_MINS,
    DEFAULT_CROSS_BRANCH_TRAVEL_BUFFER_MINS,
    MIN_BOOKING_LEAD_TIME_MINS,
    REASSIGNABLE_APPOINTMENT_STATUSES,
)
from app.utils.custom_algorithms import (
    custom_trim,
    has_interval_overlap,
    list_contains,
    minutes_to_time,
    normalize_email,
    time_to_minutes,
)
from app.utils.exceptions import BadRequestError, ConflictError, NotFoundError
from app.utils.security import hash_password
from app.utils.time_utils import clinic_now_naive, parse_iso_date


def _flag_and_notify_reassignment(
    queue_repo: QueueRepository,
    notifier: INotificationService | None,
    appt,
    notification_type: str,
    message: str,
) -> bool:
    """Flag an appointment REQUIRES_REASSIGNMENT, clear WAITING queue entry, and notify."""
    appt.status = "REQUIRES_REASSIGNMENT"
    removed = remove_waiting_queue_entry(queue_repo, appt.id)
    if notifier is not None:
        notifier.send(
            NotificationPayload(
                notification_type=notification_type,
                patient_id=appt.patient_id,
                message=message,
                is_essential=True,
            )
        )
    return removed


class BranchService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = BranchRepository(db)
        self.appt_repo = AppointmentRepository(db)
        self.queue_repo = QueueRepository(db)
        self.audit = AuditLogService(db)

    def create_branch(self, req: BranchCreate) -> dict:
        existing = self.repo.get_by_code(req.branch_code)
        if existing is not None:
            raise ConflictError("Branch code already exists", "BRANCH_EXISTS")

        branch = Branch(
            branch_code=custom_trim(req.branch_code),
            branch_name=custom_trim(req.branch_name),
            address=custom_trim(req.address),
        )
        self.repo.create(branch)
        cfg = ClinicSettings(
            branch_id=branch.id,
            clinic_open_time=req.clinic_open_time,
            clinic_close_time=req.clinic_close_time,
            no_show_grace_mins=req.no_show_grace_mins,
            early_checkin_window_mins=req.early_checkin_window_mins,
            cancel_cutoff_mins=req.cancel_cutoff_mins,
            cross_branch_travel_buffer_mins=req.cross_branch_travel_buffer_mins,
        )
        self.repo.save_settings(cfg)
        self.db.commit()
        return {
            "branchId": branch.id,
            "branchCode": branch.branch_code,
            "branchName": branch.branch_name,
            "address": branch.address,
        }

    def list_branches(self) -> list[Branch]:
        return self.repo.list_all()

    def get_settings(self, branch_id: str) -> ClinicSettings:
        branch = self.repo.get_by_id(branch_id)
        if branch is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")
        cfg = self.repo.get_settings(branch_id)
        if cfg is None:
            cfg = ClinicSettings(branch_id=branch_id)
            self.repo.save_settings(cfg)
            self.db.commit()
        return cfg

    def update_settings(self, branch_id: str, req: BranchSettingsUpdate) -> ClinicSettings:
        cfg = self.get_settings(branch_id)
        if req.clinic_open_time is not None:
            cfg.clinic_open_time = req.clinic_open_time
        if req.clinic_close_time is not None:
            cfg.clinic_close_time = req.clinic_close_time
        if req.no_show_grace_mins is not None:
            cfg.no_show_grace_mins = req.no_show_grace_mins
        if req.early_checkin_window_mins is not None:
            cfg.early_checkin_window_mins = req.early_checkin_window_mins
        if req.cancel_cutoff_mins is not None:
            cfg.cancel_cutoff_mins = req.cancel_cutoff_mins
        if req.cross_branch_travel_buffer_mins is not None:
            cfg.cross_branch_travel_buffer_mins = req.cross_branch_travel_buffer_mins
        if req.follow_up_validity_days is not None:
            cfg.follow_up_validity_days = req.follow_up_validity_days
        if req.wait_notify_threshold_mins is not None:
            cfg.wait_notify_threshold_mins = req.wait_notify_threshold_mins
        self.db.commit()
        self.db.refresh(cfg)
        return cfg

    def close_branch(
        self,
        branch_id: str,
        req: BranchCloseRequest,
        actor_id: str,
        notifier: INotificationService | None = None,
    ) -> dict:
        branch = self.repo.get_by_id(branch_id)
        if branch is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")
        if not branch.is_active:
            raise ConflictError("Branch is already closed", "BRANCH_ALREADY_CLOSED")

        alt_branch_name = ""
        if req.target_branch_id is not None:
            if req.target_branch_id == branch_id:
                raise BadRequestError("Alternate branch must differ from closed branch", "SAME_BRANCH")
            alt_branch = self.repo.get_by_id(req.target_branch_id)
            if alt_branch is None or not alt_branch.is_active:
                raise NotFoundError("Alternate branch not found or inactive", "BRANCH_NOT_FOUND")
            alt_branch_name = alt_branch.branch_name

        branch.is_active = False
        active_appts = self.appt_repo.list_active_by_branch(branch_id)
        alt_note = (
            f" You may transfer to {alt_branch_name}."
            if alt_branch_name != ""
            else " Please contact reception to transfer to another branch."
        )
        flagged_count = 0
        removed_from_queue = 0
        idx = 0
        while idx < len(active_appts):
            appt = active_appts[idx]
            message = (
                f"{branch.branch_name} is temporarily closed ({req.reason}). "
                f"Your appointment {appt.appointment_code} requires reassignment."
                + alt_note
            )
            if _flag_and_notify_reassignment(
                self.queue_repo, notifier, appt, "BRANCH_CLOSED_REASSIGNMENT", message
            ):
                removed_from_queue = removed_from_queue + 1
            flagged_count = flagged_count + 1
            idx = idx + 1

        self.audit.record(
            actor_id,
            "BRANCH_CLOSED",
            "BRANCH",
            branch.id,
            previous_value={"isActive": True},
            new_value={
                "isActive": False,
                "flaggedAppointments": flagged_count,
                "removedFromQueue": removed_from_queue,
                "suggestedAlternateBranchId": req.target_branch_id,
            },
            reason=req.reason,
        )
        self.db.commit()
        return {
            "branchId": branch.id,
            "isActive": False,
            "flaggedAppointments": flagged_count,
            "removedFromQueue": removed_from_queue,
            "suggestedAlternateBranchId": req.target_branch_id,
        }


class PatientService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = PatientRepository(db)
        self.appt_repo = AppointmentRepository(db)
        self.cons_repo = ConsultationRepository(db)
        self.fu_repo = FollowUpRepository(db)
        self.audit = AuditLogService(db)

    def register_patient(self, req: PatientCreate, actor_id: str | None = None) -> Patient:
        existing_phone = self.repo.get_by_phone(custom_trim(req.phone))
        if existing_phone is not None:
            raise ConflictError(
                "Patient already exists with this phone number",
                "DUPLICATE_PATIENT",
                {"existingPatientId": existing_phone.id},
            )
        clean_email = normalize_email(str(req.email)) if req.email is not None else None
        if clean_email is not None:
            existing_email = self.repo.get_by_email(clean_email)
            if existing_email is not None:
                raise ConflictError(
                    "Patient already exists with this email",
                    "DUPLICATE_PATIENT",
                    {"existingPatientId": existing_email.id},
                )

        patient = Patient(
            full_name=custom_trim(req.full_name),
            age=req.age,
            phone=custom_trim(req.phone),
            email=clean_email,
            allow_nonessential_notifications=req.allow_nonessential_notifications,
        )
        self.repo.create(patient)
        self.audit.record(actor_id, "PATIENT_CREATED", "PATIENT", patient.id)
        self.db.commit()
        return patient

    def get_patient(self, patient_id: str) -> Patient:
        patient = self.repo.get_by_id(patient_id)
        if patient is None:
            raise NotFoundError("Patient record not found", "PATIENT_NOT_FOUND")
        return patient

    def search_patients(self, query_text: str) -> list[Patient]:
        return self.repo.search(query_text)

    def update_patient(self, patient_id: str, req: PatientUpdate, actor_id: str | None = None) -> Patient:
        patient = self.get_patient(patient_id)
        if req.full_name is not None:
            patient.full_name = custom_trim(req.full_name)
        if req.age is not None:
            patient.age = req.age
        if req.phone is not None:
            trimmed = custom_trim(req.phone)
            other = self.repo.get_by_phone(trimmed)
            if other is not None and other.id != patient.id:
                raise ConflictError("Phone number belongs to another patient", "DUPLICATE_PHONE")
            patient.phone = trimmed
        if req.email is not None:
            clean_email = normalize_email(str(req.email))
            other_e = self.repo.get_by_email(clean_email)
            if other_e is not None and other_e.id != patient.id:
                raise ConflictError("Email belongs to another patient", "DUPLICATE_EMAIL")
            patient.email = clean_email
        if req.allow_nonessential_notifications is not None:
            patient.allow_nonessential_notifications = req.allow_nonessential_notifications
        self.audit.record(actor_id, "PATIENT_UPDATED", "PATIENT", patient.id)
        self.db.commit()
        self.db.refresh(patient)
        return patient

    def get_history(
        self,
        patient_id: str,
        include_clinical_notes: bool = True,
        viewer_doctor_id: str | None = None,
    ) -> dict:
        patient = self.get_patient(patient_id)
        appointments = self.appt_repo.list_by_patient(patient_id)
        consultations = self.cons_repo.list_by_patient(patient_id)
        follow_ups = self.fu_repo.list_by_patient(patient_id)
        authorized_cons_ids = self._referred_consultation_ids(follow_ups, viewer_doctor_id)

        return {
            "patientId": patient.id,
            "fullName": patient.full_name,
            "appointments": self._serialize_appointments(appointments),
            "consultations": self._serialize_consultations(
                consultations, include_clinical_notes, viewer_doctor_id, authorized_cons_ids
            ),
            "followUps": self._serialize_follow_ups(follow_ups),
        }

    def _referred_consultation_ids(
        self, follow_ups: list, viewer_doctor_id: str | None
    ) -> list[str]:
        if viewer_doctor_id is None:
            return []
        ids: list[str] = []
        idx = 0
        while idx < len(follow_ups):
            if follow_ups[idx].recommended_doctor_id == viewer_doctor_id:
                ids.append(follow_ups[idx].original_consultation_id)
            idx = idx + 1
        return ids

    def _serialize_appointments(self, appointments: list) -> list[dict]:
        output: list[dict] = []
        idx = 0
        while idx < len(appointments):
            a = appointments[idx]
            output.append(
                {
                    "appointmentId": a.id,
                    "appointmentCode": a.appointment_code,
                    "branchId": a.branch_id,
                    "doctorId": a.doctor_id,
                    "date": a.appointment_date,
                    "time": a.appointment_time,
                    "status": a.status,
                    "bookingType": a.booking_type,
                }
            )
            idx = idx + 1
        return output

    def _serialize_consultations(
        self,
        consultations: list,
        include_clinical_notes: bool,
        viewer_doctor_id: str | None,
        authorized_cons_ids: list[str],
    ) -> list[dict]:
        output: list[dict] = []
        idx = 0
        while idx < len(consultations):
            c = consultations[idx]
            item = {
                "consultationId": c.id,
                "appointmentId": c.appointment_id,
                "branchId": c.branch_id,
                "doctorId": c.doctor_id,
                "startedAt": c.started_at.isoformat(),
                "endedAt": c.ended_at.isoformat() if c.ended_at is not None else None,
                "actualDurationMins": c.actual_duration_mins,
                "delayMins": c.delay_mins,
                "status": c.status,
            }
            if include_clinical_notes and self._can_view_consultation_notes(
                c, viewer_doctor_id, authorized_cons_ids
            ):
                item["outcomeNotes"] = c.outcome_notes
            output.append(item)
            idx = idx + 1
        return output

    def _can_view_consultation_notes(
        self, cons, viewer_doctor_id: str | None, authorized_cons_ids: list[str]
    ) -> bool:
        if viewer_doctor_id is None or cons.doctor_id == viewer_doctor_id:
            return True
        return list_contains(authorized_cons_ids, cons.id)

    def _serialize_follow_ups(self, follow_ups: list) -> list[dict]:
        output: list[dict] = []
        idx = 0
        while idx < len(follow_ups):
            fu = follow_ups[idx]
            output.append(
                {
                    "followUpId": fu.id,
                    "originalConsultationId": fu.original_consultation_id,
                    "recommendedDoctorId": fu.recommended_doctor_id,
                    "recommendedDate": fu.recommended_date,
                    "status": fu.status,
                    "bookedAppointmentId": fu.booked_appointment_id,
                    "actualVisitDate": fu.actual_visit_date,
                }
            )
            idx = idx + 1
        return output


class DoctorService:
    def __init__(self, db: Session, notifier: INotificationService | None = None) -> None:
        self.db = db
        self.notifier = notifier
        self.doc_repo = DoctorRepository(db)
        self.user_repo = UserRepository(db)
        self.branch_repo = BranchRepository(db)
        self.appt_repo = AppointmentRepository(db)
        self.queue_repo = QueueRepository(db)
        self.audit = AuditLogService(db)

    def register_doctor(self, req: DoctorCreate, actor_id: str) -> dict:
        clean_email = normalize_email(str(req.email))
        if self.user_repo.get_by_email(clean_email) is not None:
            raise ConflictError("Doctor email already exists", "EMAIL_EXISTS")

        user = User(
            home_branch_id=req.branch_id,
            name=custom_trim(req.name),
            email=clean_email,
            password_hash=hash_password(req.password),
            role="DOCTOR",
            is_active=True,
        )
        self.user_repo.create(user)

        doc = Doctor(
            user_id=user.id,
            full_name=user.name,
            specialization=custom_trim(req.specialization),
            consultation_duration_mins=req.consultation_duration_mins,
            availability_status="AVAILABLE",
            is_active=True,
        )
        self.doc_repo.create(doc)

        if (req.start_time is None) != (req.end_time is None):
            raise BadRequestError(
                "Provide both start_time and end_time for an initial shift, or leave both blank to add shifts later",
                "INVALID_SCHEDULE",
            )

        if req.branch_id is not None:
            if self.branch_repo.get_by_id(req.branch_id) is None:
                raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")
            if req.start_time is not None and req.end_time is not None:
                if time_to_minutes(req.start_time) >= time_to_minutes(req.end_time):
                    raise BadRequestError(
                        "Schedule start_time must be before end_time", "INVALID_SCHEDULE"
                    )
                day = 0
                while day <= 6:
                    sched = DoctorSchedule(
                        doctor_id=doc.id,
                        branch_id=req.branch_id,
                        day_of_week=day,
                        start_time=req.start_time,
                        end_time=req.end_time,
                        is_working_day=(day != 6),
                    )
                    self.doc_repo.add_schedule(sched)
                    day = day + 1

        self.audit.record(actor_id, "DOCTOR_REGISTERED", "DOCTOR", doc.id)
        self.db.commit()
        return {
            "doctorId": doc.id,
            "userId": user.id,
            "name": doc.full_name,
            "specialization": doc.specialization,
            "consultationDurationMins": doc.consultation_duration_mins,
            "availabilityStatus": doc.availability_status,
        }

    def get_doctor(self, doctor_id: str) -> Doctor:
        doc = self.doc_repo.get_by_id(doctor_id)
        if doc is None:
            raise NotFoundError("Doctor not found", "DOCTOR_NOT_FOUND")
        return doc

    def list_doctors(
        self,
        specialization: str | None = None,
        available_only: bool = False,
        branch_id: str | None = None,
        include_inactive: bool = False,
    ) -> list[Doctor]:
        return self.doc_repo.list_doctors(
            specialization=specialization,
            available_only=available_only,
            branch_id=branch_id,
            include_inactive=include_inactive,
        )

    def list_schedules(
        self, doctor_id: str, branch_id: str | None = None
    ) -> list[DoctorSchedule]:
        """Return at most one active shift per (branch_id, day_of_week), keeping the latest row."""
        self.get_doctor(doctor_id)
        rows = self.doc_repo.get_schedules(doctor_id, branch_id=branch_id)
        latest_by_key: dict[tuple[str, int], DoctorSchedule] = {}
        ordered_keys: list[tuple[str, int]] = []
        idx = 0
        while idx < len(rows):
            sched = rows[idx]
            key = (sched.branch_id, sched.day_of_week)
            if key not in latest_by_key:
                ordered_keys.append(key)
            latest_by_key[key] = sched
            idx = idx + 1

        deduped: list[DoctorSchedule] = []
        k_idx = 0
        while k_idx < len(ordered_keys):
            deduped.append(latest_by_key[ordered_keys[k_idx]])
            k_idx = k_idx + 1
        return deduped

    def _travel_gap_mins(self, branch_a_id: str, branch_b_id: str) -> int:
        cfg_a = self.branch_repo.get_settings(branch_a_id)
        cfg_b = self.branch_repo.get_settings(branch_b_id)
        gap_a = (
            cfg_a.cross_branch_travel_buffer_mins
            if cfg_a is not None
            else DEFAULT_CROSS_BRANCH_TRAVEL_BUFFER_MINS
        )
        gap_b = (
            cfg_b.cross_branch_travel_buffer_mins
            if cfg_b is not None
            else DEFAULT_CROSS_BRANCH_TRAVEL_BUFFER_MINS
        )
        larger = gap_a if gap_a >= gap_b else gap_b
        if larger >= DEFAULT_CROSS_BRANCH_TRAVEL_BUFFER_MINS:
            return larger
        return DEFAULT_CROSS_BRANCH_TRAVEL_BUFFER_MINS

    def _day_label(self, day_of_week: int) -> str:
        names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        if 0 <= day_of_week and day_of_week <= 6:
            return names[day_of_week]
        return f"day {day_of_week}"

    def _check_shift_gap_conflict(
        self,
        new_start: str,
        new_end: str,
        other_branch_id: str,
        other_start: str,
        other_end: str,
        target_branch_id: str,
        when_label: str,
    ) -> None:
        gap = self._travel_gap_mins(target_branch_id, other_branch_id)
        s1 = time_to_minutes(new_start)
        e1 = time_to_minutes(new_end)
        s2 = time_to_minutes(other_start)
        e2 = time_to_minutes(other_end)
        if s1 < e2 + gap and s2 < e1 + gap:
            other_branch = self.branch_repo.get_by_id(other_branch_id)
            branch_label = other_branch.branch_name if other_branch is not None else "another branch"
            raise ConflictError(
                f"Shift {new_start}-{new_end} on {when_label} conflicts with "
                f"{branch_label} ({other_start}-{other_end}). "
                f"Shifts at different branches cannot overlap and must have at least a {gap}-minute gap.",
                "CROSS_BRANCH_SHIFT_CONFLICT",
            )

    def _ensure_no_cross_branch_shift_conflict(
        self,
        doctor_id: str,
        branch_id: str,
        day_of_week: int,
        start_time: str,
        end_time: str,
    ) -> None:
        existing = self.list_schedules(doctor_id)
        when_label = self._day_label(day_of_week)
        idx = 0
        while idx < len(existing):
            other = existing[idx]
            if (
                other.branch_id != branch_id
                and other.day_of_week == day_of_week
                and other.is_working_day
            ):
                self._check_shift_gap_conflict(
                    start_time,
                    end_time,
                    other.branch_id,
                    other.start_time,
                    other.end_time,
                    branch_id,
                    when_label,
                )
            idx = idx + 1

    def _ensure_no_cross_branch_override_conflict(
        self,
        doctor_id: str,
        branch_id: str,
        override_date: str,
        start_time: str,
        end_time: str,
    ) -> None:
        dow = parse_iso_date(override_date).weekday()
        # Collect effective shift per other branch: override takes precedence over weekly schedule
        effective_by_branch: dict[str, tuple[bool, str | None, str | None]] = {}
        weekly = self.list_schedules(doctor_id)
        idx = 0
        while idx < len(weekly):
            s = weekly[idx]
            if s.branch_id != branch_id and s.day_of_week == dow:
                effective_by_branch[s.branch_id] = (s.is_working_day, s.start_time, s.end_time)
            idx = idx + 1

        overrides = self.doc_repo.get_schedule_overrides(doctor_id, override_date=override_date)
        idx = 0
        while idx < len(overrides):
            ov = overrides[idx]
            if ov.branch_id != branch_id:
                effective_by_branch[ov.branch_id] = (ov.is_working_day, ov.start_time, ov.end_time)
            idx = idx + 1

        for other_branch_id in effective_by_branch:
            is_working, o_start, o_end = effective_by_branch[other_branch_id]
            if is_working and o_start is not None and o_end is not None:
                self._check_shift_gap_conflict(
                    start_time,
                    end_time,
                    other_branch_id,
                    o_start,
                    o_end,
                    branch_id,
                    override_date,
                )

    def add_schedule(self, doctor_id: str, req: DoctorScheduleCreate, actor_id: str) -> DoctorSchedule:
        self.get_doctor(doctor_id)
        if self.branch_repo.get_by_id(req.branch_id) is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")
        if time_to_minutes(req.start_time) >= time_to_minutes(req.end_time):
            raise BadRequestError("Schedule start_time must be before end_time", "INVALID_SCHEDULE")
        if req.is_working_day:
            self._ensure_no_cross_branch_shift_conflict(
                doctor_id, req.branch_id, req.day_of_week, req.start_time, req.end_time
            )

        # Update existing shift for (doctor, branch, day) instead of leaving stale duplicates
        existing_rows = self.doc_repo.get_schedules(doctor_id, branch_id=req.branch_id)
        matches: list[DoctorSchedule] = []
        idx = 0
        while idx < len(existing_rows):
            if existing_rows[idx].day_of_week == req.day_of_week:
                matches.append(existing_rows[idx])
            idx = idx + 1

        if len(matches) > 0:
            sched = matches[0]
            prev = {
                "startTime": sched.start_time,
                "endTime": sched.end_time,
                "isWorkingDay": sched.is_working_day,
            }
            sched.start_time = req.start_time
            sched.end_time = req.end_time
            sched.is_working_day = req.is_working_day
            dup_idx = 1
            while dup_idx < len(matches):
                self.db.delete(matches[dup_idx])
                dup_idx = dup_idx + 1
            self.audit.record(
                actor_id,
                "DOCTOR_SCHEDULE_UPDATED",
                "DOCTOR",
                doctor_id,
                previous_value=prev,
                new_value={
                    "branchId": req.branch_id,
                    "dayOfWeek": req.day_of_week,
                    "startTime": req.start_time,
                    "endTime": req.end_time,
                    "isWorkingDay": req.is_working_day,
                },
            )
            self.db.commit()
            return sched

        sched = DoctorSchedule(
            doctor_id=doctor_id,
            branch_id=req.branch_id,
            day_of_week=req.day_of_week,
            start_time=req.start_time,
            end_time=req.end_time,
            is_working_day=req.is_working_day,
        )
        self.doc_repo.add_schedule(sched)
        self.audit.record(actor_id, "DOCTOR_SCHEDULE_ADDED", "DOCTOR", doctor_id)
        self.db.commit()
        return sched

    def list_schedule_overrides(
        self, doctor_id: str, branch_id: str | None = None
    ) -> list[DoctorScheduleOverride]:
        self.get_doctor(doctor_id)
        return self.doc_repo.get_schedule_overrides(doctor_id, branch_id=branch_id)

    def upsert_schedule_override(
        self, doctor_id: str, req: DoctorScheduleOverrideCreate, actor_id: str
    ) -> dict:
        doc = self.get_doctor(doctor_id)
        if self.branch_repo.get_by_id(req.branch_id) is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")
        try:
            datetime.strptime(req.override_date, "%Y-%m-%d")
        except ValueError as exc:
            raise BadRequestError("override_date must be YYYY-MM-DD", "INVALID_DATE_FORMAT") from exc

        start_val: str | None = None
        end_val: str | None = None
        if req.is_working_day:
            if req.start_time is None or req.end_time is None:
                raise BadRequestError(
                    "Provide both start_time and end_time when working on an override date",
                    "INVALID_SCHEDULE",
                )
            if time_to_minutes(req.start_time) >= time_to_minutes(req.end_time):
                raise BadRequestError("start_time must be before end_time", "INVALID_SCHEDULE")
            start_val = req.start_time
            end_val = req.end_time
            self._ensure_no_cross_branch_override_conflict(
                doctor_id, req.branch_id, req.override_date, start_val, end_val
            )

        existing = self.doc_repo.get_schedule_overrides(
            doctor_id, override_date=req.override_date, branch_id=req.branch_id
        )
        if len(existing) > 0:
            ov = existing[0]
            ov.start_time = start_val
            ov.end_time = end_val
            ov.is_working_day = req.is_working_day
            ov.reason = req.reason
            dup_idx = 1
            while dup_idx < len(existing):
                self.db.delete(existing[dup_idx])
                dup_idx = dup_idx + 1
        else:
            ov = DoctorScheduleOverride(
                doctor_id=doctor_id,
                branch_id=req.branch_id,
                override_date=req.override_date,
                start_time=start_val,
                end_time=end_val,
                is_working_day=req.is_working_day,
                reason=req.reason,
            )
            self.doc_repo.save_schedule_override(ov)

        flagged_count, removed_from_queue = self._flag_appointments_outside_override(
            doc, req.branch_id, req.override_date, req.is_working_day, start_val, end_val
        )
        self.audit.record(
            actor_id,
            "DOCTOR_SCHEDULE_OVERRIDE_SAVED",
            "DOCTOR",
            doctor_id,
            new_value={
                "branchId": req.branch_id,
                "overrideDate": req.override_date,
                "isWorkingDay": req.is_working_day,
                "startTime": start_val,
                "endTime": end_val,
                "flaggedAppointments": flagged_count,
            },
            reason=req.reason,
        )
        self.db.commit()
        return {
            "overrideId": ov.id,
            "doctorId": ov.doctor_id,
            "branchId": ov.branch_id,
            "overrideDate": ov.override_date,
            "startTime": ov.start_time,
            "endTime": ov.end_time,
            "isWorkingDay": ov.is_working_day,
            "reason": ov.reason,
            "flaggedAppointments": flagged_count,
            "removedFromQueue": removed_from_queue,
        }

    def _flag_appointments_outside_override(
        self,
        doc: Doctor,
        branch_id: str,
        override_date: str,
        is_working_day: bool,
        start_time: str | None,
        end_time: str | None,
    ) -> tuple[int, int]:
        appts = self.appt_repo.list_by_doctor(doc.id, appointment_date=override_date)
        new_start = time_to_minutes(start_time) if start_time is not None else 0
        new_end = time_to_minutes(end_time) if end_time is not None else 0
        flagged_count = 0
        removed_from_queue = 0
        idx = 0
        while idx < len(appts):
            a = appts[idx]
            if a.branch_id == branch_id and a.status in REASSIGNABLE_APPOINTMENT_STATUSES:
                st = time_to_minutes(a.appointment_time)
                en = st + a.expected_duration_mins
                outside = (not is_working_day) or st < new_start or en > new_end
                if outside:
                    msg = (
                        f"{doc.full_name}'s shift on {override_date} has changed. "
                        f"Your appointment {a.appointment_code} ({a.appointment_time}) "
                        "requires reassignment or rebooking."
                    )
                    if _flag_and_notify_reassignment(
                        self.queue_repo, self.notifier, a, "DOCTOR_LEAVE_REASSIGNMENT", msg
                    ):
                        removed_from_queue = removed_from_queue + 1
                    flagged_count = flagged_count + 1
            idx = idx + 1
        return flagged_count, removed_from_queue

    def delete_schedule_override(self, doctor_id: str, override_id: str, actor_id: str) -> dict:
        self.get_doctor(doctor_id)
        ov = self.doc_repo.get_schedule_override_by_id(override_id)
        if ov is None or ov.doctor_id != doctor_id:
            raise NotFoundError("Schedule override not found", "OVERRIDE_NOT_FOUND")
        self.db.delete(ov)
        self.audit.record(
            actor_id,
            "DOCTOR_SCHEDULE_OVERRIDE_DELETED",
            "DOCTOR",
            doctor_id,
            previous_value={"overrideDate": ov.override_date, "branchId": ov.branch_id},
        )
        self.db.commit()
        return {"overrideId": override_id, "deleted": True}

    def add_leave_break(self, doctor_id: str, req: DoctorBreakCreate, actor_id: str) -> dict:
        doc = self.get_doctor(doctor_id)
        leave = DoctorLeaveBreak(
            doctor_id=doctor_id,
            branch_id=req.branch_id,
            leave_date=req.leave_date,
            start_time=req.start_time,
            end_time=req.end_time,
            reason=req.reason,
        )
        self.doc_repo.add_leave_break(leave)

        # Flag already-booked/waiting appointments impacted by this leave or break
        is_full_day = req.start_time is None or req.end_time is None
        leave_interval: list[tuple[int, int]] = []
        if not is_full_day and req.start_time is not None and req.end_time is not None:
            leave_interval.append((time_to_minutes(req.start_time), time_to_minutes(req.end_time)))

        appts = self.appt_repo.list_by_doctor(doctor_id, appointment_date=req.leave_date)
        flagged_count = 0
        removed_from_queue = 0
        idx = 0
        while idx < len(appts):
            a = appts[idx]
            if (
                (req.branch_id is None or a.branch_id == req.branch_id)
                and a.status in REASSIGNABLE_APPOINTMENT_STATUSES
            ):
                st = time_to_minutes(a.appointment_time)
                en = st + a.expected_duration_mins
                if is_full_day or has_interval_overlap(st, en, leave_interval, buffer_mins=0):
                    message = (
                        f"{doc.full_name} is on leave/break on {req.leave_date}. "
                        f"Your appointment {a.appointment_code} ({a.appointment_time}) "
                        "requires reassignment or rebooking."
                    )
                    if _flag_and_notify_reassignment(
                        self.queue_repo, self.notifier, a, "DOCTOR_LEAVE_REASSIGNMENT", message
                    ):
                        removed_from_queue = removed_from_queue + 1
                    flagged_count = flagged_count + 1
            idx = idx + 1

        self.audit.record(
            actor_id,
            "DOCTOR_BREAK_LEAVE_ADDED",
            "DOCTOR",
            doctor_id,
            new_value={
                "leaveDate": req.leave_date,
                "flaggedAppointments": flagged_count,
                "removedFromQueue": removed_from_queue,
            },
            reason=req.reason,
        )
        self.db.commit()
        return {
            "leaveId": leave.id,
            "doctorId": leave.doctor_id,
            "leaveDate": leave.leave_date,
            "flaggedAppointments": flagged_count,
            "removedFromQueue": removed_from_queue,
        }

    def _flag_doctor_appointments(
        self,
        doc: Doctor,
        notification_type: str,
        status_phrase: str,
        branch_id: str | None = None,
    ) -> tuple[int, int]:
        flagged_count = 0
        removed_from_queue_count = 0
        appts = self.appt_repo.list_by_doctor(doc.id)
        idx = 0
        while idx < len(appts):
            a = appts[idx]
            if (
                (branch_id is None or a.branch_id == branch_id)
                and a.status in REASSIGNABLE_APPOINTMENT_STATUSES
            ):
                message = (
                    f"{doc.full_name} {status_phrase}. Your appointment "
                    f"on {a.appointment_date} at {a.appointment_time} requires reassignment "
                    "or rebooking with another doctor."
                )
                if _flag_and_notify_reassignment(
                    self.queue_repo,
                    self.notifier,
                    a,
                    notification_type,
                    message,
                ):
                    removed_from_queue_count = removed_from_queue_count + 1
                flagged_count = flagged_count + 1
            idx = idx + 1
        return flagged_count, removed_from_queue_count

    def update_availability(
        self, doctor_id: str, req: DoctorAvailabilityUpdate, actor_id: str
    ) -> dict:
        doc = self.get_doctor(doctor_id)
        prev = doc.availability_status
        doc.availability_status = req.availability_status

        flagged_count = 0
        removed_from_queue_count = 0
        if req.availability_status == "UNAVAILABLE":
            flagged_count, removed_from_queue_count = self._flag_doctor_appointments(
                doc,
                "DOCTOR_UNAVAILABLE_REASSIGNMENT",
                "is temporarily unavailable",
                branch_id=req.branch_id,
            )

        self.audit.record(
            actor_id,
            "DOCTOR_AVAILABILITY_UPDATED",
            "DOCTOR",
            doctor_id,
            previous_value=prev,
            new_value=req.availability_status,
            reason=req.reason,
        )
        self.db.commit()
        return {
            "doctorId": doc.id,
            "availabilityStatus": doc.availability_status,
            "flaggedAppointments": flagged_count,
            "removedFromQueue": removed_from_queue_count,
        }

    def deactivate_doctor(self, doctor_id: str, actor_id: str) -> dict:
        doc = self.get_doctor(doctor_id)
        doc.is_active = False
        doc.availability_status = "UNAVAILABLE"
        user = self.user_repo.get_by_id(doc.user_id)
        if user is not None:
            user.is_active = False

        flagged_count, removed_from_queue_count = self._flag_doctor_appointments(
            doc,
            "DOCTOR_DEACTIVATED_REASSIGNMENT",
            "is no longer available at the clinic",
        )

        self.audit.record(
            actor_id,
            "DOCTOR_DEACTIVATED",
            "DOCTOR",
            doctor_id,
            previous_value={"isActive": True},
            new_value={
                "isActive": False,
                "flaggedAppointments": flagged_count,
                "removedFromQueue": removed_from_queue_count,
            },
        )
        self.db.commit()
        return {
            "doctorId": doc.id,
            "isActive": False,
            "historicalRecordsRetained": True,
            "flaggedAppointments": flagged_count,
            "removedFromQueue": removed_from_queue_count,
        }

    def reactivate_doctor(self, doctor_id: str, actor_id: str) -> dict:
        doc = self.get_doctor(doctor_id)
        doc.is_active = True
        doc.availability_status = "AVAILABLE"
        user = self.user_repo.get_by_id(doc.user_id)
        if user is not None:
            user.is_active = True
        self.audit.record(
            actor_id,
            "DOCTOR_REACTIVATED",
            "DOCTOR",
            doctor_id,
            previous_value={"isActive": False},
            new_value={"isActive": True, "availabilityStatus": "AVAILABLE"},
        )
        self.db.commit()
        return {
            "doctorId": doc.id,
            "isActive": True,
            "availabilityStatus": doc.availability_status,
        }

    def get_available_slots_with_reason(
        self,
        doctor_id: str,
        branch_id: str,
        target_date: str,
        min_lead_mins: int = MIN_BOOKING_LEAD_TIME_MINS,
    ) -> tuple[list[str], str | None]:
        doc = self.get_doctor(doctor_id)
        if not doc.is_active or doc.availability_status == "UNAVAILABLE":
            return [], f"{doc.full_name} is currently unavailable. Please choose another doctor or try again later."
        if self.branch_repo.get_by_id(branch_id) is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")
        try:
            parsed_date = parse_iso_date(target_date)
        except ValueError as exc:
            raise BadRequestError(str(exc), "INVALID_DATE_FORMAT") from exc

        now = clinic_now_naive()
        if parsed_date < now.date():
            return [], "Cannot book an appointment for a previous day. Please select today or a future date."

        matching_sched = self._find_working_schedule(doctor_id, branch_id, target_date)
        if matching_sched is None:
            return [], f"{doc.full_name} is not available on {target_date} at this branch. Please choose another date or branch."

        blocked_intervals = self._collect_blocked_intervals(doctor_id, branch_id, target_date)
        if blocked_intervals is None:
            return [], f"{doc.full_name} is on leave on {target_date}. Please choose another date or doctor."

        start_min, end_min = self._clamp_schedule_to_clinic_hours(branch_id, matching_sched)
        is_today = parsed_date == now.date()
        earliest_today = now + timedelta(minutes=min_lead_mins)
        duration = doc.consultation_duration_mins
        slots: list[str] = []
        had_unblocked_before_lead = False
        cursor = start_min
        while cursor + duration <= end_min:
            too_soon = False
            if is_today:
                slot_dt = datetime(
                    parsed_date.year, parsed_date.month, parsed_date.day, cursor // 60, cursor % 60
                )
                if slot_dt < earliest_today:
                    too_soon = True
            is_free = not has_interval_overlap(
                cursor, cursor + duration, blocked_intervals, buffer_mins=0
            )
            if is_free:
                if too_soon:
                    had_unblocked_before_lead = True
                else:
                    slots.append(minutes_to_time(cursor))
            cursor = cursor + duration

        if len(slots) > 0:
            return slots, None
        if is_today and had_unblocked_before_lead:
            lead_label = "1 hour" if min_lead_mins == 60 else f"{min_lead_mins} minutes"
            return [], (
                f"No bookable slots remaining today (same-day appointments must be booked at least "
                f"{lead_label} in advance). Please select tomorrow or a later date."
            )
        return [], f"All slots on {target_date} are already booked for {doc.full_name} at this branch. Please try another date or doctor."

    def get_available_slots(
        self,
        doctor_id: str,
        branch_id: str,
        target_date: str,
        min_lead_mins: int = MIN_BOOKING_LEAD_TIME_MINS,
    ) -> list[str]:
        slots, _reason = self.get_available_slots_with_reason(
            doctor_id, branch_id, target_date, min_lead_mins=min_lead_mins
        )
        return slots

    def _find_working_schedule(
        self, doctor_id: str, branch_id: str, target_date: str
    ) -> DoctorSchedule | DoctorScheduleOverride | None:
        overrides = self.doc_repo.get_schedule_overrides(
            doctor_id, override_date=target_date, branch_id=branch_id
        )
        if len(overrides) > 0:
            ov = overrides[0]
            if not ov.is_working_day or ov.start_time is None or ov.end_time is None:
                return None
            return ov

        weekday = datetime.strptime(target_date, "%Y-%m-%d").date().weekday()
        schedules = self.doc_repo.get_schedules(doctor_id, branch_id=branch_id)
        latest_match: DoctorSchedule | None = None
        idx = 0
        while idx < len(schedules):
            sched = schedules[idx]
            if sched.day_of_week == weekday and sched.is_working_day:
                latest_match = sched
            idx = idx + 1
        return latest_match

    def _collect_blocked_intervals(
        self, doctor_id: str, branch_id: str, target_date: str
    ) -> list[tuple[int, int]] | None:
        """Return blocked (start, end) minute intervals, or None for full-day leave."""
        blocked: list[tuple[int, int]] = []
        leaves = self.doc_repo.get_leaves_for_date(doctor_id, target_date)
        l_idx = 0
        while l_idx < len(leaves):
            lv = leaves[l_idx]
            if lv.branch_id is None or lv.branch_id == branch_id:
                if lv.start_time is None or lv.end_time is None:
                    return None
                blocked.append((time_to_minutes(lv.start_time), time_to_minutes(lv.end_time)))
            l_idx = l_idx + 1

        active_appts = self.appt_repo.get_active_for_doctor_on_date(branch_id, doctor_id, target_date)
        a_idx = 0
        while a_idx < len(active_appts):
            ap = active_appts[a_idx]
            st = time_to_minutes(ap.appointment_time)
            blocked.append((st, st + ap.expected_duration_mins))
            a_idx = a_idx + 1
        return blocked

    def _clamp_schedule_to_clinic_hours(
        self, branch_id: str, sched: DoctorSchedule
    ) -> tuple[int, int]:
        cfg = self.branch_repo.get_settings(branch_id)
        clinic_open = time_to_minutes(cfg.clinic_open_time) if cfg is not None else DEFAULT_CLINIC_OPEN_MINS
        clinic_close = (
            time_to_minutes(cfg.clinic_close_time) if cfg is not None else DEFAULT_CLINIC_CLOSE_MINS
        )
        sched_start = time_to_minutes(sched.start_time)
        sched_end = time_to_minutes(sched.end_time)
        effective_start = sched_start if sched_start > clinic_open else clinic_open
        effective_end = sched_end if sched_end < clinic_close else clinic_close
        return effective_start, effective_end
