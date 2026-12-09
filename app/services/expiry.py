from collections import defaultdict
from datetime import date
import math

from app.models import StockBatch
from app.services.analytics import get_consumption_stats


def analyze_expiry(
    facility_id: int = None,
    medicine_id: int = None,
    reference_date: date = None,
) -> dict:
    """
    Analyze all non-empty batches for expiry buckets (Expired, <=7d, <=15d, <=30d, <=60d),
    estimate likely unused quantity via FEFO consumption simulation, and generate FEFO actions.
    Never recommends transferring expired batches.
    """
    ref = reference_date or date.today()
    query = StockBatch.query.filter(StockBatch.quantity > 0)
    if facility_id is not None:
        query = query.filter(StockBatch.facility_id == facility_id)
    if medicine_id is not None:
        query = query.filter(StockBatch.medicine_id == medicine_id)

    batches = query.order_by(StockBatch.expiry_date.asc(), StockBatch.id.asc()).all()

    grouped = defaultdict(list)
    for b in batches:
        grouped[(b.facility_id, b.medicine_id)].append(b)

    records = []
    buckets = {
        "expired": [],
        "within_7": [],
        "within_15": [],
        "within_30": [],
        "within_60": [],
    }
    total_at_risk_value = 0.0
    total_expired_value = 0.0
    total_estimated_unused_units = 0

    for (fac_id, med_id), grp_batches in grouped.items():
        stats = get_consumption_stats(fac_id, med_id, reference_date=ref)
        daily_rate = stats["forecast_daily_demand"] or stats["avg_daily_consumption"]
        cumulative_days_consumed = 0.0

        # Expired batches first (not part of FEFO dispensing)
        for b in grp_batches:
            days_left = (b.expiry_date - ref).days
            value = round(b.quantity * b.effective_unit_cost(), 2)

            if days_left <= 0 or b.status == "quarantined":
                item = {
                    "batch_id": b.id,
                    "batch_number": b.batch_number,
                    "facility_id": fac_id,
                    "facility_code": b.facility.code,
                    "facility_name": b.facility.name,
                    "medicine_id": med_id,
                    "medicine_code": b.medicine.code,
                    "medicine_name": b.medicine.name,
                    "unit": b.medicine.unit,
                    "quantity": b.quantity,
                    "expiry_date": b.expiry_date,
                    "days_to_expiry": days_left,
                    "bucket": "Expired",
                    "daily_consumption": round(daily_rate, 2),
                    "estimated_unused": b.quantity,
                    "value_at_risk": value,
                    "transfer_eligible": False,
                    "fefo_action": "Quarantine & dispose immediately. Excluded from usable stock and blocked from transfers.",
                }
                records.append(item)
                buckets["expired"].append(item)
                total_expired_value += value
                continue

            # FEFO consumption simulation across non-expired batches
            if daily_rate <= 0:
                est_consumable = 0
            else:
                effective_window = max(0.0, float(days_left) - cumulative_days_consumed)
                est_consumable = min(b.quantity, int(math.floor(effective_window * daily_rate)))
                cumulative_days_consumed += est_consumable / daily_rate

            est_unused = max(0, b.quantity - est_consumable)

            if days_left <= 7:
                bucket_label = "1-7 Days"
                bucket_key = "within_7"
            elif days_left <= 15:
                bucket_label = "8-15 Days"
                bucket_key = "within_15"
            elif days_left <= 30:
                bucket_label = "16-30 Days"
                bucket_key = "within_30"
            elif days_left <= 60:
                bucket_label = "31-60 Days"
                bucket_key = "within_60"
            else:
                bucket_label = ">60 Days"
                bucket_key = None

            if days_left <= 30:
                if est_unused > 0:
                    action = (
                        f"FEFO Priority #1: Dispense immediately and consider redistributing up to "
                        f"{est_unused} projected unused {b.medicine.unit} to a high-demand facility."
                    )
                else:
                    action = (
                        f"FEFO Priority: Dispense first; all {b.quantity} {b.medicine.unit} expected to be "
                        f"consumed before expiry at {daily_rate:.2f}/day."
                    )
            elif days_left <= 60:
                if est_unused > 0:
                    action = (
                        f"Watchlist (31-60d): Rotate to front of shelf (FEFO). "
                        f"~{est_unused} {b.medicine.unit} may remain unused if demand stays flat."
                    )
                else:
                    action = "Normal FEFO rotation; projected to clear before expiry."
            else:
                action = "Healthy shelf life (>60 days)."

            item = {
                "batch_id": b.id,
                "batch_number": b.batch_number,
                "facility_id": fac_id,
                "facility_code": b.facility.code,
                "facility_name": b.facility.name,
                "medicine_id": med_id,
                "medicine_code": b.medicine.code,
                "medicine_name": b.medicine.name,
                "unit": b.medicine.unit,
                "quantity": b.quantity,
                "expiry_date": b.expiry_date,
                "days_to_expiry": days_left,
                "bucket": bucket_label,
                "daily_consumption": round(daily_rate, 2),
                "estimated_unused": est_unused,
                "value_at_risk": round(est_unused * b.effective_unit_cost(), 2),
                "transfer_eligible": days_left > 3,
                "fefo_action": action,
            }

            if bucket_key is not None:
                buckets[bucket_key].append(item)
                total_at_risk_value += item["value_at_risk"]
                total_estimated_unused_units += est_unused
                records.append(item)

    records.sort(key=lambda r: (r["days_to_expiry"], -r["estimated_unused"]))

    return {
        "records": records,
        "buckets": buckets,
        "counts": {
            "expired": len(buckets["expired"]),
            "within_7": len(buckets["within_7"]),
            "within_15": len(buckets["within_15"]),
            "within_30": len(buckets["within_30"]),
            "within_60": len(buckets["within_60"]),
            "total_near_expiry": (
                len(buckets["within_7"])
                + len(buckets["within_15"])
                + len(buckets["within_30"])
                + len(buckets["within_60"])
            ),
        },
        "total_expired_value": round(total_expired_value, 2),
        "total_at_risk_value": round(total_at_risk_value, 2),
        "total_estimated_unused_units": int(total_estimated_unused_units),
    }
