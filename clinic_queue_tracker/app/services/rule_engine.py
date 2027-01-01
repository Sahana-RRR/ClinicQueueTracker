"""Smart Rule Engine for No-Show Sweeps, Missed Follow-Ups, and Overtime Delay Detection."""

from datetime import datetime
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.repositories.clinic_repositories import (
    AppointmentRepository,
    BranchRepository,
    ConsultationRepository,
    DoctorRepository,
    FollowUpRepository,
    PatientRepository,
)
from app.services.audit_service import AuditLogService
from app.services.waiting_time_service import WaitingTimeService
from app.utils.constants import DEFAULT_GRACE_PERIOD_MINS, ROLE_ADMIN
from app.utils.custom_algorithms import custom_sort_by_key
from app.utils.exceptions import BadRequestError, ForbiddenError
from app.utils.time_utils import clinic_now_naive, to_clinic_naive


class RuleEngineService:
    """Applies automated clinic operational rules idempotently."""

    def __init__(self, db: Session, notifier: INotificationService) -> None:
        self.db = db
        self.notifier = notifier
        self.appt_repo = AppointmentRepository(db)
        self.branch_repo = BranchRepository(db)
        self.fu_repo = FollowUpRepository(db)
        self.doc_repo = DoctorRepository(db)
        self.patient_repo = PatientRepository(db)
        self.cons_repo = ConsultationRepository(db)
        self.wait_service = WaitingTimeService(db, notifier)
        self.audit = AuditLogService(db)

    def run_no_show_sweep(
        self,
        actor_id: str | None,
        branch_id: str | None = None,
        reference_timestamp: datetime | None = None,
        actor_role: str = ROLE_ADMIN,
    ) -> dict:
        now = self._resolve_sweep_reference_time(reference_timestamp, actor_role)
        scheduled = self.appt_repo.list_scheduled_for_sweep(branch_id=branch_id)
        marked_no_show: list[str] = []
        marked_no_show_details: list[dict] = []
        marked_missed_follow_ups: list[str] = []

        idx = 0
        while idx < len(scheduled):
            appt = scheduled[idx]
            missed_fu_id = self._mark_no_show_if_past_grace(appt, now, actor_id)
            if appt.status == "NO_SHOW":
                marked_no_show.append(appt.id)
                marked_no_show_details.append(
                    self._build_no_show_detail(appt, follow_up_missed=(missed_fu_id is not None))
                )
                if missed_fu_id is not None:
                    marked_missed_follow_ups.append(missed_fu_id)
            idx = idx + 1

        existing_no_show_today = self._list_existing_no_shows_for_date(
            now.strftime("%Y-%m-%d"), branch_id, marked_no_show
        )
        self.db.commit()
        return {
            "evaluatedCount": len(scheduled),
            "markedNoShowCount": len(marked_no_show),
            "markedNoShowIds": marked_no_show,
            "markedNoShowDetails": custom_sort_by_key(
                marked_no_show_details,
                lambda d: (d["appointmentDate"], d["appointmentTime"]),
                descending=False,
            ),
            "existingNoShowToday": existing_no_show_today,
            "markedMissedFollowUpsCount": len(marked_missed_follow_ups),
            "markedMissedFollowUpIds": marked_missed_follow_ups,
        }

    def _build_no_show_detail(self, appt, follow_up_missed: bool = False) -> dict:
        patient = self.patient_repo.get_by_id(appt.patient_id)
        doc = self.doc_repo.get_by_id(appt.doctor_id)
        branch = self.branch_repo.get_by_id(appt.branch_id)
        return {
            "appointmentId": appt.id,
            "patientId": appt.patient_id,
            "patientName": patient.full_name if patient is not None else "Unknown",
            "patientPhone": patient.phone if patient is not None else "",
            "doctorId": appt.doctor_id,
            "doctorName": doc.full_name if doc is not None else "Unknown",
            "branchId": appt.branch_id,
            "branchName": branch.branch_name if branch is not None else "",
            "appointmentDate": appt.appointment_date,
            "appointmentTime": appt.appointment_time,
            "bookingType": appt.booking_type,
            "followUpMissed": follow_up_missed,
        }

    def _list_existing_no_shows_for_date(
        self, target_date: str, branch_id: str | None, newly_marked_ids: list[str]
    ) -> list[dict]:
        rows = self.appt_repo.list_by_date(target_date, branch_id=branch_id)
        existing: list[dict] = []
        idx = 0
        while idx < len(rows):
            appt = rows[idx]
            if appt.status == "NO_SHOW" and appt.id not in newly_marked_ids:
                existing.append(self._build_no_show_detail(appt, follow_up_missed=False))
            idx = idx + 1
        return custom_sort_by_key(
            existing,
            lambda d: (d["appointmentDate"], d["appointmentTime"]),
            descending=False,
        )

    def _resolve_sweep_reference_time(
        self, reference_timestamp: datetime | None, actor_role: str
    ) -> datetime:
        server_now = clinic_now_naive()
        if reference_timestamp is None:
            return server_now
        if actor_role != ROLE_ADMIN:
            raise ForbiddenError(
                "Only ADMIN may supply reference_timestamp for no-show sweep",
                "FORBIDDEN",
            )
        ref_local = to_clinic_naive(reference_timestamp)
        if ref_local > server_now:
            raise BadRequestError(
                "reference_timestamp cannot be in the future",
                "FUTURE_REFERENCE_TIMESTAMP",
            )
        return ref_local

    def _mark_no_show_if_past_grace(self, appt, now: datetime, actor_id: str | None) -> str | None:
        cfg = self.branch_repo.get_settings(appt.branch_id)
        grace_mins = cfg.no_show_grace_mins if cfg is not None else DEFAULT_GRACE_PERIOD_MINS
        slot_dt = datetime.strptime(f"{appt.appointment_date} {appt.appointment_time}", "%Y-%m-%d %H:%M")
        elapsed_after_slot = (now - slot_dt).total_seconds() / 60.0
        if elapsed_after_slot <= grace_mins:
            return None

        appt.status = "NO_SHOW"
        missed_fu_id: str | None = None
        if appt.follow_up_id is not None:
            fu = self.fu_repo.get_by_id(appt.follow_up_id)
            if fu is not None and fu.status == "BOOKED":
                fu.status = "MISSED"
                missed_fu_id = fu.id

        doc = self.doc_repo.get_by_id(appt.doctor_id)
        doc_label = doc.full_name if doc is not None else "your doctor"
        self.audit.record(
            actor_id,
            "AUTO_NO_SHOW_MARKED",
            "APPOINTMENT",
            appt.id,
            previous_value="SCHEDULED",
            new_value="NO_SHOW",
            reason=f"Exceeded {grace_mins}-min grace period",
        )
        self.notifier.send(
            NotificationPayload(
                notification_type="APPOINTMENT_NO_SHOW",
                patient_id=appt.patient_id,
                message=(
                    f"Your appointment with {doc_label} on {appt.appointment_date} at {appt.appointment_time} "
                    f"was missed after the {grace_mins}-min grace period and marked NO_SHOW. "
                    "Please book a new slot or contact the clinic."
                ),
                is_essential=True,
            )
        )
        return missed_fu_id

    def detect_overtime_consultations(
        self, actor_id: str, reference_timestamp: datetime | None = None
    ) -> dict:
        server_now = clinic_now_naive()
        now = to_clinic_naive(reference_timestamp) if reference_timestamp is not None else server_now
        all_cons = self.cons_repo.list_all()
        auto_delayed: list[str] = []
        idx = 0
        while idx < len(all_cons):
            c = all_cons[idx]
            if c.status == "IN_PROGRESS":
                elapsed = int((now - c.started_at).total_seconds() // 60)
                if elapsed > c.expected_duration_mins + c.delay_mins:
                    overrun = elapsed - (c.expected_duration_mins + c.delay_mins)
                    c.delay_mins = c.delay_mins + overrun
                    c.status = "DELAYED"
                    auto_delayed.append(c.id)
                    self.wait_service.recalculate_doctor_queue(
                        c.branch_id, c.doctor_id, reference_time=now
                    )
                    self.audit.record(
                        actor_id,
                        "AUTO_DELAY_DETECTED",
                        "CONSULTATION",
                        c.id,
                        new_value={"delayMins": c.delay_mins},
                    )
            idx = idx + 1

        self.db.commit()
        return {"autoDelayedConsultations": auto_delayed}
