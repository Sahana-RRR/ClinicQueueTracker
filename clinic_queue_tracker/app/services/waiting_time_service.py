"""Dynamic waiting-time estimation engine using explicit loops (no sum/max/min/abs)."""

from datetime import datetime
from sqlalchemy.orm import Session

from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.repositories.clinic_repositories import (
    BranchRepository,
    ConsultationRepository,
    QueueRepository,
)
from app.utils.constants import (
    DEFAULT_WAIT_NOTIFY_THRESHOLD_MINS,
    MIN_ACTIVE_REMAINING_FLOOR_MINS,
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
        active_remaining = self._compute_active_remaining_mins(branch_id, doctor_id, now)
        deltas = calculate_waiting_times_manual(
            active_remaining, waiting, floor_mins=MIN_ACTIVE_REMAINING_FLOOR_MINS
        )
        threshold = self._resolve_notify_threshold(branch_id, notify_threshold_mins)

        summary: list[dict] = []
        idx = 0
        while idx < len(deltas):
            entry, prev_wait = deltas[idx]
            prev_pos = (
                previous_positions.get(entry.id)
                if previous_positions is not None
                else None
            )
            if self._should_notify_wait_change(entry, prev_pos, threshold):
                self._notify_wait_update(entry)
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

    def _compute_active_remaining_mins(
        self, branch_id: str, doctor_id: str, now: datetime
    ) -> int:
        active_cons = self.cons_repo.get_active_for_doctor(doctor_id)
        if active_cons is None or active_cons.branch_id != branch_id:
            return 0

        elapsed_mins = int((now - active_cons.started_at).total_seconds() // 60)
        if elapsed_mins < 0:
            elapsed_mins = 0
        projected_total = active_cons.expected_duration_mins + active_cons.delay_mins
        if elapsed_mins > projected_total:
            overrun = elapsed_mins - projected_total
            active_cons.delay_mins = active_cons.delay_mins + overrun
            active_cons.status = "DELAYED"
            projected_total = active_cons.expected_duration_mins + active_cons.delay_mins
        raw_remaining = projected_total - elapsed_mins
        return clamp_positive_floor(raw_remaining, MIN_ACTIVE_REMAINING_FLOOR_MINS)

    def _resolve_notify_threshold(
        self, branch_id: str, notify_threshold_mins: int | None
    ) -> int:
        if notify_threshold_mins is not None:
            return notify_threshold_mins
        cfg = self.branch_repo.get_settings(branch_id)
        return cfg.wait_notify_threshold_mins if cfg is not None else DEFAULT_WAIT_NOTIFY_THRESHOLD_MINS

    def _should_notify_wait_change(
        self, entry, prev_pos: int | None, threshold: int
    ) -> bool:
        position_changed = prev_pos is not None and prev_pos != entry.queue_position
        last_notified = entry.last_notified_wait_mins
        if last_notified is None:
            entry.last_notified_wait_mins = entry.estimated_wait_mins
            return position_changed
        diff = custom_abs(entry.estimated_wait_mins - last_notified)
        if diff >= threshold or position_changed:
            entry.last_notified_wait_mins = entry.estimated_wait_mins
            return True
        return False

    def _notify_wait_update(self, entry) -> None:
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
