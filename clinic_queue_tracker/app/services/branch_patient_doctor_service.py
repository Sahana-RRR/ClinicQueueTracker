"""Services for Branch, Patient, and Doctor management (multi-branch aware)."""

from datetime import datetime
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.models.domain_models import (
    Branch,
    ClinicSettings,
    Doctor,
    DoctorLeaveBreak,
    DoctorSchedule,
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
    PatientCreate,
    PatientUpdate,
)
from app.services.audit_service import AuditLogService
from app.utils.custom_algorithms import (
    custom_trim,
    has_interval_overlap,
    minutes_to_time,
    normalize_email,
    time_to_minutes,
)
from app.utils.exceptions import BadRequestError, ConflictError, NotFoundError
from app.utils.security import hash_password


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
        flagged_count = 0
        removed_from_queue = 0
        idx = 0
        while idx < len(active_appts):
            appt = active_appts[idx]
            appt.status = "REQUIRES_REASSIGNMENT"
            flagged_count = flagged_count + 1
            q_entry = self.queue_repo.get_by_appointment(appt.id)
            if q_entry is not None and q_entry.queue_status == "WAITING":
                q_entry.queue_status = "REMOVED"
                q_entry.queue_position = 0
                q_entry.estimated_wait_mins = 0
                removed_from_queue = removed_from_queue + 1
            if notifier is not None:
                alt_note = (
                    f" You may transfer to {alt_branch_name}."
                    if alt_branch_name != ""
                    else " Please contact reception to transfer to another branch."
                )
                notifier.send(
                    NotificationPayload(
                        notification_type="BRANCH_CLOSED_REASSIGNMENT",
                        patient_id=appt.patient_id,
                        message=(
                            f"{branch.branch_name} is temporarily closed ({req.reason}). "
                            f"Your appointment {appt.appointment_code} requires reassignment."
                            + alt_note
                        ),
                        is_essential=True,
                    )
                )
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

        # Follow-up original consultations authorized for viewer_doctor_id
        authorized_cons_ids: list[str] = []
        if viewer_doctor_id is not None:
            fu_auth_idx = 0
            while fu_auth_idx < len(follow_ups):
                fu_row = follow_ups[fu_auth_idx]
                if fu_row.recommended_doctor_id == viewer_doctor_id:
                    authorized_cons_ids.append(fu_row.original_consultation_id)
                fu_auth_idx = fu_auth_idx + 1

        appt_list: list[dict] = []
        idx = 0
        while idx < len(appointments):
            a = appointments[idx]
            appt_list.append(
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

        cons_list: list[dict] = []
        c_idx = 0
        while c_idx < len(consultations):
            c = consultations[c_idx]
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
            if include_clinical_notes:
                can_view_notes = viewer_doctor_id is None or c.doctor_id == viewer_doctor_id
                if not can_view_notes:
                    a_idx = 0
                    while a_idx < len(authorized_cons_ids):
                        if authorized_cons_ids[a_idx] == c.id:
                            can_view_notes = True
                            break
                        a_idx = a_idx + 1
                if can_view_notes:
                    item["outcomeNotes"] = c.outcome_notes
            cons_list.append(item)
            c_idx = c_idx + 1

        fu_list: list[dict] = []
        f_idx = 0
        while f_idx < len(follow_ups):
            fu = follow_ups[f_idx]
            fu_list.append(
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
            f_idx = f_idx + 1

        return {
            "patientId": patient.id,
            "fullName": patient.full_name,
            "appointments": appt_list,
            "consultations": cons_list,
            "followUps": fu_list,
        }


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

        if req.branch_id is not None:
            if self.branch_repo.get_by_id(req.branch_id) is None:
                raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")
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
    ) -> list[Doctor]:
        return self.doc_repo.list_doctors(
            specialization=specialization,
            available_only=available_only,
            branch_id=branch_id,
        )

    def add_schedule(self, doctor_id: str, req: DoctorScheduleCreate, actor_id: str) -> DoctorSchedule:
        self.get_doctor(doctor_id)
        if self.branch_repo.get_by_id(req.branch_id) is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")
        if time_to_minutes(req.start_time) >= time_to_minutes(req.end_time):
            raise BadRequestError("Schedule start_time must be before end_time", "INVALID_SCHEDULE")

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
            if (req.branch_id is None or a.branch_id == req.branch_id) and a.status in (
                "SCHEDULED",
                "CHECKED_IN",
                "WAITING",
            ):
                st = time_to_minutes(a.appointment_time)
                en = st + a.expected_duration_mins
                overlaps = is_full_day or has_interval_overlap(st, en, leave_interval, buffer_mins=0)
                if overlaps:
                    a.status = "REQUIRES_REASSIGNMENT"
                    flagged_count = flagged_count + 1
                    q_entry = self.queue_repo.get_by_appointment(a.id)
                    if q_entry is not None and q_entry.queue_status == "WAITING":
                        q_entry.queue_status = "REMOVED"
                        q_entry.queue_position = 0
                        q_entry.estimated_wait_mins = 0
                        removed_from_queue = removed_from_queue + 1
                    if self.notifier is not None:
                        self.notifier.send(
                            NotificationPayload(
                                notification_type="DOCTOR_LEAVE_REASSIGNMENT",
                                patient_id=a.patient_id,
                                message=(
                                    f"{doc.full_name} is on leave/break on {req.leave_date}. "
                                    f"Your appointment {a.appointment_code} ({a.appointment_time}) "
                                    "requires reassignment or rebooking."
                                ),
                                is_essential=True,
                            )
                        )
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

    def update_availability(
        self, doctor_id: str, req: DoctorAvailabilityUpdate, actor_id: str
    ) -> dict:
        doc = self.get_doctor(doctor_id)
        prev = doc.availability_status
        doc.availability_status = req.availability_status

        flagged_count = 0
        removed_from_queue_count = 0
        if req.availability_status == "UNAVAILABLE":
            appts = self.appt_repo.list_by_doctor(doctor_id)
            idx = 0
            while idx < len(appts):
                a = appts[idx]
                if (req.branch_id is None or a.branch_id == req.branch_id) and a.status in (
                    "SCHEDULED",
                    "CHECKED_IN",
                    "WAITING",
                ):
                    a.status = "REQUIRES_REASSIGNMENT"
                    flagged_count = flagged_count + 1
                    q_entry = self.queue_repo.get_by_appointment(a.id)
                    if q_entry is not None and q_entry.queue_status == "WAITING":
                        q_entry.queue_status = "REMOVED"
                        q_entry.queue_position = 0
                        q_entry.estimated_wait_mins = 0
                        removed_from_queue_count = removed_from_queue_count + 1
                    if self.notifier is not None:
                        self.notifier.send(
                            NotificationPayload(
                                notification_type="DOCTOR_UNAVAILABLE_REASSIGNMENT",
                                patient_id=a.patient_id,
                                message=(
                                    f"{doc.full_name} is temporarily unavailable. Your appointment "
                                    f"{a.appointment_code} ({a.appointment_date} {a.appointment_time}) "
                                    "requires reassignment or rebooking."
                                ),
                                is_essential=True,
                            )
                        )
                idx = idx + 1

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
        self.audit.record(actor_id, "DOCTOR_DEACTIVATED", "DOCTOR", doctor_id)
        self.db.commit()
        return {"doctorId": doc.id, "isActive": False, "historicalRecordsRetained": True}

    def get_available_slots(self, doctor_id: str, branch_id: str, target_date: str) -> list[str]:
        doc = self.get_doctor(doctor_id)
        if not doc.is_active or doc.availability_status == "UNAVAILABLE":
            return []
        if self.branch_repo.get_by_id(branch_id) is None:
            raise NotFoundError("Branch not found", "BRANCH_NOT_FOUND")

        parsed_date = datetime.strptime(target_date, "%Y-%m-%d").date()
        weekday = parsed_date.weekday()

        schedules = self.doc_repo.get_schedules(doctor_id, branch_id=branch_id)
        matching_sched: DoctorSchedule | None = None
        s_idx = 0
        while s_idx < len(schedules):
            if schedules[s_idx].day_of_week == weekday and schedules[s_idx].is_working_day:
                matching_sched = schedules[s_idx]
                break
            s_idx = s_idx + 1

        if matching_sched is None:
            return []

        leaves = self.doc_repo.get_leaves_for_date(doctor_id, target_date)
        blocked_intervals: list[tuple[int, int]] = []
        l_idx = 0
        while l_idx < len(leaves):
            lv = leaves[l_idx]
            if lv.branch_id is not None and lv.branch_id != branch_id:
                l_idx = l_idx + 1
                continue
            if lv.start_time is None or lv.end_time is None:
                return []  # Full day leave
            blocked_intervals.append((time_to_minutes(lv.start_time), time_to_minutes(lv.end_time)))
            l_idx = l_idx + 1

        active_appts = self.appt_repo.get_active_for_doctor_on_date(branch_id, doctor_id, target_date)
        a_idx = 0
        while a_idx < len(active_appts):
            ap = active_appts[a_idx]
            st = time_to_minutes(ap.appointment_time)
            blocked_intervals.append((st, st + ap.expected_duration_mins))
            a_idx = a_idx + 1

        cfg = self.branch_repo.get_settings(branch_id)
        clinic_open = time_to_minutes(cfg.clinic_open_time) if cfg is not None else 540
        clinic_close = time_to_minutes(cfg.clinic_close_time) if cfg is not None else 1200

        sched_start = time_to_minutes(matching_sched.start_time)
        sched_end = time_to_minutes(matching_sched.end_time)
        effective_start = sched_start if sched_start > clinic_open else clinic_open
        effective_end = sched_end if sched_end < clinic_close else clinic_close

        duration = doc.consultation_duration_mins
        slots: list[str] = []
        cursor = effective_start
        while cursor + duration <= effective_end:
            if not has_interval_overlap(cursor, cursor + duration, blocked_intervals, buffer_mins=0):
                slots.append(minutes_to_time(cursor))
            cursor = cursor + duration
        return slots
