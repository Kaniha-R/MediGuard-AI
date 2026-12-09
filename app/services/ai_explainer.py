import json
import os
from datetime import date

from flask import current_app

from app.models import TransferProposal
from app.services.expiry import analyze_expiry
from app.services.prediction import predict_stockout
from app.services.procurement import calculate_procurement_need


def _try_gemini_narrative(prompt_text: str) -> tuple[bool, str]:
    """
    Optional Gemini enhancement via GEMINI_API_KEY env var.
    Never required; safely returns (False, '') when unconfigured or offline.
    """
    api_key = (
        current_app.config.get("GEMINI_API_KEY")
        or os.environ.get("GEMINI_API_KEY", "").strip()
    )
    if not api_key:
        return False, ""

    try:
        import google.generativeai as genai

        genai.configure(api_key=api_key)
        model_name = current_app.config.get("GEMINI_MODEL", "gemini-2.0-flash")
        model = genai.GenerativeModel(model_name)
        resp = model.generate_content(prompt_text)
        text = getattr(resp, "text", "") or ""
        if text.strip():
            return True, text.strip()
    except Exception:
        return False, ""
    return False, ""


def explain_facility_medicine_decision(
    facility_id: int,
    medicine_id: int,
    use_gemini: bool = False,
    reference_date: date = None,
) -> dict:
    """
    Produce a structured decision brief clearly separating:
      1) computed_facts: exact deterministic figures & formulas
      2) ai_explanation: narrative interpretation & recommended action steps
    """
    ref = reference_date or date.today()
    pred = predict_stockout(facility_id, medicine_id, reference_date=ref)
    exp = analyze_expiry(facility_id=facility_id, medicine_id=medicine_id, reference_date=ref)
    proc = calculate_procurement_need(facility_id, medicine_id, reference_date=ref)

    related_proposals = TransferProposal.query.filter(
        TransferProposal.medicine_id == medicine_id,
        TransferProposal.status.in_(["pending", "approved"]),
        (TransferProposal.source_facility_id == facility_id)
        | (TransferProposal.destination_facility_id == facility_id),
    ).all()

    computed_facts = {
        "facility": f"{pred['facility_code']} — {pred['facility_name']}",
        "medicine": f"{pred['medicine_code']} — {pred['medicine_name']}",
        "usable_stock": f"{pred['usable_stock']} {pred['unit']}",
        "expired_stock_excluded": f"{pred['expired_stock']} {pred['unit']}",
        "safety_stock": f"{pred['safety_stock']} {pred['unit']}",
        "avg_daily_consumption": f"{pred['avg_daily_consumption']:.2f} {pred['unit']}/day",
        "forecast_daily_demand": f"{pred['forecast_daily_demand']:.2f} {pred['unit']}/day ({pred['model_method']})",
        "days_remaining": (
            f"{pred['days_remaining']} days (est. stockout: {pred['predicted_stockout_date']})"
            if pred["days_remaining"] is not None
            else "N/A (0 recent consumption)"
        ),
        "risk_level": pred["risk_level"],
        "reorder_point": f"{pred['reorder_point']:.1f} {pred['unit']}",
        "recommended_procurement_qty": f"{proc['recommended_quantity']} {pred['unit']}",
        "near_expiry_batches_count": exp["counts"]["total_near_expiry"],
        "expired_batches_count": exp["counts"]["expired"],
        "estimated_unused_before_expiry": f"{exp['total_estimated_unused_units']} {pred['unit']}",
        "active_transfer_proposals": [
            {
                "code": p.proposal_code,
                "direction": "Inbound" if p.destination_facility_id == facility_id else "Outbound",
                "route": f"{p.source_facility.code} -> {p.destination_facility.code}",
                "qty": p.quantity,
                "status": p.status,
            }
            for p in related_proposals
        ],
    }

    # Deterministic local narrative synthesis
    headline = (
        f"{pred['risk_level']} Stockout Posture for {pred['medicine_code']} at {pred['facility_code']}"
    )
    drivers = [pred["risk_reason"]]
    actions = []

    if pred["expired_stock"] > 0:
        drivers.append(
            f"{pred['expired_stock']} {pred['unit']} are expired/quarantined and strictly excluded from usable stock."
        )
        actions.append("Quarantine and remove expired batches from dispensing shelves immediately.")

    if exp["counts"]["within_7"] + exp["counts"]["within_15"] + exp["counts"]["within_30"] > 0:
        drivers.append(
            f"{exp['counts']['within_30'] + exp['counts']['within_15'] + exp['counts']['within_7']} batch(es) "
            f"expire within 30 days, with ~{exp['total_estimated_unused_units']} {pred['unit']} projected unused without action."
        )
        actions.append("Enforce strict FEFO dispensing and prioritize near-expiry stock for outbound transfers if surplus exists.")

    inbound = [p for p in related_proposals if p.destination_facility_id == facility_id]
    outbound = [p for p in related_proposals if p.source_facility_id == facility_id]

    if inbound:
        total_in = sum(p.quantity for p in inbound)
        actions.append(
            f"Review and approve {len(inbound)} inbound transfer proposal(s) totaling {total_in} {pred['unit']} "
            f"to bridge immediate shortage faster than external supplier lead time ({pred['supplier_lead_time_days']}d)."
        )
    if outbound:
        total_out = sum(p.quantity for p in outbound)
        actions.append(
            f"Prepare {total_out} {pred['unit']} from surplus FEFO batches for outbound transfer while keeping {pred['safety_stock']} safety stock."
        )

    if proc["recommended_quantity"] > 0:
        actions.append(
            f"Place procurement order for {proc['recommended_quantity']} {pred['unit']} "
            f"(estimated cost ${proc['estimated_cost']:,.2f}) by {proc['expected_reorder_date']}."
        )
    elif not actions:
        actions.append("Maintain routine weekly consumption monitoring and FEFO shelf rotation.")

    summary = (
        f"Based on {pred['days_observed']} days of simulated demand ({pred['effective_daily_demand']:.2f} {pred['unit']}/day), "
        f"{pred['facility_code']} holds {pred['usable_stock']} usable {pred['unit']} of {pred['medicine_code']}. "
        f"Risk is classified as {pred['risk_level']}."
    )

    engine_source = "Deterministic Local Rule-Based Engine (Offline-Ready)"
    gemini_note = None

    if use_gemini:
        prompt = (
            "You are a healthcare supply chain decision-support assistant. "
            "Based ONLY on the verified computed facts below, write a concise 3-4 sentence executive briefing "
            "explaining the situation, risks, and prioritized next action. Do not invent any numbers.\n\n"
            f"Computed Facts:\n{json.dumps(computed_facts, indent=2)}"
        )
        ok, text = _try_gemini_narrative(prompt)
        if ok:
            summary = text
            engine_source = "Google Gemini API (Grounded on Verified Computed Facts)"
        else:
            gemini_note = "Gemini API unavailable or GEMINI_API_KEY not set; used deterministic local engine."

    return {
        "headline": headline,
        "summary": summary,
        "drivers": drivers,
        "recommended_actions": actions,
        "computed_facts": computed_facts,
        "formula_breakdown": pred["formula_breakdown"],
        "procurement_breakdown": proc["formula_breakdown"],
        "engine_source": engine_source,
        "gemini_note": gemini_note,
        "is_simulated_notice": "All metrics are computed from simulated prototype data for decision support only.",
    }
