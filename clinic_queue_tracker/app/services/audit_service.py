"""Immutable audit logging service."""

import json
from sqlalchemy.orm import Session

from app.models.domain_models import (
    Appointment,
    AuditLog,
    Branch,
    Consultation,
    Doctor,
    FollowUpRecommendation,
    Patient,
    QueueEntry,
    User,
)
from app.repositories.clinic_repositories import AuditLogRepository

_DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

_ACTION_LABELS = {
    "APPOINTMENT_BOOKED": "Booked Appointment",
    "APPOINTMENT_RESCHEDULED": "Rescheduled Appointment",
    "APPOINTMENT_CANCELLED": "Cancelled Appointment",
    "APPOINTMENT_CHECKED_IN": "Checked In Patient",
    "APPOINTMENT_TRANSFERRED": "Transferred Branch",
    "AUTO_NO_SHOW_MARKED": "Marked No-Show (Auto)",
    "WALK_IN_REGISTERED": "Registered Walk-In",
    "EMERGENCY_INSERTED": "Inserted Emergency Case",
    "QUEUE_PRIORITY_CHANGED": "Changed Queue Priority",
    "QUEUE_MANUAL_REORDER": "Reordered Queue",
    "QUEUE_LEFT": "Left Queue",
    "QUEUE_REJOINED": "Rejoined Queue",
    "CONSULTATION_STARTED": "Started Consultation",
    "CONSULTATION_DELAYED": "Recorded Consultation Delay",
    "CONSULTATION_COMPLETED": "Completed Consultation",
    "CONSULTATION_CORRECTED": "Corrected Consultation Notes",
    "AUTO_DELAY_DETECTED": "Detected Overtime Delay (Auto)",
    "FOLLOW_UP_RECOMMENDED": "Recommended Follow-Up",
    "FOLLOW_UP_BOOKED": "Booked Follow-Up",
    "FOLLOW_UP_STATUS_UPDATED": "Updated Follow-Up Status",
    "FOLLOW_UP_EXTENDED": "Extended Follow-Up Validity",
    "DOCTOR_REGISTERED": "Registered Doctor",
    "DOCTOR_SCHEDULE_ADDED": "Added Doctor Shift",
    "DOCTOR_SCHEDULE_UPDATED": "Updated Doctor Shift",
    "DOCTOR_SCHEDULE_OVERRIDE_SAVED": "Saved Date Shift Override",
    "DOCTOR_SCHEDULE_OVERRIDE_DELETED": "Deleted Date Shift Override",
    "DOCTOR_AVAILABILITY_UPDATED": "Updated Doctor Availability",
    "DOCTOR_LEAVE_ADDED": "Added Doctor Leave / Break",
    "DOCTOR_DEACTIVATED": "Deactivated Doctor",
    "DOCTOR_REACTIVATED": "Reactivated Doctor",
    "PATIENT_CREATED": "Registered Patient",
    "PATIENT_UPDATED": "Updated Patient Profile",
    "BRANCH_CREATED": "Created Branch",
    "BRANCH_CLOSED": "Closed Branch",
    "BRANCH_SETTINGS_UPDATED": "Updated Branch Settings",
    "USER_REGISTERED": "Registered User",
    "USER_DEACTIVATED": "Deactivated User",
    "USER_REACTIVATED": "Reactivated User",
    "TRANSIT_DELAY_RECORDED": "Recorded Transit Delay",
}


def _looks_like_uuid(value: str) -> bool:
    if len(value) != 36:
        return False
    return value[8] == "-" and value[13] == "-" and value[18] == "-" and value[23] == "-"


def _try_parse_dict(raw: str | None) -> dict | None:
    if raw is None or len(raw) == 0 or raw[0] != "{":
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
        return None
    except (ValueError, TypeError):
        return None


def _humanize_action(action: str) -> str:
    label = _ACTION_LABELS.get(action)
    if label is not None:
        return label
    parts = action.split("_")
    words: list[str] = []
    idx = 0
    while idx < len(parts):
        word = parts[idx]
        if len(word) > 0:
            words.append(word[0] + _ascii_to_lower(word[1:]))
        idx = idx + 1
    return " ".join(words)


def _ascii_to_lower(text: str) -> str:
    out_chars: list[str] = []
    idx = 0
    while idx < len(text):
        code = ord(text[idx])
        if 65 <= code and code <= 90:
            out_chars.append(chr(code + 32))
        else:
            out_chars.append(text[idx])
        idx = idx + 1
    return "".join(out_chars)


def _friendly_role(role: str) -> str:
    if role == "ADMIN":
        return "Admin"
    if role == "DOCTOR":
        return "Doctor"
    if role == "RECEPTIONIST":
        return "Receptionist"
    if role == "PATIENT":
        return "Patient"
    return role


class AuditLogService:
    """Records immutable audit events across appointments, queues, consultations, and follow-ups."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = AuditLogRepository(db)

    def record(
        self,
        actor_user_id: str | None,
        action: str,
        entity_type: str,
        entity_id: str,
        previous_value: dict | str | None = None,
        new_value: dict | str | None = None,
        reason: str | None = None,
    ) -> AuditLog:
        prev_str = json.dumps(previous_value) if isinstance(previous_value, dict) else previous_value
        new_str = json.dumps(new_value) if isinstance(new_value, dict) else new_value
        entry = AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            previous_value=prev_str,
            new_value=new_str,
            reason=reason,
        )
        return self.repo.create(entry)

    def list_recent(self, entity_type: str | None = None, limit: int = 50) -> list[AuditLog]:
        return self.repo.list_recent(entity_type=entity_type, limit=limit)

    def list_recent_enriched(self, entity_type: str | None = None, limit: int = 50) -> list[dict]:
        rows = self.repo.list_recent(entity_type=entity_type, limit=limit)
        out: list[dict] = []
        idx = 0
        while idx < len(rows):
            a = rows[idx]
            actor_name, actor_role = self._resolve_actor(a.actor_user_id)
            out.append(
                {
                    "auditId": a.id,
                    "actorUserId": a.actor_user_id,
                    "actorName": actor_name,
                    "actorRole": actor_role,
                    "action": a.action,
                    "actionLabel": _humanize_action(a.action),
                    "entityType": a.entity_type,
                    "entityId": a.entity_id,
                    "entityLabel": self._resolve_entity_label(a.entity_type, a.entity_id),
                    "previousValue": a.previous_value,
                    "newValue": a.new_value,
                    "changeSummary": self._format_change_summary(a),
                    "reason": a.reason,
                    "createdAt": a.created_at.isoformat(),
                }
            )
            idx = idx + 1
        return out

    def _resolve_actor(self, actor_user_id: str | None) -> tuple[str, str]:
        if actor_user_id is None:
            return "System (Auto)", "SYSTEM"
        user = self.db.get(User, actor_user_id)
        if user is None:
            return "Unknown User", "UNKNOWN"
        return user.name, _friendly_role(user.role)

    def _branch_name(self, branch_id: str | None) -> str:
        if branch_id is None:
            return ""
        branch = self.db.get(Branch, branch_id)
        return branch.branch_name if branch is not None else "Unknown Branch"

    def _patient_name(self, patient_id: str | None) -> str:
        if patient_id is None:
            return "Unknown Patient"
        pat = self.db.get(Patient, patient_id)
        return pat.full_name if pat is not None else "Unknown Patient"

    def _doctor_name(self, doctor_id: str | None) -> str:
        if doctor_id is None:
            return "Unknown Doctor"
        doc = self.db.get(Doctor, doctor_id)
        return doc.full_name if doc is not None else "Unknown Doctor"

    def _resolve_entity_label(self, entity_type: str, entity_id: str) -> str:
        if entity_type == "DOCTOR":
            return self._doctor_name(entity_id)
        if entity_type == "USER":
            u = self.db.get(User, entity_id)
            return f"{u.name} ({_friendly_role(u.role)})" if u is not None else "User Account"
        if entity_type == "PATIENT":
            return self._patient_name(entity_id)
        if entity_type == "BRANCH":
            name = self._branch_name(entity_id)
            return name if len(name) > 0 else "Branch"
        if entity_type == "APPOINTMENT":
            ap = self.db.get(Appointment, entity_id)
            if ap is not None:
                return f"{self._patient_name(ap.patient_id)} · {self._doctor_name(ap.doctor_id)} ({ap.appointment_date} {ap.appointment_time})"
            return "Appointment"
        if entity_type == "QUEUE":
            q = self.db.get(QueueEntry, entity_id)
            if q is not None:
                return f"{self._patient_name(q.patient_id)} · {self._doctor_name(q.doctor_id)}"
            return "Queue Entry"
        if entity_type == "CONSULTATION":
            c = self.db.get(Consultation, entity_id)
            if c is not None:
                return f"{self._patient_name(c.patient_id)} · {self._doctor_name(c.doctor_id)}"
            return "Consultation"
        if entity_type == "FOLLOW_UP":
            fu = self.db.get(FollowUpRecommendation, entity_id)
            if fu is not None:
                return f"{self._patient_name(fu.patient_id)} · {self._doctor_name(fu.recommended_doctor_id)}"
            return "Follow-Up"
        return entity_type

    def _format_dict_summary(self, data: dict) -> str:
        if "dayOfWeek" in data:
            dow = data["dayOfWeek"]
            day_label = _DAY_NAMES[dow] if isinstance(dow, int) and 0 <= dow and dow <= 6 else str(dow)
            branch_txt = self._branch_name(data.get("branchId"))
            if data.get("isWorkingDay") is False:
                timing = "Day Off"
            else:
                timing = f"{data.get('startTime', '')}–{data.get('endTime', '')}"
            return f"{day_label} · {timing} ({branch_txt})" if len(branch_txt) > 0 else f"{day_label} · {timing}"

        if "overrideDate" in data:
            d_label = str(data["overrideDate"])
            branch_txt = self._branch_name(data.get("branchId"))
            if data.get("isWorkingDay") is False:
                timing = "Day Off"
            else:
                timing = f"{data.get('startTime', '')}–{data.get('endTime', '')}"
            base = f"{d_label} · {timing}"
            if len(branch_txt) > 0:
                base = f"{base} ({branch_txt})"
            flagged = data.get("flaggedAppointments")
            if isinstance(flagged, int) and flagged > 0:
                base = f"{base} · {flagged} flagged"
            return base

        if "isActive" in data:
            state = "Active" if data["isActive"] else "Inactive"
            flagged = data.get("flaggedAppointments")
            if isinstance(flagged, int) and flagged > 0:
                return f"{state} · {flagged} appointment(s) flagged"
            return state

        if "delayMins" in data:
            return f"+{data['delayMins']} min delay"

        if "newPosition" in data:
            return f"Moved to position #{data['newPosition']}"

        parts: list[str] = []
        for k in data:
            val = data[k]
            if k == "branchId" and isinstance(val, str):
                parts.append(f"Branch: {self._branch_name(val)}")
            elif isinstance(val, str) and _looks_like_uuid(val):
                continue
            else:
                parts.append(f"{k}: {val}")
        return " · ".join(parts) if len(parts) > 0 else "Updated"

    def _format_change_summary(self, entry: AuditLog) -> str:
        new_dict = _try_parse_dict(entry.new_value)
        if new_dict is not None:
            return self._format_dict_summary(new_dict)

        new_val = entry.new_value
        prev_val = entry.previous_value
        if new_val is None or len(new_val) == 0:
            return "—"
        if _looks_like_uuid(new_val):
            return "Linked record created"
        if prev_val is not None and len(prev_val) > 0 and prev_val[0] != "{" and not _looks_like_uuid(prev_val):
            if prev_val != new_val:
                return f"{prev_val} → {new_val}"
        return new_val
