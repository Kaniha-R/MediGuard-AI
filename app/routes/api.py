from datetime import date

from flask import Blueprint, jsonify

from app.extensions import db
from app.models import Facility, Medicine, StockBatch
from app.security import login_required
from app.services.analytics import get_consumption_stats
from app.services.expiry import analyze_expiry
from app.services.prediction import predict_all_stockouts

api_bp = Blueprint("api", __name__, url_prefix="/api")


@api_bp.route("/dashboard-charts")
@login_required
def dashboard_charts():
    ref = date.today()
    preds = predict_all_stockouts(reference_date=ref)
    exp = analyze_expiry(reference_date=ref)

    risk_counts = {
        "Critical": sum(1 for p in preds if p["risk_level"] == "Critical"),
        "High": sum(1 for p in preds if p["risk_level"] == "High"),
        "Medium": sum(1 for p in preds if p["risk_level"] == "Medium"),
        "Low": sum(1 for p in preds if p["risk_level"] == "Low"),
    }

    # Per-facility usable stock vs daily demand summary
    facilities = Facility.query.filter_by(is_active=True).order_by(Facility.code.asc()).all()
    fac_labels = []
    fac_usable = []
    fac_daily_demand = []
    for f in facilities:
        fp = [p for p in preds if p["facility_id"] == f.id]
        fac_labels.append(f.code)
        fac_usable.append(sum(p["usable_stock"] for p in fp))
        fac_daily_demand.append(round(sum(p["effective_daily_demand"] for p in fp), 2))

    # Expiry horizon counts
    expiry_buckets = {
        "Expired": exp["counts"]["expired"],
        "1-7 Days": exp["counts"]["within_7"],
        "8-15 Days": exp["counts"]["within_15"],
        "16-30 Days": exp["counts"]["within_30"],
        "31-60 Days": exp["counts"]["within_60"],
    }

    return jsonify(
        {
            "risk_counts": risk_counts,
            "facility_labels": fac_labels,
            "facility_usable_stock": fac_usable,
            "facility_daily_demand": fac_daily_demand,
            "expiry_buckets": expiry_buckets,
        }
    )


@api_bp.route("/medicine/<int:medicine_id>/chart")
@login_required
def medicine_chart(medicine_id):
    med = db.get_or_404(Medicine, medicine_id)
    facilities = Facility.query.filter_by(is_active=True).order_by(Facility.code.asc()).all()

    datasets = []
    labels = []
    for f in facilities:
        stats = get_consumption_stats(f.id, med.id)
        if not stats["series"]:
            continue
        if not labels:
            labels = [pt["date"] for pt in stats["series"]]
        datasets.append(
            {
                "label": f"{f.code} ({stats['avg_daily_consumption']:.2f}/d)",
                "data": [pt["qty"] for pt in stats["series"]],
            }
        )

    return jsonify({"medicine": med.code, "labels": labels, "datasets": datasets})


@api_bp.route("/batches/<int:batch_id>")
@login_required
def batch_detail_json(batch_id):
    b = db.get_or_404(StockBatch, batch_id)
    ref = date.today()
    dte = b.days_to_expiry(ref)
    return jsonify(
        {
            "id": b.id,
            "batch_number": b.batch_number,
            "facility": f"{b.facility.code} — {b.facility.name}",
            "medicine": f"{b.medicine.code} — {b.medicine.name}",
            "quantity": b.quantity,
            "initial_quantity": b.initial_quantity,
            "unit": b.medicine.unit,
            "manufacture_date": b.manufacture_date.isoformat() if b.manufacture_date else "N/A",
            "expiry_date": b.expiry_date.isoformat(),
            "received_date": b.received_date.isoformat() if b.received_date else "N/A",
            "days_to_expiry": dte,
            "is_usable": bool(b.status == "active" and dte > 0),
            "status": b.status,
            "supplier_name": b.supplier_name,
            "unit_cost": b.effective_unit_cost(),
            "total_value": round(b.quantity * b.effective_unit_cost(), 2),
            "notes": b.notes or "",
        }
    )
