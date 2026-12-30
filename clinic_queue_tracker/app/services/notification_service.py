"""Notification engine implementations behind INotificationService."""

import smtplib
from email.message import EmailMessage
from sqlalchemy.orm import Session

from app.config import settings
from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.models.domain_models import NotificationRecord
from app.repositories.clinic_repositories import NotificationRepository, PatientRepository


def _persist_notification(
    repo: NotificationRepository,
    payload: NotificationPayload,
    channel: str,
    delivery_status: str,
    error_detail: str | None = None,
) -> NotificationRecord:
    """Create and flush a NotificationRecord with consistent fields."""
    rec = NotificationRecord(
        user_id=payload.user_id,
        patient_id=payload.patient_id,
        notification_type=payload.notification_type,
        channel=channel,
        message=payload.message,
        delivery_status=delivery_status,
        error_detail=error_detail,
    )
    return repo.create(rec)


class ConsoleNotificationService(INotificationService):
    """Default channel: prints formatted alert and persists record in notifications table."""

    def __init__(self, db: Session) -> None:
        self.repo = NotificationRepository(db)

    def send(self, payload: NotificationPayload) -> dict:
        rec = _persist_notification(self.repo, payload, channel="CONSOLE", delivery_status="SENT")
        print(f"[NOTIFY:{payload.notification_type}] {payload.message}")
        return {"channel": "CONSOLE", "status": "SENT", "id": rec.id}


class EmailNotificationService(INotificationService):
    """Optional SMTP channel with missing-contact graceful skip and failure isolation."""

    def __init__(self, db: Session) -> None:
        self.repo = NotificationRepository(db)

    def send(self, payload: NotificationPayload) -> dict:
        if payload.recipient_email is None or payload.recipient_email == "":
            _persist_notification(
                self.repo,
                payload,
                channel="EMAIL",
                delivery_status="FAILED",
                error_detail="Missing recipient email; handled via Console fallback",
            )
            return {"channel": "EMAIL", "status": "FAILED", "reason": "NO_EMAIL"}

        if not settings.smtp_enabled:
            _persist_notification(
                self.repo,
                payload,
                channel="EMAIL",
                delivery_status="SENT",
                error_detail="Simulated SMTP (SMTP_ENABLED=false)",
            )
            return {"channel": "EMAIL", "status": "SENT", "simulated": True}

        try:
            self._deliver_via_smtp(payload)
            _persist_notification(self.repo, payload, channel="EMAIL", delivery_status="SENT")
            return {"channel": "EMAIL", "status": "SENT"}
        except Exception as exc:  # Never let external SMTP error roll back DB transactions
            _persist_notification(
                self.repo,
                payload,
                channel="EMAIL",
                delivery_status="FAILED",
                error_detail=str(exc),
            )
            return {"channel": "EMAIL", "status": "FAILED", "error": str(exc)}

    def _deliver_via_smtp(self, payload: NotificationPayload) -> None:
        msg = EmailMessage()
        msg["Subject"] = f"Clinic Queue Alert: {payload.notification_type}"
        msg["From"] = settings.smtp_from_email
        msg["To"] = payload.recipient_email
        msg.set_content(payload.message)
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=3) as server:
            server.starttls()
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(msg)


class SMSNotificationService(INotificationService):
    """Optional SMS adapter stub with missing-phone handling and error isolation."""

    def __init__(self, db: Session) -> None:
        self.repo = NotificationRepository(db)

    def send(self, payload: NotificationPayload) -> dict:
        if payload.recipient_phone is None or payload.recipient_phone == "":
            return {"channel": "SMS", "status": "SKIPPED", "reason": "NO_PHONE"}
        _persist_notification(
            self.repo,
            payload,
            channel="SMS",
            delivery_status="SENT",
            error_detail="SMS gateway stub",
        )
        return {"channel": "SMS", "status": "SENT"}


class CompositeNotificationService(INotificationService):
    """Dispatches notifications across channels with opt-out checks and full error isolation."""

    def __init__(self, db: Session, channels: list[INotificationService]) -> None:
        self.db = db
        self.channels = channels
        self.patient_repo = PatientRepository(db)
        self.notif_repo = NotificationRepository(db)

    def send(self, payload: NotificationPayload) -> dict:
        if self._enrich_and_check_opt_out(payload):
            _persist_notification(
                self.notif_repo, payload, channel="CONSOLE", delivery_status="SKIPPED_OPT_OUT"
            )
            return {"status": "SKIPPED_OPT_OUT"}

        results: list[dict] = []
        idx = 0
        while idx < len(self.channels):
            channel = self.channels[idx]
            try:
                results.append(channel.send(payload))
            except Exception as exc:
                results.append({"status": "FAILED", "error": str(exc)})
            idx = idx + 1
        return {"results": results}

    def _enrich_and_check_opt_out(self, payload: NotificationPayload) -> bool:
        """Fill missing contact details from the patient record; return True if opted out."""
        if payload.patient_id is None:
            return False
        patient = self.patient_repo.get_by_id(payload.patient_id)
        if patient is None:
            return False
        if payload.recipient_email is None:
            payload.recipient_email = patient.email
        if payload.recipient_phone is None:
            payload.recipient_phone = patient.phone
        if payload.user_id is None:
            payload.user_id = patient.user_id
        return not payload.is_essential and not patient.allow_nonessential_notifications
