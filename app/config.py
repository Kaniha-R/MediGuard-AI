import os
from datetime import timedelta


BASE_DIR = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))


class Config:
    """Base configuration for MediGuard AI."""

    SECRET_KEY = os.environ.get("SECRET_KEY", "mediguard-dev-secret-change-in-env")
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL", f"sqlite:///{os.path.join(BASE_DIR, 'mediguard.db')}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    # Optional Gemini API key (app works 100% deterministically offline without it)
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
    GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.0-flash")

    # Default supply-chain thresholds
    DEFAULT_MAX_TRANSPORT_DISTANCE_KM = float(
        os.environ.get("MAX_TRANSPORT_DISTANCE_KM", 350.0)
    )
    DEFAULT_LOOKBACK_DAYS = int(os.environ.get("PREDICTION_LOOKBACK_DAYS", 30))
    DEFAULT_MIN_DEST_SHELF_LIFE_DAYS = int(
        os.environ.get("MIN_DEST_SHELF_LIFE_DAYS", 3)
    )

    WTF_CSRF_ENABLED = True


class TestingConfig(Config):
    """Configuration for automated unit and integration tests."""

    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SECRET_KEY = "test-secret-key"
    GEMINI_API_KEY = ""
