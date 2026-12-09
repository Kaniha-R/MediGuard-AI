from datetime import date, timedelta
import math

from app.extensions import db
from app.models import Facility, Medicine, StockBatch
from app.services.analytics import (
    get_consumption_stats,
    get_expired_stock,
    get_inventory_value,
    get_policy,
    get_usable_batches,
    get_usable_stock,
)


RISK_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}


def predict_stockout(
    facility_id: int,
    medicine_id: int,
    reference_date: date = None,
    lookback_days: int = None,
) -> dict:
    """
    Compute transparent, explainable stockout prediction for a facility-medicine pair.
    - Usable stock strictly excludes expired batches.
    - Handles zero daily consumption safely without division by zero.
    """
    ref = reference_date or date.today()
    facility = db.session.get(Facility, facility_id)
    medicine = db.session.get(Medicine, medicine_id)
    policy = get_policy(facility_id, medicine_id)

    usable_stock = get_usable_stock(facility_id, medicine_id, reference_date=ref)
    expired_stock = get_expired_stock(facility_id, medicine_id, reference_date=ref)
    inventory_value = get_inventory_value(facility_id, medicine_id, reference_date=ref)
    usable_batches = get_usable_batches(facility_id, medicine_id, reference_date=ref)

    stats = get_consumption_stats(
        facility_id, medicine_id, lookback_days=lookback_days, reference_date=ref
    )
    avg_daily = stats["avg_daily_consumption"]
    forecast_daily = stats["forecast_daily_demand"]
    effective_daily = forecast_daily if forecast_daily > 0 else avg_daily

    lead_time = int(policy.supplier_lead_time_days)
    safety_stock = int(policy.safety_stock)
    incoming = int(policy.confirmed_incoming_stock or 0)

    if effective_daily <= 0:
        days_remaining = None
        stockout_date = None
        lead_time_demand = 0.0
    else:
        days_remaining = round(usable_stock / effective_daily, 1)
        stockout_date = ref + timedelta(days=max(0, int(math.floor(days_remaining))))
        lead_time_demand = round(effective_daily * lead_time, 2)

    reorder_point = round(lead_time_demand + safety_stock, 2)
    shortage_qty = max(0, int(math.ceil(reorder_point - (usable_stock + incoming))))

    # Transparent risk classification
    if effective_daily <= 0:
        if usable_stock == 0 and safety_stock > 0:
            risk_level = "High"
            risk_reason = "Zero usable stock with active safety stock requirement, though recent consumption is 0."
        elif usable_stock < safety_stock:
            risk_level = "Medium"
            risk_reason = "Usable stock is below safety stock, with zero recent consumption."
        else:
            risk_level = "Low"
            risk_reason = "No recent consumption recorded; usable stock meets safety threshold."
    else:
        if usable_stock <= 0 or days_remaining <= 5.0 or (usable_stock < safety_stock * 0.5 and days_remaining <= lead_time):
            risk_level = "Critical"
            risk_reason = (
                f"Projected depletion in {days_remaining} days "
                f"({usable_stock} usable units at {effective_daily:.2f}/day), below 5-day critical threshold."
            )
        elif days_remaining <= lead_time or usable_stock <= safety_stock:
            risk_level = "High"
            risk_reason = (
                f"Days remaining ({days_remaining}d) is within supplier lead time ({lead_time}d) "
                f"or stock ({usable_stock}) is at/below safety stock ({safety_stock})."
            )
        elif days_remaining <= lead_time + 7 or usable_stock <= reorder_point:
            risk_level = "Medium"
            risk_reason = (
                f"Stock ({usable_stock}) is below reorder point ({reorder_point:.1f}) "
                f"or within lead-time + 7 day buffer."
            )
        else:
            risk_level = "Low"
            risk_reason = (
                f"Healthy coverage of {days_remaining} days above reorder point ({reorder_point:.1f})."
            )

    nearest_expiry = usable_batches[0].expiry_date if usable_batches else None
    days_to_nearest_expiry = (nearest_expiry - ref).days if nearest_expiry else None

    return {
        "facility_id": facility_id,
        "facility_code": facility.code if facility else "",
        "facility_name": facility.name if facility else "",
        "medicine_id": medicine_id,
        "medicine_code": medicine.code if medicine else "",
        "medicine_name": medicine.name if medicine else "",
        "unit": medicine.unit if medicine else "units",
        "category": medicine.category if medicine else "",
        "usable_stock": usable_stock,
        "expired_stock": expired_stock,
        "confirmed_incoming_stock": incoming,
        "safety_stock": safety_stock,
        "supplier_lead_time_days": lead_time,
        "avg_daily_consumption": avg_daily,
        "forecast_daily_demand": forecast_daily,
        "effective_daily_demand": round(effective_daily, 3),
        "days_remaining": days_remaining,
        "predicted_stockout_date": stockout_date,
        "lead_time_demand": lead_time_demand,
        "reorder_point": reorder_point,
        "shortage_qty": shortage_qty,
        "risk_level": risk_level,
        "risk_reason": risk_reason,
        "inventory_value": inventory_value,
        "nearest_expiry": nearest_expiry,
        "days_to_nearest_expiry": days_to_nearest_expiry,
        "batch_count": len(usable_batches),
        "model_method": stats["model_method"],
        "model_mae": stats["model_mae"],
        "days_observed": stats["days_observed"],
        "trend_slope": stats["trend_slope"],
        "formula_breakdown": {
            "usable_stock_formula": f"Sum of active non-expired batches = {usable_stock}",
            "days_remaining_formula": (
                f"{usable_stock} / {effective_daily:.3f} = {days_remaining} days"
                if effective_daily > 0
                else "Consumption is 0 -> N/A (safe zero handling)"
            ),
            "lead_time_demand_formula": f"{effective_daily:.3f} * {lead_time} days = {lead_time_demand:.2f}",
            "reorder_point_formula": f"{lead_time_demand:.2f} + {safety_stock} = {reorder_point:.2f}",
        },
    }


def predict_all_stockouts(
    facility_id: int = None,
    medicine_id: int = None,
    risk_filter: str = None,
    reference_date: date = None,
) -> list:
    """Run stockout predictions across all active facility-medicine pairs that have stock, policies, or consumption."""
    facilities = (
        [db.session.get(Facility, facility_id)]
        if facility_id
        else Facility.query.filter_by(is_active=True).order_by(Facility.code.asc()).all()
    )
    medicines = (
        [db.session.get(Medicine, medicine_id)]
        if medicine_id
        else Medicine.query.order_by(Medicine.code.asc()).all()
    )

    results = []
    for fac in facilities:
        if not fac:
            continue
        for med in medicines:
            if not med:
                continue
            has_batch = (
                StockBatch.query.filter_by(facility_id=fac.id, medicine_id=med.id)
                .filter(StockBatch.quantity > 0)
                .first()
                is not None
            )
            has_policy = any(p.medicine_id == med.id for p in fac.policies)
            if not (has_batch or has_policy):
                continue

            pred = predict_stockout(fac.id, med.id, reference_date=reference_date)
            if risk_filter and pred["risk_level"].lower() != risk_filter.lower():
                continue
            results.append(pred)

    results.sort(
        key=lambda x: (
            RISK_ORDER.get(x["risk_level"], 9),
            x["days_remaining"] if x["days_remaining"] is not None else 999999,
            x["facility_code"],
            x["medicine_code"],
        )
    )
    return results
