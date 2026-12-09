from datetime import date

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for

from app.models import (
    AuditLog,
    Facility,
    Medicine,
    ProcurementRecommendation,
    TransferProposal,
)
from app.security import current_demo_user, login_required, write_access_required
from app.services.ai_explainer import explain_facility_medicine_decision
from app.services.expiry import analyze_expiry
from app.services.prediction import predict_all_stockouts
from app.services.procurement import (
    generate_procurement_recommendations,
    update_procurement_status,
)
from app.services.redistribution import (
    generate_transfer_proposals,
    update_proposal_status,
)
from app.services.reports import generate_csv_report

intelligence_bp = Blueprint("intelligence", __name__)


@intelligence_bp.route("/predictions")
@login_required
def predictions():
    fac_id = request.args.get("facility_id", type=int)
    med_id = request.args.get("medicine_id", type=int)
    risk = request.args.get("risk", "").strip()
    q = request.args.get("q", "").strip().lower()

    preds = predict_all_stockouts(
        facility_id=fac_id,
        medicine_id=med_id,
        risk_filter=risk or None,
    )
    if q:
        preds = [
            p
            for p in preds
            if q in p["facility_code"].lower()
            or q in p["facility_name"].lower()
            or q in p["medicine_code"].lower()
            or q in p["medicine_name"].lower()
        ]

    return render_template(
        "predictions.html",
        predictions=preds,
        facilities=Facility.query.order_by(Facility.code.asc()).all(),
        medicines=Medicine.query.order_by(Medicine.code.asc()).all(),
        filters={"facility_id": fac_id, "medicine_id": med_id, "risk": risk, "q": request.args.get("q", "")},
    )


@intelligence_bp.route("/expiry")
@login_required
def expiry():
    fac_id = request.args.get("facility_id", type=int)
    bucket_filter = request.args.get("bucket", "all").strip()
    data = analyze_expiry(facility_id=fac_id)

    records = data["records"]
    if bucket_filter == "expired":
        records = data["buckets"]["expired"]
    elif bucket_filter == "within_7":
        records = data["buckets"]["within_7"]
    elif bucket_filter == "within_15":
        records = data["buckets"]["within_15"]
    elif bucket_filter == "within_30":
        records = data["buckets"]["within_30"]
    elif bucket_filter == "within_60":
        records = data["buckets"]["within_60"]

    return render_template(
        "expiry.html",
        expiry_data=data,
        records=records,
        facilities=Facility.query.order_by(Facility.code.asc()).all(),
        filters={"facility_id": fac_id, "bucket": bucket_filter},
    )


@intelligence_bp.route("/redistribution")
@login_required
def redistribution():
    status_filter = request.args.get("status", "all").strip().lower()
    query = TransferProposal.query.order_by(TransferProposal.created_at.desc())
    if status_filter in ("pending", "approved", "rejected", "completed"):
        query = query.filter_by(status=status_filter)

    proposals = query.all()
    all_proposals = TransferProposal.query.all()
    counts = {
        "all": len(all_proposals),
        "pending": sum(1 for p in all_proposals if p.status == "pending"),
        "approved": sum(1 for p in all_proposals if p.status == "approved"),
        "completed": sum(1 for p in all_proposals if p.status == "completed"),
        "rejected": sum(1 for p in all_proposals if p.status == "rejected"),
    }
    audit_logs = (
        AuditLog.query.filter_by(entity_type="transfer_proposal")
        .order_by(AuditLog.created_at.desc())
        .limit(25)
        .all()
    )

    return render_template(
        "redistribution.html",
        proposals=proposals,
        counts=counts,
        status_filter=status_filter,
        audit_logs=audit_logs,
    )


@intelligence_bp.route("/redistribution/generate", methods=["POST"])
@login_required
@write_access_required
def generate_redistribution():
    user = current_demo_user()
    created = generate_transfer_proposals(persist=True, actor=user["display_name"])
    if created:
        flash(f"Generated {len(created)} new feasible redistribution proposal(s).", "success")
    else:
        flash("No new feasible redistribution proposals needed at current inventory levels.", "info")
    return redirect(url_for("intelligence.redistribution"))


@intelligence_bp.route("/redistribution/<int:proposal_id>/status", methods=["POST"])
@login_required
@write_access_required
def change_proposal_status(proposal_id):
    user = current_demo_user()
    new_status = request.form.get("status", "").strip().lower()
    note = request.form.get("note", "").strip()
    ok, msg = update_proposal_status(proposal_id, new_status, actor=user["display_name"], note=note)
    flash(msg, "success" if ok else "danger")
    return redirect(request.referrer or url_for("intelligence.redistribution"))


@intelligence_bp.route("/procurement")
@login_required
def procurement():
    status_filter = request.args.get("status", "all").strip().lower()
    query = ProcurementRecommendation.query.order_by(ProcurementRecommendation.created_at.desc())
    if status_filter in ("recommended", "ordered", "received", "cancelled"):
        query = query.filter_by(status=status_filter)

    recs = query.all()
    all_recs = ProcurementRecommendation.query.all()
    counts = {
        "all": len(all_recs),
        "recommended": sum(1 for r in all_recs if r.status == "recommended"),
        "ordered": sum(1 for r in all_recs if r.status == "ordered"),
        "received": sum(1 for r in all_recs if r.status == "received"),
        "cancelled": sum(1 for r in all_recs if r.status == "cancelled"),
    }
    total_open_cost = round(
        sum(r.estimated_cost for r in all_recs if r.status in ("recommended", "ordered")), 2
    )
    audit_logs = (
        AuditLog.query.filter_by(entity_type="procurement")
        .order_by(AuditLog.created_at.desc())
        .limit(20)
        .all()
    )

    return render_template(
        "procurement.html",
        recommendations=recs,
        counts=counts,
        status_filter=status_filter,
        total_open_cost=total_open_cost,
        audit_logs=audit_logs,
    )


@intelligence_bp.route("/procurement/generate", methods=["POST"])
@login_required
@write_access_required
def generate_procurement():
    user = current_demo_user()
    created = generate_procurement_recommendations(persist=True, actor=user["display_name"])
    if created:
        flash(f"Generated {len(created)} new procurement recommendation(s).", "success")
    else:
        flash("No new procurement recommendations needed (duplicates prevented for open shortages).", "info")
    return redirect(url_for("intelligence.procurement"))


@intelligence_bp.route("/procurement/<int:rec_id>/status", methods=["POST"])
@login_required
@write_access_required
def change_procurement_status(rec_id):
    user = current_demo_user()
    new_status = request.form.get("status", "").strip().lower()
    ok, msg = update_procurement_status(rec_id, new_status, actor=user["display_name"])
    flash(msg, "success" if ok else "danger")
    return redirect(request.referrer or url_for("intelligence.procurement"))


@intelligence_bp.route("/ai-center")
@login_required
def ai_center():
    facilities = Facility.query.order_by(Facility.code.asc()).all()
    medicines = Medicine.query.order_by(Medicine.code.asc()).all()

    default_fac = Facility.query.filter_by(code="FAC-A").first() or (facilities[0] if facilities else None)
    default_med = Medicine.query.filter_by(code="MED-X").first() or (medicines[0] if medicines else None)

    fac_id = request.args.get("facility_id", type=int) or (default_fac.id if default_fac else None)
    med_id = request.args.get("medicine_id", type=int) or (default_med.id if default_med else None)
    use_gemini = request.args.get("use_gemini") == "1"

    brief = None
    if fac_id and med_id:
        brief = explain_facility_medicine_decision(
            fac_id, med_id, use_gemini=use_gemini, reference_date=date.today()
        )

    return render_template(
        "ai_center.html",
        facilities=facilities,
        medicines=medicines,
        selected_facility_id=fac_id,
        selected_medicine_id=med_id,
        use_gemini=use_gemini,
        brief=brief,
    )


@intelligence_bp.route("/reports")
@login_required
def reports():
    report_cards = [
        {
            "key": "inventory",
            "title": "Current Batch Inventory Report",
            "description": "All active, near-expiry, and expired/quarantined batches with usable status and value.",
        },
        {
            "key": "predictions",
            "title": "Stockout Prediction & Demand Forecast",
            "description": "Days remaining, predicted stockout dates, reorder points, and risk classifications.",
        },
        {
            "key": "expiry",
            "title": "Expiry Intelligence & FEFO Risk",
            "description": "Batches across 7/15/30/60-day horizons, estimated unused units, and FEFO actions.",
        },
        {
            "key": "redistribution",
            "title": "Redistribution Proposals Report",
            "description": "Inter-facility transfer proposals, quantities, transport distances, and approval statuses.",
        },
        {
            "key": "procurement",
            "title": "Procurement Plan Report",
            "description": "Reorder quantities, lead-time demand, safety stock, expected reorder dates, and costs.",
        },
        {
            "key": "audit",
            "title": "System Audit Log",
            "description": "Chronological trail of proposal approvals, completions, stock adjustments, and resets.",
        },
    ]
    recent_logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(15).all()
    return render_template("reports.html", report_cards=report_cards, recent_logs=recent_logs)


@intelligence_bp.route("/reports/download/<report_type>")
@login_required
def download_report(report_type):
    valid = {"inventory", "predictions", "expiry", "redistribution", "procurement", "audit"}
    if report_type not in valid:
        flash("Unknown report type requested.", "danger")
        return redirect(url_for("intelligence.reports"))

    filename, csv_data = generate_csv_report(report_type)
    return Response(
        csv_data,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
