"""Notification engine implementations behind INotificationService."""

import smtplib
from email.message import EmailMessage
from sqlalchemy.orm import Session

from app.config import settings
from app.interfaces.notification_interface import INotificationService, NotificationPayload
from app.models.domain_models import NotificationRecord
from app.repositories.clinic_repositories import NotificationRepository, PatientRepository


class ConsoleNotificationService(INotificationService):
    """Default channel: prints formatted alert and persists record in notifications table."""

    def __init__(self, db: Session) -> None:
        self.repo = NotificationRepository(db)

    def send(self, payload: NotificationPayload) -> dict:
        rec = NotificationRecord(
            user_id=payload.user_id,
            patient_id=payload.patient_id,
            notification_type=payload.notification_type,
            channel="CONSOLE",
            message=payload.message,
            delivery_status="SENT",
        )
        self.repo.create(rec)
        print(f"[NOTIFY:{payload.notification_type}] {payload.message}")
        return {"channel": "CONSOLE", "status": "SENT", "id": rec.id}


class EmailNotificationService(INotificationService):
    """Optional SMTP channel with missing-contact graceful skip and failure isolation."""

    def __init__(self, db: Session) -> None:
        self.repo = NotificationRepository(db)

    def send(self, payload: NotificationPayload) -> dict:
        if payload.recipient_email is None or payload.recipient_email == "":
            rec = NotificationRecord(
                user_id=payload.user_id,
                patient_id=payload.patient_id,
                notification_type=payload.notification_type,
                channel="EMAIL",
                message=payload.message,
                delivery_status="FAILED",
                error_detail="Missing recipient email; handled via Console fallback",
            )
            self.repo.create(rec)
            return {"channel": "EMAIL", "status": "FAILED", "reason": "NO_EMAIL"}

        if not settings.smtp_enabled:
            rec = NotificationRecord(
                user_id=payload.user_id,
                patient_id=payload.patient_id,
                notification_type=payload.notification_type,
                channel="EMAIL",
                message=payload.message,
                delivery_status="SENT",
                error_detail="Simulated SMTP (SMTP_ENABLED=false)",
            )
            self.repo.create(rec)
            return {"channel": "EMAIL", "status": "SENT", "simulated": True}

        try:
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
            rec = NotificationRecord(
                user_id=payload.user_id,
                patient_id=payload.patient_id,
                notification_type=payload.notification_type,
                channel="EMAIL",
                message=payload.message,
                delivery_status="SENT",
            )
            self.repo.create(rec)
            return {"channel": "EMAIL", "status": "SENT"}
        except Exception as exc:  # Never let external SMTP error roll back DB transactions
            rec = NotificationRecord(
                user_id=payload.user_id,
                patient_id=payload.patient_id,
                notification_type=payload.notification_type,
                channel="EMAIL",
                message=payload.message,
                delivery_status="FAILED",
                error_detail=str(exc),
            )
            self.repo.create(rec)
            return {"channel": "EMAIL", "status": "FAILED", "error": str(exc)}


class SMSNotificationService(INotificationService):
    """Optional SMS adapter stub with missing-phone handling and error isolation."""

    def __init__(self, db: Session) -> None:
        self.repo = NotificationRepository(db)

    def send(self, payload: NotificationPayload) -> dict:
        if payload.recipient_phone is None or payload.recipient_phone == "":
            return {"channel": "SMS", "status": "SKIPPED", "reason": "NO_PHONE"}
        rec = NotificationRecord(
            user_id=payload.user_id,
            patient_id=payload.patient_id,
            notification_type=payload.notification_type,
            channel="SMS",
            message=payload.message,
            delivery_status="SENT",
            error_detail="SMS gateway stub",
        )
        self.repo.create(rec)
        return {"channel": "SMS", "status": "SENT"}


class CompositeNotificationService(INotificationService):
    """Dispatches notifications across channels with opt-out checks and full error isolation."""

    def __init__(self, db: Session, channels: list[INotificationService]) -> None:
        self.db = db
        self.channels = channels
        self.patient_repo = PatientRepository(db)
        self.notif_repo = NotificationRepository(db)

    def send(self, payload: NotificationPayload) -> dict:
        # Check patient opt-out preference for non-essential alerts
        if payload.patient_id is not None:
            patient = self.patient_repo.get_by_id(payload.patient_id)
            if patient is not None:
                if payload.recipient_email is None:
                    payload.recipient_email = patient.email
                if payload.recipient_phone is None:
                    payload.recipient_phone = patient.phone
                if payload.user_id is None:
                    payload.user_id = patient.user_id
                if not payload.is_essential and not patient.allow_nonessential_notifications:
                    rec = NotificationRecord(
                        user_id=payload.user_id,
                        patient_id=payload.patient_id,
                        notification_type=payload.notification_type,
                        channel="CONSOLE",
                        message=payload.message,
                        delivery_status="SKIPPED_OPT_OUT",
                    )
                    self.notif_repo.create(rec)
                    return {"status": "SKIPPED_OPT_OUT"}

        results: list[dict] = []
        idx = 0
        while idx < len(self.channels):
            channel = self.channels[idx]
            try:
                res = channel.send(payload)
                results.append(res)
            except Exception as exc:
                results.append({"status": "FAILED", "error": str(exc)})
            idx = idx + 1
        return {"results": results}
