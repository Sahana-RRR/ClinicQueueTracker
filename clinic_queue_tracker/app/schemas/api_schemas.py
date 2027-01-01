"""Pydantic v2 request and response DTO schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.utils.custom_algorithms import custom_trim


def validate_phone_format(value: str | None) -> str | None:
    """Validate phone as 10 digits, or optional '+' with 1-3 digit country code + 10 digits."""
    if value is None:
        return None
    cleaned = custom_trim(value)
    has_plus = False
    digits = cleaned
    if len(cleaned) > 0 and cleaned[0] == "+":
        has_plus = True
        digits = cleaned[1:]
    idx = 0
    while idx < len(digits):
        ch = digits[idx]
        if ch < "0" or ch > "9":
            raise ValueError("Phone number must contain digits only (optional leading '+')")
        idx = idx + 1
    if has_plus:
        if len(digits) < 11 or len(digits) > 13:
            raise ValueError("Phone number with country code must be '+' followed by 11 to 13 digits (e.g. +919876543210)")
    else:
        if len(digits) != 10:
            raise ValueError("Phone number must be exactly 10 digits (or include country code like +919876543210)")
    return cleaned


# --- Auth & Users ---
class RegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)
    role: Literal["ADMIN", "DOCTOR", "RECEPTIONIST", "PATIENT"] = "PATIENT"
    phone: str | None = Field(default=None, min_length=10, max_length=14)
    age: int | None = Field(default=None, ge=0, le=130)
    home_branch_id: str | None = None

    @field_validator("phone")
    @classmethod
    def check_phone(cls, value: str | None) -> str | None:
        return validate_phone_format(value)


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


class BranchCloseRequest(BaseModel):
    reason: str = "Unexpected branch closure"
    target_branch_id: str | None = None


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
    phone: str = Field(min_length=10, max_length=14)
    email: EmailStr | None = None
    allow_nonessential_notifications: bool = True

    @field_validator("phone")
    @classmethod
    def check_phone(cls, value: str) -> str:
        validated = validate_phone_format(value)
        return validated if validated is not None else value


class PatientUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    age: int | None = Field(default=None, ge=0, le=130)
    phone: str | None = Field(default=None, min_length=10, max_length=14)
    email: EmailStr | None = None
    allow_nonessential_notifications: bool | None = None

    @field_validator("phone")
    @classmethod
    def check_phone(cls, value: str | None) -> str | None:
        return validate_phone_format(value)


# --- Doctors ---
class DoctorCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)
    specialization: str = Field(min_length=2, max_length=100)
    consultation_duration_mins: int = Field(default=15, ge=5, le=180)
    branch_id: str | None = None
    start_time: str | None = None
    end_time: str | None = None


class DoctorScheduleCreate(BaseModel):
    branch_id: str
    day_of_week: int = Field(ge=0, le=6)
    start_time: str
    end_time: str
    is_working_day: bool = True


class DoctorScheduleOverrideCreate(BaseModel):
    branch_id: str
    override_date: str  # YYYY-MM-DD
    start_time: str | None = None
    end_time: str | None = None
    is_working_day: bool = True
    reason: str = ""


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
    doctor_id: str | None = None


class AppointmentCancel(BaseModel):
    reason: str = "Cancelled by user"


class CheckInRequest(BaseModel):
    checkin_branch_id: str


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
    recommended_doctor_id: str | None = None
    target_specialization: str | None = None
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


class FollowUpExtendRequest(BaseModel):
    new_valid_until_date: str  # YYYY-MM-DD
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


class TransitDelayRequest(BaseModel):
    from_branch_id: str
    to_branch_id: str
    delay_mins: int = Field(ge=1, le=240)
    reason: str = "Cross-branch doctor transit delay"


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
