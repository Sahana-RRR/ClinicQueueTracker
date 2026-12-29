"""Dynamic waiting-time estimation engine using explicit loops (no sum/max/min/abs)."""

from datetime import datetime
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.repositories.clinic_repositories import (
    BranchRepository,
    ConsultationRepository,
    QueueRepository,
)
from app.utils.custom_algorithms import (
    calculate_waiting_times_manual,
    clamp_positive_floor,
    custom_abs,
)
from app.utils.time_utils import clinic_now_naive


class WaitingTimeService:
    """Computes dynamic queue wait times accounting for active consultation delays and floor clamping."""

    def __init__(self, db: Session, notifier: INotificationService) -> None:
        self.db = db
        self.notifier = notifier
        self.queue_repo = QueueRepository(db)
        self.cons_repo = ConsultationRepository(db)
        self.branch_repo = BranchRepository(db)

    def recalculate_doctor_queue(
        self,
        branch_id: str,
        doctor_id: str,
        notify_threshold_mins: int | None = None,
        reference_time: datetime | None = None,
        previous_positions: dict[str, int] | None = None,
    ) -> list[dict]:
        now = reference_time if reference_time is not None else clinic_now_naive()
        waiting = self.queue_repo.get_waiting_for_doctor(branch_id, doctor_id)

        active_cons = self.cons_repo.get_active_for_doctor(doctor_id)
        active_remaining = 0
        if active_cons is not None and active_cons.branch_id == branch_id:
            elapsed_seconds = (now - active_cons.started_at).total_seconds()
            elapsed_mins = int(elapsed_seconds // 60)
            if elapsed_mins < 0:
                elapsed_mins = 0
            projected_total = active_cons.expected_duration_mins + active_cons.delay_mins
            if elapsed_mins > projected_total:
                overrun = elapsed_mins - projected_total
                active_cons.delay_mins = active_cons.delay_mins + overrun
                active_cons.status = "DELAYED"
                projected_total = active_cons.expected_duration_mins + active_cons.delay_mins
            raw_remaining = projected_total - elapsed_mins
            active_remaining = clamp_positive_floor(raw_remaining, 3)

        deltas = calculate_waiting_times_manual(active_remaining, waiting, floor_mins=3)

        threshold = notify_threshold_mins
        if threshold is None:
            cfg = self.branch_repo.get_settings(branch_id)
            threshold = cfg.wait_notify_threshold_mins if cfg is not None else 5

        summary: list[dict] = []
        idx = 0
        while idx < len(deltas):
            entry, prev_wait = deltas[idx]
            prev_pos = (
                previous_positions.get(entry.id)
                if previous_positions is not None
                else None
            )
            position_changed = prev_pos is not None and prev_pos != entry.queue_position
            last_notified = entry.last_notified_wait_mins
            should_notify = False
            if last_notified is None:
                should_notify = position_changed
                entry.last_notified_wait_mins = entry.estimated_wait_mins
            else:
                diff = custom_abs(entry.estimated_wait_mins - last_notified)
                if diff >= threshold or position_changed:
                    should_notify = True
                    entry.last_notified_wait_mins = entry.estimated_wait_mins

            if should_notify:
                self.notifier.send(
                    NotificationPayload(
                        notification_type="WAIT_TIME_UPDATED",
                        patient_id=entry.patient_id,
                        message=(
                            f"Your estimated waiting time updated to {entry.estimated_wait_mins} mins "
                            f"(Queue position #{entry.queue_position})."
                        ),
                        is_essential=True,
                    )
                )

            summary.append(
                {
                    "queueEntryId": entry.id,
                    "patientId": entry.patient_id,
                    "queuePosition": entry.queue_position,
                    "previousWaitMins": prev_wait,
                    "estimatedWaitMins": entry.estimated_wait_mins,
                }
            )
            idx = idx + 1

        self.db.flush()
        return summary
