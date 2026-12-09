from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from app.extensions import db
from app.models import (
    AuditLog,
    Facility,
    Medicine,
    ProcurementRecommendation,
    SystemSetting,
    TransferProposal,
)
from app.security import (
    DEMO_ROLES,
    current_demo_user,
    login_required,
    parse_non_negative_float,
    parse_positive_int,
    write_access_required,
)
from app.services.expiry import analyze_expiry
from app.services.prediction import predict_all_stockouts, predict_stockout
from app.services.seed import seed_database

main_bp = Blueprint("main", __name__)


@main_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        role_key = request.form.get("role_key", "admin").strip()
        if role_key not in DEMO_ROLES:
            flash("Invalid demo role selected.", "danger")
            return redirect(url_for("main.login"))

        custom_name = request.form.get("display_name", "").strip()
        profile = dict(DEMO_ROLES[role_key])
        if custom_name:
            profile["display_name"] = f"{custom_name[:60]} ({profile['role']})"

        session["demo_user"] = profile
        session.permanent = True
        flash(f"Signed in as {profile['display_name']} (Demo Session).", "success")
        next_url = request.args.get("next")
        if next_url and next_url.startswith("/") and not next_url.startswith("//"):
            return redirect(next_url)
        return redirect(url_for("main.dashboard"))

    return render_template("login.html", demo_roles=DEMO_ROLES, current_user=current_demo_user())


@main_bp.route("/logout", methods=["POST"])
def logout():
    session.pop("demo_user", None)
    flash("Signed out of demo session.", "info")
    return redirect(url_for("main.login"))


@main_bp.route("/")
@login_required
def dashboard():
    ref = date.today()
    facilities = Facility.query.filter_by(is_active=True).order_by(Facility.code.asc()).all()
    medicines = Medicine.query.order_by(Medicine.code.asc()).all()

    predictions = predict_all_stockouts(reference_date=ref)
    expiry_summary = analyze_expiry(reference_date=ref)

    critical_alerts = [p for p in predictions if p["risk_level"] == "Critical"]
    high_alerts = [p for p in predictions if p["risk_level"] == "High"]

    pending_proposals = (
        TransferProposal.query.filter_by(status="pending")
        .order_by(TransferProposal.created_at.desc())
        .all()
    )
    open_procurements = (
        ProcurementRecommendation.query.filter(
            ProcurementRecommendation.status.in_(["recommended", "ordered"])
        )
        .order_by(ProcurementRecommendation.created_at.desc())
        .all()
    )

    total_inventory_value = round(sum(p["inventory_value"] for p in predictions), 2)
    total_usable_units = sum(p["usable_stock"] for p in predictions)
    total_expired_units = sum(p["expired_stock"] for p in predictions)

    risk_counts = {
        "Critical": sum(1 for p in predictions if p["risk_level"] == "Critical"),
        "High": sum(1 for p in predictions if p["risk_level"] == "High"),
        "Medium": sum(1 for p in predictions if p["risk_level"] == "Medium"),
        "Low": sum(1 for p in predictions if p["risk_level"] == "Low"),
    }

    # Demo Scenario spotlight (FAC-A, FAC-B, FAC-C for MED-X)
    med_x = Medicine.query.filter_by(code="MED-X").first()
    fac_a = Facility.query.filter_by(code="FAC-A").first()
    fac_b = Facility.query.filter_by(code="FAC-B").first()
    fac_c = Facility.query.filter_by(code="FAC-C").first()
    demo_spotlight = None
    if med_x and fac_a and fac_b and fac_c:
        pa = predict_stockout(fac_a.id, med_x.id, reference_date=ref)
        pb = predict_stockout(fac_b.id, med_x.id, reference_date=ref)
        pc = predict_stockout(fac_c.id, med_x.id, reference_date=ref)
        med_x_proposal = TransferProposal.query.filter_by(
            medicine_id=med_x.id,
            destination_facility_id=fac_a.id,
        ).order_by(TransferProposal.id.desc()).first()
        demo_spotlight = {
            "medicine": med_x,
            "fac_a": pa,
            "fac_b": pb,
            "fac_c": pc,
            "proposal": med_x_proposal,
        }

    recent_audit = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(6).all()

    return render_template(
        "dashboard.html",
        total_facilities=len(facilities),
        total_medicines=len(medicines),
        critical_count=len(critical_alerts),
        high_count=len(high_alerts),
        near_expiry_count=expiry_summary["counts"]["total_near_expiry"],
        expired_count=expiry_summary["counts"]["expired"],
        redistribution_count=len(pending_proposals),
        procurement_count=len(open_procurements),
        total_inventory_value=total_inventory_value,
        total_usable_units=total_usable_units,
        total_expired_units=total_expired_units,
        risk_counts=risk_counts,
        top_alerts=predictions[:8],
        pending_proposals=pending_proposals[:5],
        expiry_counts=expiry_summary["counts"],
        demo_spotlight=demo_spotlight,
        recent_audit=recent_audit,
    )


@main_bp.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        user = current_demo_user()
        if not user or not user.get("can_write"):
            flash("Read-Only Auditor cannot modify system settings.", "warning")
            return redirect(url_for("main.settings"))

        try:
            max_dist = parse_non_negative_float(
                request.form.get("max_transport_distance_km"), "Max Transport Distance (km)", 5000.0
            )
            lookback = parse_positive_int(
                request.form.get("prediction_lookback_days"), "Prediction Lookback Days", 365
            )
            min_shelf = parse_positive_int(
                request.form.get("min_destination_shelf_life_days"), "Min Destination Shelf Life (days)", 180
            )
        except ValueError as err:
            flash(str(err), "danger")
            return redirect(url_for("main.settings"))

        updates = {
            "max_transport_distance_km": str(max_dist),
            "prediction_lookback_days": str(lookback),
            "min_destination_shelf_life_days": str(min_shelf),
        }
        for k, v in updates.items():
            s = db.session.get(SystemSetting, k)
            if s:
                s.value = v
            else:
                db.session.add(SystemSetting(key=k, value=v))

        db.session.add(
            AuditLog(
                entity_type="settings",
                action="settings_updated",
                actor=user["display_name"],
                details=f"Updated settings: {updates}",
            )
        )
        db.session.commit()
        flash("Supply-chain simulation parameters updated.", "success")
        return redirect(url_for("main.settings"))

    all_settings = {s.key: s.value for s in SystemSetting.query.all()}
    return render_template("settings.html", settings=all_settings)


@main_bp.route("/demo-reset", methods=["POST"])
@login_required
@write_access_required
def reset_demo():
    user = current_demo_user()
    result = seed_database(reset=True, actor=user["display_name"])
    flash(
        f"Demo Scenario reset successfully: {result['facilities']} facilities, "
        f"{result['medicines']} medicines, {result['proposals']} transfer proposals, "
        f"and {result['procurements']} procurement recommendations restored.",
        "success",
    )
    next_target = request.form.get("next") or url_for("main.dashboard")
    if next_target.startswith("/") and not next_target.startswith("//"):
        return redirect(next_target)
    return redirect(url_for("main.dashboard"))
