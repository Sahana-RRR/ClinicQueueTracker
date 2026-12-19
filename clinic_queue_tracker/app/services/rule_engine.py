"""Smart Rule Engine for No-Show Sweeps, Missed Follow-Ups, and Overtime Delay Detection."""

from datetime import datetime, timezone
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.repositories.clinic_repositories import (
    AppointmentRepository,
    BranchRepository,
    ConsultationRepository,
    FollowUpRepository,
)
from app.services.audit_service import AuditLogService
from app.services.waiting_time_service import WaitingTimeService


class RuleEngineService:
    """Applies automated clinic operational rules idempotently."""

    def __init__(self, db: Session, notifier: INotificationService) -> None:
        self.db = db
        self.notifier = notifier
        self.appt_repo = AppointmentRepository(db)
        self.branch_repo = BranchRepository(db)
        self.fu_repo = FollowUpRepository(db)
        self.cons_repo = ConsultationRepository(db)
        self.wait_service = WaitingTimeService(db, notifier)
        self.audit = AuditLogService(db)

    def run_no_show_sweep(
        self,
        actor_id: str,
        branch_id: str | None = None,
        reference_timestamp: datetime | None = None,
    ) -> dict:
        now = (
            reference_timestamp
            if reference_timestamp is not None
            else datetime.now(timezone.utc).replace(tzinfo=None)
        )
        scheduled = self.appt_repo.list_scheduled_for_sweep(branch_id=branch_id)
        marked_no_show: list[str] = []
        marked_missed_follow_ups: list[str] = []

        idx = 0
        while idx < len(scheduled):
            appt = scheduled[idx]
            cfg = self.branch_repo.get_settings(appt.branch_id)
            grace_mins = cfg.no_show_grace_mins if cfg is not None else 15
            slot_dt = datetime.strptime(f"{appt.appointment_date} {appt.appointment_time}", "%Y-%m-%d %H:%M")
            elapsed_after_slot = (now - slot_dt).total_seconds() / 60.0

            if elapsed_after_slot > grace_mins:
                appt.status = "NO_SHOW"
                marked_no_show.append(appt.id)

                if appt.follow_up_id is not None:
                    fu = self.fu_repo.get_by_id(appt.follow_up_id)
                    if fu is not None and fu.status == "BOOKED":
                        fu.status = "MISSED"
                        marked_missed_follow_ups.append(fu.id)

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
                            f"Appointment {appt.appointment_code} was marked NO_SHOW after the grace period. "
                            "Please contact the clinic to reschedule."
                        ),
                        is_essential=True,
                    )
                )
            idx = idx + 1

        self.db.commit()
        return {
            "evaluatedCount": len(scheduled),
            "markedNoShowCount": len(marked_no_show),
            "markedNoShowIds": marked_no_show,
            "markedMissedFollowUpsCount": len(marked_missed_follow_ups),
            "markedMissedFollowUpIds": marked_missed_follow_ups,
        }

    def detect_overtime_consultations(
        self, actor_id: str, reference_timestamp: datetime | None = None
    ) -> dict:
        now = (
            reference_timestamp
            if reference_timestamp is not None
            else datetime.now(timezone.utc).replace(tzinfo=None)
        )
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
