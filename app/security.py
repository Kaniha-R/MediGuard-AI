from datetime import date, datetime
from functools import wraps
import hmac
import secrets

from flask import abort, current_app, flash, redirect, request, session, url_for


DEMO_ROLES = {
    "admin": {
        "username": "demo_admin",
        "display_name": "Alex Rivera (Demo Supply Chain Admin)",
        "role": "Supply Chain Admin",
        "can_write": True,
    },
    "pharmacist": {
        "username": "demo_pharmacist",
        "display_name": "Dr. Priya Nair (Demo Regional Pharmacist)",
        "role": "Regional Pharmacist",
        "can_write": True,
    },
    "viewer": {
        "username": "demo_auditor",
        "display_name": "Jordan Lee (Demo Read-Only Auditor)",
        "role": "Read-Only Auditor",
        "can_write": False,
    },
}


def generate_csrf_token() -> str:
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_hex(32)
    return session["_csrf_token"]


def verify_csrf_token() -> bool:
    if not current_app.config.get("WTF_CSRF_ENABLED", True):
        return True
    expected = session.get("_csrf_token")
    submitted = request.form.get("csrf_token") or request.headers.get("X-CSRFToken")
    if not expected or not submitted:
        return False
    return hmac.compare_digest(str(expected), str(submitted))


def current_demo_user():
    return session.get("demo_user")


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not current_demo_user():
            flash("Please choose a demo profile to enter MediGuard AI.", "info")
            return redirect(url_for("main.login", next=request.path))
        return view_func(*args, **kwargs)

    return wrapped


def write_access_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        user = current_demo_user()
        if not user:
            flash("Please sign in with a demo account first.", "warning")
            return redirect(url_for("main.login"))
        if not user.get("can_write", False):
            flash(
                "Read-Only Auditor demo role cannot modify inventory or approve proposals. Switch to Admin or Pharmacist.",
                "warning",
            )
            return redirect(request.referrer or url_for("main.dashboard"))
        return view_func(*args, **kwargs)

    return wrapped


def parse_positive_int(raw_val, field_name="Value", max_val=1000000):
    try:
        val = int(str(raw_val).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a whole number.")
    if val <= 0 or val > max_val:
        raise ValueError(f"{field_name} must be between 1 and {max_val}.")
    return val


def parse_non_negative_int(raw_val, field_name="Value", max_val=1000000):
    try:
        val = int(str(raw_val).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a whole number.")
    if val < 0 or val > max_val:
        raise ValueError(f"{field_name} must be between 0 and {max_val}.")
    return val


def parse_non_negative_float(raw_val, field_name="Value", max_val=1000000.0):
    try:
        val = float(str(raw_val).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a valid number.")
    if val < 0 or val > max_val:
        raise ValueError(f"{field_name} must be between 0 and {max_val}.")
    return round(val, 2)


def parse_date(raw_val, field_name="Date") -> date:
    try:
        return datetime.strptime(str(raw_val).strip(), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be in YYYY-MM-DD format.")
