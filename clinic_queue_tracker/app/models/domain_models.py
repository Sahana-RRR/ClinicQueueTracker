"""Relational SQLAlchemy models for all 13 tables in the Clinic Queue Tracker."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.constants import (
    DEFAULT_CANCEL_CUTOFF_MINS,
    DEFAULT_CLINIC_CLOSE_TIME,
    DEFAULT_CLINIC_OPEN_TIME,
    DEFAULT_CONSULTATION_DURATION_MINS,
    DEFAULT_CROSS_BRANCH_TRAVEL_BUFFER_MINS,
    DEFAULT_EARLY_CHECKIN_WINDOW_MINS,
    DEFAULT_FOLLOW_UP_VALIDITY_DAYS,
    DEFAULT_GRACE_PERIOD_MINS,
    DEFAULT_WAIT_NOTIFY_THRESHOLD_MINS,
    PRIORITY_RANKS,  # noqa: F401 - re-exported for backward compatibility
)
from app.utils.time_utils import clinic_now_naive


def generate_uuid() -> str:
    return str(uuid.uuid4())


def utc_now() -> datetime:
    return clinic_now_naive()


class Branch(Base):
    __tablename__ = "branches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    branch_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    branch_name: Mapped[str] = mapped_column(String(120), nullable=False)
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    home_branch_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("branches.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(180), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)  # ADMIN | DOCTOR | RECEPTIONIST | PATIENT
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)


class Patient(Base):
    __tablename__ = "patients"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), unique=True, nullable=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    age: Mapped[int] = mapped_column(Integer, nullable=False)
    phone: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    email: Mapped[str | None] = mapped_column(String(180), nullable=True, index=True)
    allow_nonessential_notifications: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)


class Doctor(Base):
    __tablename__ = "doctors"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    specialization: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    consultation_duration_mins: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_CONSULTATION_DURATION_MINS, nullable=False
    )
    availability_status: Mapped[str] = mapped_column(
        String(20), default="AVAILABLE", nullable=False
    )  # AVAILABLE | BUSY | ON_BREAK | UNAVAILABLE
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)


class DoctorSchedule(Base):
    __tablename__ = "doctor_schedules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    doctor_id: Mapped[str] = mapped_column(String(36), ForeignKey("doctors.id"), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"), nullable=False, index=True)
    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False)  # 0=Mon .. 6=Sun
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)  # HH:MM
    end_time: Mapped[str] = mapped_column(String(5), nullable=False)    # HH:MM
    is_working_day: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class DoctorScheduleOverride(Base):
    """Date-specific shift override taking precedence over the recurring weekly DoctorSchedule."""

    __tablename__ = "doctor_schedule_overrides"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    doctor_id: Mapped[str] = mapped_column(String(36), ForeignKey("doctors.id"), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"), nullable=False, index=True)
    override_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # YYYY-MM-DD
    start_time: Mapped[str | None] = mapped_column(String(5), nullable=True)  # HH:MM (None if day off)
    end_time: Mapped[str | None] = mapped_column(String(5), nullable=True)    # HH:MM
    is_working_day: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    reason: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)


class DoctorLeaveBreak(Base):
    __tablename__ = "doctor_leaves_breaks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    doctor_id: Mapped[str] = mapped_column(String(36), ForeignKey("doctors.id"), nullable=False, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("branches.id"), nullable=True)
    leave_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # YYYY-MM-DD
    start_time: Mapped[str | None] = mapped_column(String(5), nullable=True)  # None = full day leave
    end_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    reason: Mapped[str] = mapped_column(String(255), default="", nullable=False)


class ClinicSettings(Base):
    __tablename__ = "clinic_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"), unique=True, nullable=False)
    clinic_open_time: Mapped[str] = mapped_column(String(5), default=DEFAULT_CLINIC_OPEN_TIME, nullable=False)
    clinic_close_time: Mapped[str] = mapped_column(String(5), default=DEFAULT_CLINIC_CLOSE_TIME, nullable=False)
    no_show_grace_mins: Mapped[int] = mapped_column(Integer, default=DEFAULT_GRACE_PERIOD_MINS, nullable=False)
    early_checkin_window_mins: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_EARLY_CHECKIN_WINDOW_MINS, nullable=False
    )
    cancel_cutoff_mins: Mapped[int] = mapped_column(Integer, default=DEFAULT_CANCEL_CUTOFF_MINS, nullable=False)
    cross_branch_travel_buffer_mins: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_CROSS_BRANCH_TRAVEL_BUFFER_MINS, nullable=False
    )
    follow_up_validity_days: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_FOLLOW_UP_VALIDITY_DAYS, nullable=False
    )
    wait_notify_threshold_mins: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_WAIT_NOTIFY_THRESHOLD_MINS, nullable=False
    )


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        Index(
            "uq_active_doctor_slot",
            "doctor_id",
            "appointment_date",
            "appointment_time",
            unique=True,
            sqlite_where=text(
                "booking_type IN ('SCHEDULED', 'FOLLOW_UP') AND "
                "status NOT IN ('CANCELLED', 'NO_SHOW', 'LEFT_WITHOUT_CONSULTATION', 'TRANSFERRED_OUT')"
            ),
            postgresql_where=text(
                "booking_type IN ('SCHEDULED', 'FOLLOW_UP') AND "
                "status NOT IN ('CANCELLED', 'NO_SHOW', 'LEFT_WITHOUT_CONSULTATION', 'TRANSFERRED_OUT')"
            ),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    appointment_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    patient_id: Mapped[str] = mapped_column(String(36), ForeignKey("patients.id"), nullable=False, index=True)
    doctor_id: Mapped[str] = mapped_column(String(36), ForeignKey("doctors.id"), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"), nullable=False, index=True)
    follow_up_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("follow_up_recommendations.id"), nullable=True
    )
    appointment_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # YYYY-MM-DD
    appointment_time: Mapped[str] = mapped_column(String(5), nullable=False)               # HH:MM
    expected_duration_mins: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_CONSULTATION_DURATION_MINS, nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), default="SCHEDULED", nullable=False, index=True)
    booking_type: Mapped[str] = mapped_column(String(20), default="SCHEDULED", nullable=False)
    is_late_arrival: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_outside_recommended_window: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)


class FollowUpRecommendation(Base):
    __tablename__ = "follow_up_recommendations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    original_consultation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("consultations.id"), nullable=False, index=True
    )
    patient_id: Mapped[str] = mapped_column(String(36), ForeignKey("patients.id"), nullable=False, index=True)
    recommended_doctor_id: Mapped[str] = mapped_column(String(36), ForeignKey("doctors.id"), nullable=False)
    preferred_branch_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("branches.id"), nullable=True)
    recommended_date: Mapped[str] = mapped_column(String(10), nullable=False)
    valid_until_date: Mapped[str] = mapped_column(String(10), nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="RECOMMENDED", nullable=False, index=True)
    booked_appointment_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("appointments.id", use_alter=True, name="fk_followup_booked_appt"), nullable=True
    )
    actual_visit_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)


class QueueEntry(Base):
    __tablename__ = "queue_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    appointment_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("appointments.id"), unique=True, nullable=False
    )
    patient_id: Mapped[str] = mapped_column(String(36), ForeignKey("patients.id"), nullable=False, index=True)
    doctor_id: Mapped[str] = mapped_column(String(36), ForeignKey("doctors.id"), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"), nullable=False, index=True)
    queue_position: Mapped[int] = mapped_column(Integer, nullable=False)
    priority_level: Mapped[str] = mapped_column(String(20), default="NORMAL", nullable=False)
    priority_rank: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    expected_duration_mins: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_CONSULTATION_DURATION_MINS, nullable=False
    )
    arrival_time: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    estimated_wait_mins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_notified_wait_mins: Mapped[int | None] = mapped_column(Integer, nullable=True)
    queue_status: Mapped[str] = mapped_column(String(24), default="WAITING", nullable=False, index=True)
    priority_confirmed_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    rejoin_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Consultation(Base):
    __tablename__ = "consultations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    appointment_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("appointments.id"), unique=True, nullable=False
    )
    doctor_id: Mapped[str] = mapped_column(String(36), ForeignKey("doctors.id"), nullable=False, index=True)
    patient_id: Mapped[str] = mapped_column(String(36), ForeignKey("patients.id"), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expected_duration_mins: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_CONSULTATION_DURATION_MINS, nullable=False
    )
    actual_duration_mins: Mapped[int | None] = mapped_column(Integer, nullable=True)
    delay_mins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="IN_PROGRESS", nullable=False)
    outcome_notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    correction_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class NotificationRecord(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True, index=True)
    patient_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("patients.id"), nullable=True, index=True)
    notification_type: Mapped[str] = mapped_column(String(50), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_status: Mapped[str] = mapped_column(String(24), default="SENT", nullable=False)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    actor_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    previous_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
