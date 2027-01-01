"""Application configuration loaded from environment variables."""

import os
import secrets

from app.utils.custom_algorithms import custom_trim


class Settings:
    """Centralized configuration container without external dotenv dependency."""

    def __init__(self) -> None:
        self._load_env_file(".env")
        self.app_env: str = os.environ.get("APP_ENV", "development")
        self.clinic_timezone: str = os.environ.get("CLINIC_TIMEZONE", "Asia/Kolkata")
        self.database_url: str = os.environ.get(
            "DATABASE_URL",
            "postgresql+psycopg://postgres:postgres@localhost:5432/clinic_tracker",
        )
        raw_secret = custom_trim(os.environ.get("JWT_SECRET_KEY", ""))
        if raw_secret == "" or raw_secret == "change-this-super-secret-jwt-key-in-production":
            if self.app_env == "production":
                raise RuntimeError(
                    "JWT_SECRET_KEY environment variable must be set to a strong secret in production"
                )
            self.jwt_secret_key: str = secrets.token_urlsafe(32)
        else:
            self.jwt_secret_key = raw_secret
        self.jwt_algorithm: str = os.environ.get("JWT_ALGORITHM", "HS256")
        self.jwt_expire_minutes: int = int(os.environ.get("JWT_EXPIRE_MINUTES", "60"))
        self.smtp_enabled: bool = os.environ.get("SMTP_ENABLED", "false") == "true"
        self.smtp_host: str = os.environ.get("SMTP_HOST", "localhost")
        self.smtp_port: int = int(os.environ.get("SMTP_PORT", "587"))
        self.smtp_username: str = os.environ.get("SMTP_USERNAME", "")
        self.smtp_password: str = os.environ.get("SMTP_PASSWORD", "")
        self.smtp_from_email: str = os.environ.get("SMTP_FROM_EMAIL", "noreply@clinictracker.local")
        self.auto_no_show_sweep_seconds: int = int(os.environ.get("AUTO_NO_SHOW_SWEEP_SECONDS", "60"))

    def _load_env_file(self, path: str) -> None:
        if not os.path.exists(path):
            return
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.readlines()
        idx = 0
        while idx < len(lines):
            raw = custom_trim(lines[idx])
            if raw and not raw.startswith("#") and "=" in raw:
                eq_pos = raw.find("=")
                key = custom_trim(raw[:eq_pos])
                val = custom_trim(raw[eq_pos + 1 :])
                if key not in os.environ:
                    os.environ[key] = val
            idx = idx + 1


settings = Settings()
