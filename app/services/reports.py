import csv
import io
from datetime import date

from app.models import AuditLog, ProcurementRecommendation, StockBatch, TransferProposal
from app.services.expiry import analyze_expiry
from app.services.prediction import predict_all_stockouts


def _safe_cell(val):
    """Neutralize CSV formula injection for spreadsheet safety."""
    if val is None:
        return ""
    s = str(val)
    if s and s[0] in ("=", "+", "-", "@"):
        return "'" + s
    return s


def _to_csv(headers: list, rows: list) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_safe_cell(c) for c in row])
    return output.getvalue()


def generate_csv_report(report_type: str, reference_date: date = None) -> tuple[str, str]:
    """Return (filename, csv_content) for the requested report_type."""
    ref = reference_date or date.today()
    stamp = ref.strftime("%Y%m%d")

    if report_type == "inventory":
        batches = (
            StockBatch.query.filter(StockBatch.quantity > 0)
            .order_by(StockBatch.facility_id.asc(), StockBatch.expiry_date.asc())
            .all()
        )
        headers = [
            "Facility Code",
            "Facility Name",
            "Medicine Code",
            "Medicine Name",
            "Batch Number",
            "Quantity",
            "Unit",
            "Expiry Date",
            "Days To Expiry",
            "Usable Status",
            "Unit Cost",
            "Total Value",
            "Supplier",
            "Data Notice",
        ]
        rows = []
        for b in batches:
            dte = (b.expiry_date - ref).days
            usable = "Usable" if (b.status == "active" and dte > 0) else "Expired/Quarantined"
            uc = b.effective_unit_cost()
            rows.append(
                [
                    b.facility.code,
                    b.facility.name,
                    b.medicine.code,
                    b.medicine.name,
                    b.batch_number,
                    b.quantity,
                    b.medicine.unit,
                    b.expiry_date.isoformat(),
                    dte,
                    usable,
                    f"{uc:.2f}",
                    f"{uc * b.quantity:.2f}",
                    b.supplier_name,
                    "Simulated Prototype Data",
                ]
            )
        return f"mediguard_inventory_{stamp}.csv", _to_csv(headers, rows)

    if report_type == "predictions":
        preds = predict_all_stockouts(reference_date=ref)
        headers = [
            "Facility Code",
            "Facility Name",
            "Medicine Code",
            "Medicine Name",
            "Usable Stock",
            "Expired Stock Excluded",
            "Safety Stock",
            "Lead Time (Days)",
            "Avg Daily Consumption",
            "Forecast Daily Demand",
            "Days Remaining",
            "Predicted Stockout Date",
            "Reorder Point",
            "Shortage Qty",
            "Risk Level",
            "Model Method",
            "Model MAE",
        ]
        rows = [
            [
                p["facility_code"],
                p["facility_name"],
                p["medicine_code"],
                p["medicine_name"],
                p["usable_stock"],
                p["expired_stock"],
                p["safety_stock"],
                p["supplier_lead_time_days"],
                p["avg_daily_consumption"],
                p["forecast_daily_demand"],
                p["days_remaining"] if p["days_remaining"] is not None else "N/A",
                p["predicted_stockout_date"].isoformat() if p["predicted_stockout_date"] else "N/A",
                p["reorder_point"],
                p["shortage_qty"],
                p["risk_level"],
                p["model_method"],
                p["model_mae"] if p["model_mae"] is not None else "N/A",
            ]
            for p in preds
        ]
        return f"mediguard_stockout_predictions_{stamp}.csv", _to_csv(headers, rows)

    if report_type == "expiry":
        exp = analyze_expiry(reference_date=ref)
        headers = [
            "Bucket",
            "Facility Code",
            "Medicine Code",
            "Medicine Name",
            "Batch Number",
            "Quantity",
            "Expiry Date",
            "Days To Expiry",
            "Daily Consumption",
            "Estimated Unused Qty",
            "Value At Risk",
            "Transfer Eligible",
            "FEFO Action",
        ]
        rows = [
            [
                r["bucket"],
                r["facility_code"],
                r["medicine_code"],
                r["medicine_name"],
                r["batch_number"],
                r["quantity"],
                r["expiry_date"].isoformat(),
                r["days_to_expiry"],
                r["daily_consumption"],
                r["estimated_unused"],
                f"{r['value_at_risk']:.2f}",
                "Yes" if r["transfer_eligible"] else "No",
                r["fefo_action"],
            ]
            for r in exp["records"]
        ]
        return f"mediguard_expiry_intelligence_{stamp}.csv", _to_csv(headers, rows)

    if report_type == "redistribution":
        proposals = TransferProposal.query.order_by(TransferProposal.created_at.desc()).all()
        headers = [
            "Proposal Code",
            "Source Facility",
            "Destination Facility",
            "Medicine Code",
            "Medicine Name",
            "Quantity",
            "Distance (km)",
            "Transit Days",
            "Urgency",
            "Status",
            "Reason",
            "Reviewed By",
            "Created At",
        ]
        rows = [
            [
                p.proposal_code,
                p.source_facility.code,
                p.destination_facility.code,
                p.medicine.code,
                p.medicine.name,
                p.quantity,
                p.distance_km,
                p.estimated_transit_days,
                p.urgency,
                p.status,
                p.reason,
                p.reviewed_by or "",
                p.created_at.strftime("%Y-%m-%d %H:%M"),
            ]
            for p in proposals
        ]
        return f"mediguard_redistribution_proposals_{stamp}.csv", _to_csv(headers, rows)

    if report_type == "procurement":
        recs = ProcurementRecommendation.query.order_by(
            ProcurementRecommendation.created_at.desc()
        ).all()
        headers = [
            "Recommendation Code",
            "Facility Code",
            "Medicine Code",
            "Medicine Name",
            "Recommended Qty",
            "Reorder Point",
            "Usable Stock",
            "Confirmed Incoming",
            "Lead Time Demand",
            "Safety Stock",
            "Urgency",
            "Expected Reorder Date",
            "Estimated Cost",
            "Status",
            "Reason",
        ]
        rows = [
            [
                r.recommendation_code,
                r.facility.code,
                r.medicine.code,
                r.medicine.name,
                r.recommended_quantity,
                r.reorder_point,
                r.current_usable_stock,
                r.confirmed_incoming_stock,
                r.lead_time_demand,
                r.safety_stock,
                r.urgency,
                r.expected_reorder_date.isoformat(),
                f"{r.estimated_cost:.2f}",
                r.status,
                r.reason,
            ]
            for r in recs
        ]
        return f"mediguard_procurement_plan_{stamp}.csv", _to_csv(headers, rows)

    # Default: audit
    logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(500).all()
    headers = ["Timestamp", "Entity Type", "Entity ID", "Action", "Actor", "Details"]
    rows = [
        [
            l.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            l.entity_type,
            l.entity_id or "",
            l.action,
            l.actor,
            l.details,
        ]
        for l in logs
    ]
    return f"mediguard_audit_log_{stamp}.csv", _to_csv(headers, rows)
