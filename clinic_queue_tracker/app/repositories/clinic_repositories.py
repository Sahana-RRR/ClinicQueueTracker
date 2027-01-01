"""Repository layer encapsulating all SQLAlchemy queries and persistence operations."""

from datetime import datetime
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.domain_models import (
    Appointment,
    AuditLog,
    Branch,
    ClinicSettings,
    Consultation,
    Doctor,
    DoctorLeaveBreak,
    DoctorSchedule,
    DoctorScheduleOverride,
    FollowUpRecommendation,
    NotificationRecord,
    Patient,
    QueueEntry,
    User,
)
from app.utils.constants import (
    ACTIVE_CONSULTATION_STATUSES,
    ACTIVE_QUEUE_STATUSES,
    INACTIVE_DOCTOR_SLOT_STATUSES,
    INACTIVE_PATIENT_SLOT_STATUSES,
    PENDING_FOLLOW_UP_STATUSES,
    REASSIGNABLE_APPOINTMENT_STATUSES,
)
from app.utils.custom_algorithms import (
    custom_contains_ignore_case,
    custom_sort_by_key,
    list_contains,
)


def _exclude_statuses(rows: list, excluded: tuple[str, ...]) -> list:
    """Return items whose status is not present in excluded."""
    result: list = []
    idx = 0
    while idx < len(rows):
        if rows[idx].status not in excluded:
            result.append(rows[idx])
        idx = idx + 1
    return result


class BranchRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, branch: Branch) -> Branch:
        self.db.add(branch)
        self.db.flush()
        return branch

    def get_by_id(self, branch_id: str) -> Branch | None:
        return self.db.get(Branch, branch_id)

    def get_by_code(self, branch_code: str) -> Branch | None:
        stmt = select(Branch).where(Branch.branch_code == branch_code)
        return self.db.execute(stmt).scalar_one_or_none()

    def list_all(self) -> list[Branch]:
        return list(self.db.execute(select(Branch)).scalars().all())

    def get_settings(self, branch_id: str) -> ClinicSettings | None:
        stmt = select(ClinicSettings).where(ClinicSettings.branch_id == branch_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def save_settings(self, settings_obj: ClinicSettings) -> ClinicSettings:
        self.db.add(settings_obj)
        self.db.flush()
        return settings_obj


class UserRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, user: User) -> User:
        self.db.add(user)
        self.db.flush()
        return user

    def get_by_id(self, user_id: str) -> User | None:
        return self.db.get(User, user_id)

    def get_by_email(self, email: str) -> User | None:
        stmt = select(User).where(User.email == email)
        return self.db.execute(stmt).scalar_one_or_none()

    def list_by_role(self, role: str) -> list[User]:
        stmt = select(User).where(User.role == role)
        return list(self.db.execute(stmt).scalars().all())


class PatientRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, patient: Patient) -> Patient:
        self.db.add(patient)
        self.db.flush()
        return patient

    def get_by_id(self, patient_id: str) -> Patient | None:
        return self.db.get(Patient, patient_id)

    def get_by_user_id(self, user_id: str) -> Patient | None:
        stmt = select(Patient).where(Patient.user_id == user_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def get_by_phone(self, phone: str) -> Patient | None:
        stmt = select(Patient).where(Patient.phone == phone)
        return self.db.execute(stmt).scalar_one_or_none()

    def get_by_email(self, email: str) -> Patient | None:
        stmt = select(Patient).where(Patient.email == email)
        return self.db.execute(stmt).scalar_one_or_none()

    def search(self, query_text: str) -> list[Patient]:
        all_patients = list(self.db.execute(select(Patient)).scalars().all())
        matches: list[Patient] = []
        idx = 0
        while idx < len(all_patients):
            p = all_patients[idx]
            matched = False
            if custom_contains_ignore_case(p.id, query_text):
                matched = True
            elif custom_contains_ignore_case(p.full_name, query_text):
                matched = True
            elif custom_contains_ignore_case(p.phone, query_text):
                matched = True
            elif p.email is not None and custom_contains_ignore_case(p.email, query_text):
                matched = True
            if matched:
                matches.append(p)
            idx = idx + 1
        return matches


class DoctorRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, doctor: Doctor) -> Doctor:
        self.db.add(doctor)
        self.db.flush()
        return doctor

    def get_by_id(self, doctor_id: str) -> Doctor | None:
        return self.db.get(Doctor, doctor_id)

    def get_by_user_id(self, user_id: str) -> Doctor | None:
        stmt = select(Doctor).where(Doctor.user_id == user_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def list_doctors(
        self,
        specialization: str | None = None,
        available_only: bool = False,
        branch_id: str | None = None,
        include_inactive: bool = False,
    ) -> list[Doctor]:
        all_docs = list(self.db.execute(select(Doctor)).scalars().all())
        branch_doc_ids = self._doctor_ids_for_branch(branch_id) if branch_id is not None else None
        matches: list[Doctor] = []
        idx = 0
        while idx < len(all_docs):
            doc = all_docs[idx]
            if self._matches_doctor_filters(
                doc, specialization, available_only, include_inactive, branch_doc_ids
            ):
                matches.append(doc)
            idx = idx + 1
        return matches

    def _doctor_ids_for_branch(self, branch_id: str) -> list[str]:
        schedules = list(
            self.db.execute(select(DoctorSchedule).where(DoctorSchedule.branch_id == branch_id))
            .scalars()
            .all()
        )
        doc_ids: list[str] = []
        idx = 0
        while idx < len(schedules):
            doc_ids.append(schedules[idx].doctor_id)
            idx = idx + 1
        return doc_ids

    def _matches_doctor_filters(
        self,
        doc: Doctor,
        specialization: str | None,
        available_only: bool,
        include_inactive: bool,
        branch_doc_ids: list[str] | None,
    ) -> bool:
        if not include_inactive and not doc.is_active:
            return False
        if available_only and doc.availability_status != "AVAILABLE":
            return False
        if specialization is not None and not custom_contains_ignore_case(
            doc.specialization, specialization
        ):
            return False
        if branch_doc_ids is not None and not list_contains(branch_doc_ids, doc.id):
            return False
        return True

    def add_schedule(self, sched: DoctorSchedule) -> DoctorSchedule:
        self.db.add(sched)
        self.db.flush()
        return sched

    def get_schedules(self, doctor_id: str, branch_id: str | None = None) -> list[DoctorSchedule]:
        stmt = select(DoctorSchedule).where(DoctorSchedule.doctor_id == doctor_id)
        if branch_id is not None:
            stmt = stmt.where(DoctorSchedule.branch_id == branch_id)
        return list(self.db.execute(stmt).scalars().all())

    def add_leave_break(self, leave: DoctorLeaveBreak) -> DoctorLeaveBreak:
        self.db.add(leave)
        self.db.flush()
        return leave

    def get_leaves_for_date(self, doctor_id: str, leave_date: str) -> list[DoctorLeaveBreak]:
        stmt = select(DoctorLeaveBreak).where(
            DoctorLeaveBreak.doctor_id == doctor_id,
            DoctorLeaveBreak.leave_date == leave_date,
        )
        return list(self.db.execute(stmt).scalars().all())

    def save_schedule_override(self, override: DoctorScheduleOverride) -> DoctorScheduleOverride:
        self.db.add(override)
        self.db.flush()
        return override

    def get_schedule_overrides(
        self,
        doctor_id: str,
        override_date: str | None = None,
        branch_id: str | None = None,
    ) -> list[DoctorScheduleOverride]:
        stmt = select(DoctorScheduleOverride).where(DoctorScheduleOverride.doctor_id == doctor_id)
        if override_date is not None:
            stmt = stmt.where(DoctorScheduleOverride.override_date == override_date)
        if branch_id is not None:
            stmt = stmt.where(DoctorScheduleOverride.branch_id == branch_id)
        rows = list(self.db.execute(stmt).scalars().all())
        return custom_sort_by_key(rows, lambda o: o.override_date, descending=False)

    def get_schedule_override_by_id(self, override_id: str) -> DoctorScheduleOverride | None:
        return self.db.get(DoctorScheduleOverride, override_id)


class AppointmentRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, appt: Appointment) -> Appointment:
        self.db.add(appt)
        self.db.flush()
        return appt

    def get_by_id(self, appointment_id: str) -> Appointment | None:
        return self.db.get(Appointment, appointment_id)

    def get_active_for_doctor_on_date(
        self, branch_id: str, doctor_id: str, appointment_date: str
    ) -> list[Appointment]:
        stmt = select(Appointment).where(
            Appointment.branch_id == branch_id,
            Appointment.doctor_id == doctor_id,
            Appointment.appointment_date == appointment_date,
        )
        rows = list(self.db.execute(stmt).scalars().all())
        return _exclude_statuses(rows, INACTIVE_DOCTOR_SLOT_STATUSES)

    def get_active_for_doctor_all_branches_on_date(
        self, doctor_id: str, appointment_date: str
    ) -> list[Appointment]:
        stmt = select(Appointment).where(
            Appointment.doctor_id == doctor_id,
            Appointment.appointment_date == appointment_date,
        )
        rows = list(self.db.execute(stmt).scalars().all())
        return _exclude_statuses(rows, INACTIVE_DOCTOR_SLOT_STATUSES)

    def get_active_for_patient_on_date(self, patient_id: str, appointment_date: str) -> list[Appointment]:
        stmt = select(Appointment).where(
            Appointment.patient_id == patient_id,
            Appointment.appointment_date == appointment_date,
        )
        rows = list(self.db.execute(stmt).scalars().all())
        return _exclude_statuses(rows, INACTIVE_PATIENT_SLOT_STATUSES)

    def list_by_patient(self, patient_id: str) -> list[Appointment]:
        stmt = select(Appointment).where(Appointment.patient_id == patient_id)
        rows = list(self.db.execute(stmt).scalars().all())
        return custom_sort_by_key(
            rows, lambda a: (a.appointment_date, a.appointment_time), descending=True
        )

    def list_by_doctor(self, doctor_id: str, appointment_date: str | None = None) -> list[Appointment]:
        stmt = select(Appointment).where(Appointment.doctor_id == doctor_id)
        if appointment_date is not None:
            stmt = stmt.where(Appointment.appointment_date == appointment_date)
        return list(self.db.execute(stmt).scalars().all())

    def list_scheduled_for_sweep(self, branch_id: str | None = None) -> list[Appointment]:
        stmt = select(Appointment).where(Appointment.status == "SCHEDULED")
        if branch_id is not None:
            stmt = stmt.where(Appointment.branch_id == branch_id)
        return list(self.db.execute(stmt).scalars().all())

    def list_by_date(self, appointment_date: str, branch_id: str | None = None) -> list[Appointment]:
        stmt = select(Appointment).where(Appointment.appointment_date == appointment_date)
        if branch_id is not None:
            stmt = stmt.where(Appointment.branch_id == branch_id)
        return list(self.db.execute(stmt).scalars().all())

    def list_by_date_range(
        self, start_date: str, end_date: str, branch_id: str | None = None
    ) -> list[Appointment]:
        stmt = select(Appointment).where(
            Appointment.appointment_date >= start_date,
            Appointment.appointment_date <= end_date,
        )
        if branch_id is not None:
            stmt = stmt.where(Appointment.branch_id == branch_id)
        return list(self.db.execute(stmt).scalars().all())

    def list_active_by_branch(self, branch_id: str) -> list[Appointment]:
        stmt = select(Appointment).where(Appointment.branch_id == branch_id)
        rows = list(self.db.execute(stmt).scalars().all())
        active: list[Appointment] = []
        idx = 0
        while idx < len(rows):
            if rows[idx].status in REASSIGNABLE_APPOINTMENT_STATUSES:
                active.append(rows[idx])
            idx = idx + 1
        return active

    def count_all(self) -> int:
        return len(list(self.db.execute(select(Appointment.id)).scalars().all()))


class FollowUpRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, rec: FollowUpRecommendation) -> FollowUpRecommendation:
        self.db.add(rec)
        self.db.flush()
        return rec

    def get_by_id(self, follow_up_id: str) -> FollowUpRecommendation | None:
        return self.db.get(FollowUpRecommendation, follow_up_id)

    def get_by_booked_appointment(self, appointment_id: str) -> FollowUpRecommendation | None:
        stmt = select(FollowUpRecommendation).where(
            FollowUpRecommendation.booked_appointment_id == appointment_id
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def list_by_patient(self, patient_id: str, status: str | None = None) -> list[FollowUpRecommendation]:
        stmt = select(FollowUpRecommendation).where(FollowUpRecommendation.patient_id == patient_id)
        rows = list(self.db.execute(stmt).scalars().all())
        if status is None:
            return rows
        filtered: list[FollowUpRecommendation] = []
        idx = 0
        while idx < len(rows):
            if status == "PENDING":
                if rows[idx].status in PENDING_FOLLOW_UP_STATUSES:
                    filtered.append(rows[idx])
            elif rows[idx].status == status:
                filtered.append(rows[idx])
            idx = idx + 1
        return filtered

    def list_all(self) -> list[FollowUpRecommendation]:
        return list(self.db.execute(select(FollowUpRecommendation)).scalars().all())

    def list_by_recommended_doctor(self, doctor_id: str) -> list[FollowUpRecommendation]:
        stmt = select(FollowUpRecommendation).where(
            FollowUpRecommendation.recommended_doctor_id == doctor_id
        )
        return list(self.db.execute(stmt).scalars().all())


class QueueRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, entry: QueueEntry) -> QueueEntry:
        self.db.add(entry)
        self.db.flush()
        return entry

    def get_by_id(self, queue_entry_id: str) -> QueueEntry | None:
        return self.db.get(QueueEntry, queue_entry_id)

    def get_by_appointment(self, appointment_id: str) -> QueueEntry | None:
        stmt = select(QueueEntry).where(QueueEntry.appointment_id == appointment_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def get_waiting_for_doctor(self, branch_id: str, doctor_id: str) -> list[QueueEntry]:
        stmt = select(QueueEntry).where(
            QueueEntry.branch_id == branch_id,
            QueueEntry.doctor_id == doctor_id,
            QueueEntry.queue_status == "WAITING",
        )
        rows = list(self.db.execute(stmt).scalars().all())
        return custom_sort_by_key(rows, lambda q: q.queue_position, descending=False)

    def get_active_for_doctor(self, branch_id: str, doctor_id: str) -> list[QueueEntry]:
        stmt = select(QueueEntry).where(
            QueueEntry.branch_id == branch_id,
            QueueEntry.doctor_id == doctor_id,
        )
        rows = list(self.db.execute(stmt).scalars().all())
        active: list[QueueEntry] = []
        idx = 0
        while idx < len(rows):
            if rows[idx].queue_status in ACTIVE_QUEUE_STATUSES:
                active.append(rows[idx])
            idx = idx + 1
        return custom_sort_by_key(active, lambda q: q.queue_position, descending=False)


class ConsultationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, cons: Consultation) -> Consultation:
        self.db.add(cons)
        self.db.flush()
        return cons

    def get_by_id(self, consultation_id: str) -> Consultation | None:
        return self.db.get(Consultation, consultation_id)

    def get_by_appointment(self, appointment_id: str) -> Consultation | None:
        stmt = select(Consultation).where(Consultation.appointment_id == appointment_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def get_active_for_doctor(self, doctor_id: str) -> Consultation | None:
        stmt = select(Consultation).where(Consultation.doctor_id == doctor_id)
        rows = list(self.db.execute(stmt).scalars().all())
        idx = 0
        while idx < len(rows):
            if rows[idx].status in ACTIVE_CONSULTATION_STATUSES:
                return rows[idx]
            idx = idx + 1
        return None

    def list_by_patient(self, patient_id: str) -> list[Consultation]:
        stmt = select(Consultation).where(Consultation.patient_id == patient_id)
        rows = list(self.db.execute(stmt).scalars().all())
        return custom_sort_by_key(rows, lambda c: c.started_at, descending=True)

    def list_by_doctor(self, doctor_id: str) -> list[Consultation]:
        stmt = select(Consultation).where(Consultation.doctor_id == doctor_id)
        rows = list(self.db.execute(stmt).scalars().all())
        return custom_sort_by_key(rows, lambda c: c.started_at, descending=True)

    def list_all(self) -> list[Consultation]:
        return list(self.db.execute(select(Consultation)).scalars().all())


class NotificationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, rec: NotificationRecord) -> NotificationRecord:
        self.db.add(rec)
        self.db.flush()
        return rec

    def get_by_id(self, notification_id: str) -> NotificationRecord | None:
        return self.db.get(NotificationRecord, notification_id)

    def _belongs_to_user(
        self, row: NotificationRecord, user_id: str, patient_id: str | None
    ) -> bool:
        return row.user_id == user_id or (patient_id is not None and row.patient_id == patient_id)

    def list_for_user(self, user_id: str, patient_id: str | None = None) -> list[NotificationRecord]:
        all_rows = list(self.db.execute(select(NotificationRecord)).scalars().all())
        matches: list[NotificationRecord] = []
        idx = 0
        while idx < len(all_rows):
            row = all_rows[idx]
            if self._belongs_to_user(row, user_id, patient_id):
                matches.append(row)
            idx = idx + 1
        return custom_sort_by_key(matches, lambda n: n.created_at, descending=True)

    def delete_for_user(
        self, notification_id: str, user_id: str, patient_id: str | None = None
    ) -> bool:
        row = self.get_by_id(notification_id)
        if row is None or not self._belongs_to_user(row, user_id, patient_id):
            return False
        self.db.delete(row)
        self.db.flush()
        return True

    def clear_for_user(self, user_id: str, patient_id: str | None = None) -> int:
        rows = self.list_for_user(user_id, patient_id=patient_id)
        idx = 0
        while idx < len(rows):
            self.db.delete(rows[idx])
            idx = idx + 1
        self.db.flush()
        return len(rows)


class AuditLogRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, log: AuditLog) -> AuditLog:
        self.db.add(log)
        self.db.flush()
        return log

    def list_recent(self, entity_type: str | None = None, limit: int = 50) -> list[AuditLog]:
        all_logs = list(self.db.execute(select(AuditLog)).scalars().all())
        filtered: list[AuditLog] = []
        idx = 0
        while idx < len(all_logs):
            if entity_type is None or all_logs[idx].entity_type == entity_type:
                filtered.append(all_logs[idx])
            idx = idx + 1
        ordered = custom_sort_by_key(filtered, lambda a: a.created_at, descending=True)
        if len(ordered) > limit:
            trimmed: list[AuditLog] = []
            pos = 0
            while pos < limit:
                trimmed.append(ordered[pos])
                pos = pos + 1
            return trimmed
        return ordered
