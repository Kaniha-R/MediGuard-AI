from datetime import date, datetime, timedelta, timezone
import json
import math

from app.extensions import db
from app.models import (
    AuditLog,
    FacilityMedicinePolicy,
    Medicine,
    ProcurementRecommendation,
    StockBatch,
    TransferProposal,
)
from app.services.prediction import predict_all_stockouts, predict_stockout


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _next_procurement_code() -> str:
    today_str = date.today().strftime("%Y%m%d")
    prefix = f"PRC-{today_str}-"
    existing = (
        ProcurementRecommendation.query.filter(
            ProcurementRecommendation.recommendation_code.like(f"{prefix}%")
        )
        .order_by(ProcurementRecommendation.id.desc())
        .first()
    )
    seq = 1
    if existing:
        try:
            seq = int(existing.recommendation_code.split("-")[-1]) + 1
        except (ValueError, IndexError):
            seq = ProcurementRecommendation.query.count() + 1
    return f"{prefix}{seq:03d}"


def calculate_procurement_need(
    facility_id: int,
    medicine_id: int,
    reference_date: date = None,
) -> dict:
    """
    Calculate reorder point and recommended purchase quantity:
      Reorder Point = Forecast Lead-Time Demand + Safety Stock
      Recommended Quantity = max(0, ceil(Reorder Point - (Usable Inventory + Confirmed Incoming Stock)))
    """
    ref = reference_date or date.today()
    pred = predict_stockout(facility_id, medicine_id, reference_date=ref)
    medicine = db.session.get(Medicine, medicine_id)

    lead_time_demand = pred["lead_time_demand"]
    safety_stock = pred["safety_stock"]
    usable_stock = pred["usable_stock"]
    incoming = pred["confirmed_incoming_stock"]
    effective_daily = pred["effective_daily_demand"]

    reorder_point = round(lead_time_demand + safety_stock, 2)
    raw_deficit = reorder_point - (usable_stock + incoming)
    recommended_qty = max(0, int(math.ceil(raw_deficit)))

    if usable_stock + incoming <= reorder_point:
        expected_reorder_date = ref
    elif effective_daily > 0:
        days_until_rop = int(math.floor((usable_stock + incoming - reorder_point) / effective_daily))
        expected_reorder_date = ref + timedelta(days=max(0, days_until_rop))
    else:
        expected_reorder_date = ref + timedelta(days=30)

    inbound_transfers = (
        db.session.query(db.func.coalesce(db.func.sum(TransferProposal.quantity), 0))
        .filter(
            TransferProposal.destination_facility_id == facility_id,
            TransferProposal.medicine_id == medicine_id,
            TransferProposal.status.in_(["pending", "approved"]),
        )
        .scalar()
        or 0
    )

    unit_cost = medicine.unit_cost if medicine else 0.0
    estimated_cost = round(recommended_qty * unit_cost, 2)

    return {
        "facility_id": facility_id,
        "facility_code": pred["facility_code"],
        "facility_name": pred["facility_name"],
        "medicine_id": medicine_id,
        "medicine_code": pred["medicine_code"],
        "medicine_name": pred["medicine_name"],
        "unit": pred["unit"],
        "recommended_quantity": recommended_qty,
        "reorder_point": reorder_point,
        "current_usable_stock": usable_stock,
        "confirmed_incoming_stock": incoming,
        "inbound_transfer_qty": int(inbound_transfers),
        "lead_time_demand": lead_time_demand,
        "safety_stock": safety_stock,
        "supplier_lead_time_days": pred["supplier_lead_time_days"],
        "effective_daily_demand": effective_daily,
        "urgency": pred["risk_level"],
        "expected_reorder_date": expected_reorder_date,
        "estimated_cost": estimated_cost,
        "formula_breakdown": {
            "reorder_point": f"{lead_time_demand:.2f} (lead-time demand) + {safety_stock} (safety stock) = {reorder_point:.2f}",
            "available_supply": f"{usable_stock} (usable) + {incoming} (confirmed incoming) = {usable_stock + incoming}",
            "recommended_qty": f"max(0, ceil({reorder_point:.2f} - {usable_stock + incoming})) = {recommended_qty}",
        },
    }


def generate_procurement_recommendations(
    reference_date: date = None,
    persist: bool = True,
    actor: str = "MediGuard Procurement Planner",
) -> list:
    """
    Generate procurement recommendations for all facility-medicine shortages.
    Strictly prevents duplicate recommendations for the same active shortage
    (existing status in ['recommended', 'ordered']).
    """
    ref = reference_date or date.today()
    all_preds = predict_all_stockouts(reference_date=ref)

    open_recs = ProcurementRecommendation.query.filter(
        ProcurementRecommendation.status.in_(["recommended", "ordered"])
    ).all()
    existing_keys = {(r.facility_id, r.medicine_id) for r in open_recs}

    created = []
    for p in all_preds:
        key = (p["facility_id"], p["medicine_id"])
        if key in existing_keys:
            continue

        need = calculate_procurement_need(
            p["facility_id"], p["medicine_id"], reference_date=ref
        )
        if need["recommended_quantity"] <= 0:
            continue

        reason = (
            f"{need['facility_code']} usable stock ({need['current_usable_stock']}) + "
            f"confirmed incoming ({need['confirmed_incoming_stock']}) is below reorder point "
            f"({need['reorder_point']:.1f} = {need['lead_time_demand']:.1f} lead-time demand + "
            f"{need['safety_stock']} safety stock)."
        )
        if need["inbound_transfer_qty"] > 0:
            reason += (
                f" Note: {need['inbound_transfer_qty']} units are in pending/approved redistribution proposals."
            )

        calc_json = json.dumps(
            {
                **need["formula_breakdown"],
                "inbound_transfer_qty": need["inbound_transfer_qty"],
                "supplier_lead_time_days": need["supplier_lead_time_days"],
                "effective_daily_demand": need["effective_daily_demand"],
            }
        )

        rec_data = {
            "facility_id": need["facility_id"],
            "medicine_id": need["medicine_id"],
            "recommended_quantity": need["recommended_quantity"],
            "reorder_point": need["reorder_point"],
            "current_usable_stock": need["current_usable_stock"],
            "confirmed_incoming_stock": need["confirmed_incoming_stock"],
            "lead_time_demand": need["lead_time_demand"],
            "safety_stock": need["safety_stock"],
            "urgency": need["urgency"],
            "expected_reorder_date": need["expected_reorder_date"],
            "estimated_cost": need["estimated_cost"],
            "reason": reason,
            "calculation_details_json": calc_json,
            "status": "recommended",
        }

        if persist:
            rec = ProcurementRecommendation(
                recommendation_code=_next_procurement_code(),
                **rec_data,
            )
            db.session.add(rec)
            db.session.flush()
            db.session.add(
                AuditLog(
                    entity_type="procurement",
                    entity_id=rec.id,
                    action="procurement_created",
                    actor=actor,
                    details=(
                        f"Generated {rec.recommendation_code}: order {rec.recommended_quantity} units of "
                        f"{need['medicine_code']} for {need['facility_code']}."
                    ),
                )
            )
            created.append(rec)
        else:
            created.append(rec_data)

        existing_keys.add(key)

    if persist and created:
        db.session.commit()

    return created


def update_procurement_status(
    rec_id: int,
    new_status: str,
    actor: str = "Demo Operator",
    reference_date: date = None,
) -> tuple[bool, str]:
    ref = reference_date or date.today()
    rec = db.session.get(ProcurementRecommendation, rec_id)
    if not rec:
        return False, "Procurement recommendation not found."

    allowed = {
        "recommended": {"ordered", "cancelled"},
        "ordered": {"received", "cancelled"},
        "received": set(),
        "cancelled": set(),
    }
    if new_status not in allowed.get(rec.status, set()):
        return False, f"Invalid transition from '{rec.status}' to '{new_status}'."

    policy = FacilityMedicinePolicy.query.filter_by(
        facility_id=rec.facility_id, medicine_id=rec.medicine_id
    ).first()
    if not policy:
        policy = FacilityMedicinePolicy(
            facility_id=rec.facility_id,
            medicine_id=rec.medicine_id,
            safety_stock=int(rec.safety_stock),
            supplier_lead_time_days=7,
            confirmed_incoming_stock=0,
        )
        db.session.add(policy)

    if new_status == "ordered":
        policy.confirmed_incoming_stock = int(policy.confirmed_incoming_stock or 0) + int(
            rec.recommended_quantity
        )
        policy.expected_incoming_date = ref + timedelta(days=int(policy.supplier_lead_time_days))
    elif new_status == "cancelled" and rec.status == "ordered":
        policy.confirmed_incoming_stock = max(
            0, int(policy.confirmed_incoming_stock or 0) - int(rec.recommended_quantity)
        )
    elif new_status == "received":
        policy.confirmed_incoming_stock = max(
            0, int(policy.confirmed_incoming_stock or 0) - int(rec.recommended_quantity)
        )
        new_batch = StockBatch(
            facility_id=rec.facility_id,
            medicine_id=rec.medicine_id,
            batch_number=f"PO-{rec.recommendation_code.split('-')[-1]}-{ref.strftime('%m%d')}",
            quantity=int(rec.recommended_quantity),
            initial_quantity=int(rec.recommended_quantity),
            manufacture_date=ref - timedelta(days=15),
            expiry_date=ref + timedelta(days=365),
            received_date=ref,
            unit_cost=rec.medicine.unit_cost if rec.medicine else None,
            supplier_name="Procurement Fulfilled (Simulated Supplier)",
            status="active",
            notes=f"Received from {rec.recommendation_code}.",
        )
        db.session.add(new_batch)

    rec.status = new_status
    rec.updated_at = _utc_now()
    db.session.add(
        AuditLog(
            entity_type="procurement",
            entity_id=rec.id,
            action=f"procurement_{new_status}",
            actor=actor,
            details=f"{rec.recommendation_code} updated to '{new_status}' by {actor}.",
        )
    )
    db.session.commit()
    return True, f"Procurement {rec.recommendation_code} updated to {new_status}."
