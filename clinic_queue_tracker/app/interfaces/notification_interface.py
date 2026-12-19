"""Abstract interface for notification delivery channels (Dependency Inversion)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class NotificationPayload:
    notification_type: str
    message: str
    user_id: str | None = None
    patient_id: str | None = None
    recipient_email: str | None = None
    recipient_phone: str | None = None
    is_essential: bool = True


class INotificationService(ABC):
    """Abstraction that business services depend on for sending notifications."""

    @abstractmethod
    def send(self, payload: NotificationPayload) -> dict:
        """Dispatch notification and return delivery metadata without raising on external failure."""
