"""Pydantic v2 request and response DTO schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field


# --- Auth & Users ---
class RegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)
    role: Literal["ADMIN", "DOCTOR", "RECEPTIONIST", "PATIENT"] = "PATIENT"
    phone: str | None = Field(default=None, min_length=6, max_length=32)
    age: int | None = Field(default=None, ge=0, le=130)
    home_branch_id: str | None = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1)


class TokenResponse(BaseModel):
    token: str
    role: str
    userId: str
    expiresInSeconds: int


class UserProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    home_branch_id: str | None = None


# --- Branches & Settings ---
class BranchCreate(BaseModel):
    branch_code: str = Field(min_length=2, max_length=32)
    branch_name: str = Field(min_length=2, max_length=120)
    address: str = Field(min_length=3, max_length=255)
    clinic_open_time: str = "09:00"
    clinic_close_time: str = "20:00"
    no_show_grace_mins: int = Field(default=15, ge=1, le=120)
    early_checkin_window_mins: int = Field(default=30, ge=5, le=180)
    cancel_cutoff_mins: int = Field(default=120, ge=0, le=1440)
    cross_branch_travel_buffer_mins: int = Field(default=60, ge=0, le=360)


class BranchSettingsUpdate(BaseModel):
    clinic_open_time: str | None = None
    clinic_close_time: str | None = None
    no_show_grace_mins: int | None = Field(default=None, ge=1, le=120)
    early_checkin_window_mins: int | None = Field(default=None, ge=5, le=180)
    cancel_cutoff_mins: int | None = Field(default=None, ge=0, le=1440)
    cross_branch_travel_buffer_mins: int | None = Field(default=None, ge=0, le=360)
    follow_up_validity_days: int | None = Field(default=None, ge=1, le=365)
    wait_notify_threshold_mins: int | None = Field(default=None, ge=1, le=60)


# --- Patients ---
class PatientCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    age: int = Field(ge=0, le=130)
    phone: str = Field(min_length=6, max_length=32)
    email: EmailStr | None = None
    allow_nonessential_notifications: bool = True


class PatientUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    age: int | None = Field(default=None, ge=0, le=130)
    phone: str | None = Field(default=None, min_length=6, max_length=32)
    email: EmailStr | None = None
    allow_nonessential_notifications: bool | None = None


# --- Doctors ---
class DoctorCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)
    specialization: str = Field(min_length=2, max_length=100)
    consultation_duration_mins: int = Field(default=15, ge=5, le=180)
    branch_id: str | None = None
    start_time: str = "09:00"
    end_time: str = "17:00"


class DoctorScheduleCreate(BaseModel):
    branch_id: str
    day_of_week: int = Field(ge=0, le=6)
    start_time: str
    end_time: str
    is_working_day: bool = True


class DoctorBreakCreate(BaseModel):
    branch_id: str | None = None
    leave_date: str  # YYYY-MM-DD
    start_time: str | None = None
    end_time: str | None = None
    reason: str = ""


class DoctorAvailabilityUpdate(BaseModel):
    availability_status: Literal["AVAILABLE", "BUSY", "ON_BREAK", "UNAVAILABLE"]
    branch_id: str | None = None
    reason: str = ""


# --- Appointments ---
class AppointmentCreate(BaseModel):
    patient_id: str
    doctor_id: str
    branch_id: str
    appointment_date: str  # YYYY-MM-DD
    appointment_time: str  # HH:MM


class AppointmentReschedule(BaseModel):
    appointment_date: str
    appointment_time: str
    branch_id: str | None = None


class AppointmentCancel(BaseModel):
    reason: str = "Cancelled by user"


class CheckInRequest(BaseModel):
    checkin_branch_id: str
    arrival_timestamp: datetime | None = None


class TransferBranchRequest(BaseModel):
    target_branch_id: str
    target_doctor_id: str | None = None
    appointment_date: str | None = None
    appointment_time: str | None = None
    as_walk_in: bool = True
    reason: str = "Arrived at alternate branch"


# --- Follow-Ups ---
class FollowUpCreate(BaseModel):
    recommended_date: str  # YYYY-MM-DD
    preferred_branch_id: str | None = None
    notes: str = ""


class FollowUpBookRequest(BaseModel):
    branch_id: str
    doctor_id: str | None = None
    appointment_date: str
    appointment_time: str
    patient_approved_alternative_doctor: bool = False


class FollowUpStatusUpdate(BaseModel):
    status: Literal["NOT_REQUIRED", "CANCELLED"]
    reason: str = ""


# --- Queue & Priority ---
class WalkInRequest(BaseModel):
    patient_id: str
    doctor_id: str
    branch_id: str
    follow_up_id: str | None = None
    notes: str = ""


class EmergencyQueueRequest(BaseModel):
    patient_id: str
    doctor_id: str
    branch_id: str
    priority_level: Literal["EMERGENCY", "HIGH"] = "EMERGENCY"
    confirmed_by_staff_id: str | None = None
    existing_appointment_id: str | None = None
    reason: str = ""


class PriorityUpdateRequest(BaseModel):
    priority_level: Literal["EMERGENCY", "HIGH", "NORMAL", "WALK_IN"]
    confirmed_by_staff_id: str | None = None
    reason: str = Field(min_length=3)


class ManualReorderRequest(BaseModel):
    new_position: int = Field(ge=1)
    reason: str = Field(min_length=3)


class QueueLeaveRequest(BaseModel):
    reason: str = "Patient left before consultation"


# --- Consultations ---
class ConsultationStartRequest(BaseModel):
    branch_id: str


class ConsultationDelayRequest(BaseModel):
    extra_delay_mins: int = Field(ge=1, le=240)
    reason: str = "Consultation taking longer than expected"


class ConsultationCompleteRequest(BaseModel):
    outcome_notes: str = ""
    actual_duration_mins: int | None = Field(default=None, ge=1, le=360)


class ConsultationCorrectRequest(BaseModel):
    outcome_notes: str = Field(min_length=1)
    actual_duration_mins: int | None = Field(default=None, ge=1, le=360)
    reason: str = Field(min_length=3)


# --- Admin Rules ---
class NoShowSweepRequest(BaseModel):
    branch_id: str | None = None
    reference_timestamp: datetime | None = None
