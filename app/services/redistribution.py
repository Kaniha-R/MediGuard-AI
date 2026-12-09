from datetime import date, datetime, timezone
import json
import math

from app.extensions import db
from app.models import (
    AuditLog,
    Facility,
    Medicine,
    StockBatch,
    TransferProposal,
)
from app.services.analytics import (
    get_facility_distance,
    get_policy,
    get_setting_int,
    get_usable_batches,
    get_usable_stock,
)
from app.services.prediction import predict_all_stockouts, predict_stockout


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def calculate_transferable_surplus(
    facility_id: int,
    medicine_id: int,
    reference_date: date = None,
) -> dict:
    """
    Compute transferable surplus while strictly preserving the source facility's safety stock,
    excluding expired batches, and subtracting units already reserved by pending/approved outgoing proposals.
    """
    ref = reference_date or date.today()
    policy = get_policy(facility_id, medicine_id)
    usable_batches = get_usable_batches(facility_id, medicine_id, reference_date=ref)
    usable_stock = sum(b.quantity for b in usable_batches)
    safety_stock = int(policy.safety_stock)

    active_outgoing = (
        db.session.query(db.func.coalesce(db.func.sum(TransferProposal.quantity), 0))
        .filter(
            TransferProposal.source_facility_id == facility_id,
            TransferProposal.medicine_id == medicine_id,
            TransferProposal.status.in_(["pending", "approved"]),
        )
        .scalar()
        or 0
    )

    raw_surplus = max(0, usable_stock - safety_stock - int(active_outgoing))

    return {
        "facility_id": facility_id,
        "medicine_id": medicine_id,
        "usable_stock": usable_stock,
        "safety_stock": safety_stock,
        "reserved_outgoing": int(active_outgoing),
        "transferable_surplus": raw_surplus,
        "batches_fefo": usable_batches,
    }


def _next_proposal_code() -> str:
    today_str = date.today().strftime("%Y%m%d")
    prefix = f"TRF-{today_str}-"
    existing = (
        TransferProposal.query.filter(TransferProposal.proposal_code.like(f"{prefix}%"))
        .order_by(TransferProposal.id.desc())
        .first()
    )
    seq = 1
    if existing:
        try:
            seq = int(existing.proposal_code.split("-")[-1]) + 1
        except (ValueError, IndexError):
            seq = TransferProposal.query.count() + 1
    return f"{prefix}{seq:03d}"


def generate_transfer_proposals(
    reference_date: date = None,
    persist: bool = True,
    actor: str = "MediGuard Redistribution Engine",
) -> list:
    """
    Dynamically match shortage facilities with surplus facilities.
    Enforces:
    - Non-expired batches only (FEFO priority).
    - Preserves source safety stock.
    - Transfer qty <= min(source transferable surplus, recipient calculated shortage).
    - Stock remains usable at destination (>= min_dest_shelf_life_days after transit, and
      for near-expiry batches, capped at units recipient can consume before expiry).
    - Transport distance & feasibility constraints satisfied.
    - Does NOT auto-execute transfers (creates 'pending' proposals).
    """
    ref = reference_date or date.today()
    min_dest_shelf = get_setting_int("min_destination_shelf_life_days", 3)

    all_preds = predict_all_stockouts(reference_date=ref)
    shortage_preds = [
        p
        for p in all_preds
        if p["shortage_qty"] > 0 and p["risk_level"] in ("Critical", "High", "Medium")
    ]

    # Map active incoming pending/approved transfers per (dest_facility_id, medicine_id)
    active_incoming_map = {}
    open_proposals = TransferProposal.query.filter(
        TransferProposal.status.in_(["pending", "approved"])
    ).all()
    existing_pairs = set()
    for pr in open_proposals:
        key = (pr.destination_facility_id, pr.medicine_id)
        active_incoming_map[key] = active_incoming_map.get(key, 0) + pr.quantity
        existing_pairs.add((pr.source_facility_id, pr.destination_facility_id, pr.medicine_id))

    # Track remaining surplus per (source_id, medicine_id) during this generation pass
    surplus_cache = {}
    batch_remaining_cache = {}

    def _get_surplus_state(fac_id, med_id):
        key = (fac_id, med_id)
        if key not in surplus_cache:
            state = calculate_transferable_surplus(fac_id, med_id, reference_date=ref)
            surplus_cache[key] = state
            for b in state["batches_fefo"]:
                batch_remaining_cache[b.id] = b.quantity
        return surplus_cache[key]

    facilities = Facility.query.filter_by(is_active=True).all()
    created_or_simulated = []

    for rec in shortage_preds:
        dest_id = rec["facility_id"]
        med_id = rec["medicine_id"]
        already_inbound = active_incoming_map.get((dest_id, med_id), 0)
        remaining_shortage = max(0, rec["shortage_qty"] - already_inbound)
        if remaining_shortage <= 0:
            continue

        dest_daily_rate = rec["effective_daily_demand"]

        # Evaluate all other active facilities as candidate sources
        candidates = []
        for src in facilities:
            if src.id == dest_id:
                continue
            if (src.id, dest_id, med_id) in existing_pairs:
                continue

            dist_info = get_facility_distance(src.id, dest_id)
            if not dist_info["transport_feasible"]:
                continue

            surplus_state = _get_surplus_state(src.id, med_id)
            avail_surplus = surplus_state["transferable_surplus"]
            if avail_surplus <= 0:
                continue

            transit_days = dist_info["estimated_transit_days"]
            # Check feasible FEFO batch allocation at this source
            allocations = []
            max_from_source = min(avail_surplus, remaining_shortage)
            qty_still_to_fill = max_from_source
            saves_near_expiry = False

            for batch in surplus_state["batches_fefo"]:
                if qty_still_to_fill <= 0:
                    break
                b_avail = batch_remaining_cache.get(batch.id, 0)
                if b_avail <= 0:
                    continue

                days_to_expiry = (batch.expiry_date - ref).days
                # Never transfer expired stock or stock that expires in transit / below min shelf life
                remaining_after_transit = days_to_expiry - transit_days
                if remaining_after_transit < min_dest_shelf:
                    continue

                # Ensure batch units transferred can actually be consumed before expiry at destination
                if dest_daily_rate > 0:
                    usable_window_cap = int(math.floor(remaining_after_transit * dest_daily_rate))
                else:
                    # Without active demand, only transfer longer-dated stock (>30d)
                    usable_window_cap = b_avail if remaining_after_transit > 30 else 0

                take_qty = min(qty_still_to_fill, b_avail, usable_window_cap)
                if take_qty <= 0:
                    continue

                if days_to_expiry <= 30:
                    saves_near_expiry = True

                allocations.append(
                    {
                        "batch_id": batch.id,
                        "batch_number": batch.batch_number,
                        "qty": int(take_qty),
                        "expiry_date": batch.expiry_date.isoformat(),
                        "days_to_expiry": days_to_expiry,
                    }
                )
                qty_still_to_fill -= take_qty

            total_feasible_qty = sum(a["qty"] for a in allocations)
            if total_feasible_qty <= 0:
                continue

            candidates.append(
                {
                    "source": src,
                    "dist_info": dist_info,
                    "surplus_state": surplus_state,
                    "allocations": allocations,
                    "feasible_qty": total_feasible_qty,
                    "saves_near_expiry": saves_near_expiry,
                }
            )

        # Prioritize saving near-expiry stock, then shortest distance, then largest feasible quantity
        candidates.sort(
            key=lambda c: (
                0 if c["saves_near_expiry"] else 1,
                c["dist_info"]["distance_km"],
                -c["feasible_qty"],
            )
        )

        for cand in candidates:
            if remaining_shortage <= 0:
                break
            src = cand["source"]
            qty = min(cand["feasible_qty"], remaining_shortage)
            if qty <= 0:
                continue

            # Re-trim allocations to exact qty
            final_allocations = []
            rem = qty
            for al in cand["allocations"]:
                if rem <= 0:
                    break
                use_q = min(rem, al["qty"])
                final_allocations.append({**al, "qty": int(use_q)})
                batch_remaining_cache[al["batch_id"]] -= use_q
                rem -= use_q

            surplus_cache[(src.id, med_id)]["transferable_surplus"] -= qty
            remaining_shortage -= qty
            active_incoming_map[(dest_id, med_id)] = active_incoming_map.get((dest_id, med_id), 0) + qty
            existing_pairs.add((src.id, dest_id, med_id))

            near_exp_notes = [
                f"{a['batch_number']} (exp {a['expiry_date']}, {a['days_to_expiry']}d left)"
                for a in final_allocations
                if a["days_to_expiry"] <= 30
            ]
            reason_parts = [
                f"{rec['facility_code']} has {rec['risk_level']} stockout risk "
                f"({rec['usable_stock']} usable units, "
                f"{rec['days_remaining'] if rec['days_remaining'] is not None else 'N/A'}d remaining).",
                f"{src.code} holds {cand['surplus_state']['usable_stock']} usable units "
                f"with {cand['surplus_state']['safety_stock']} safety stock reserved.",
            ]
            if near_exp_notes:
                reason_parts.append(
                    f"FEFO prioritization utilizes near-expiry batch(es): {', '.join(near_exp_notes)}."
                )

            calc_details = {
                "source_usable_stock": cand["surplus_state"]["usable_stock"],
                "source_safety_stock": cand["surplus_state"]["safety_stock"],
                "source_transferable_surplus_before": cand["surplus_state"]["transferable_surplus"] + qty,
                "destination_usable_stock": rec["usable_stock"],
                "destination_reorder_point": rec["reorder_point"],
                "destination_daily_demand": dest_daily_rate,
                "destination_days_remaining": rec["days_remaining"],
                "destination_shortage_before": rec["shortage_qty"],
                "recommended_transfer_qty": qty,
                "distance_km": cand["dist_info"]["distance_km"],
                "estimated_transit_days": cand["dist_info"]["estimated_transit_days"],
                "fefo_batches": final_allocations,
            }

            proposal_data = {
                "source_facility_id": src.id,
                "destination_facility_id": dest_id,
                "medicine_id": med_id,
                "batch_id": final_allocations[0]["batch_id"],
                "batch_allocation_json": json.dumps(final_allocations),
                "quantity": int(qty),
                "distance_km": cand["dist_info"]["distance_km"],
                "estimated_transit_days": cand["dist_info"]["estimated_transit_days"],
                "urgency": rec["risk_level"],
                "reason": " ".join(reason_parts),
                "calculation_details_json": json.dumps(calc_details),
                "status": "pending",
                "created_by": actor,
            }

            if persist:
                proposal = TransferProposal(
                    proposal_code=_next_proposal_code(),
                    **proposal_data,
                )
                db.session.add(proposal)
                db.session.flush()
                db.session.add(
                    AuditLog(
                        entity_type="transfer_proposal",
                        entity_id=proposal.id,
                        action="proposal_created",
                        actor=actor,
                        details=(
                            f"Generated {proposal.proposal_code}: {qty} units of "
                            f"{rec['medicine_code']} from {src.code} to {rec['facility_code']}."
                        ),
                    )
                )
                created_or_simulated.append(proposal)
            else:
                created_or_simulated.append(proposal_data)

    if persist and created_or_simulated:
        db.session.commit()

    return created_or_simulated


def update_proposal_status(
    proposal_id: int,
    new_status: str,
    actor: str = "Demo Operator",
    note: str = "",
    reference_date: date = None,
) -> tuple[bool, str]:
    """
    Manage transfer lifecycle: pending -> approved/rejected, approved -> completed/rejected.
    Executing ('completed') transfers stock out of source FEFO batches and creates a destination batch
    with original expiry date, strictly blocking expired batches.
    """
    ref = reference_date or date.today()
    proposal = db.session.get(TransferProposal, proposal_id)
    if not proposal:
        return False, "Transfer proposal not found."

    allowed = {
        "pending": {"approved", "rejected"},
        "approved": {"completed", "rejected"},
        "rejected": set(),
        "completed": set(),
    }
    if new_status not in allowed.get(proposal.status, set()):
        return False, f"Invalid transition from '{proposal.status}' to '{new_status}'."

    if new_status == "completed":
        allocations = proposal.batch_allocations
        if not allocations and proposal.batch_id:
            allocations = [{"batch_id": proposal.batch_id, "qty": proposal.quantity}]

        # Validate all source batches are non-expired and have enough stock + preserve safety stock
        surplus_check = calculate_transferable_surplus(
            proposal.source_facility_id, proposal.medicine_id, reference_date=ref
        )
        # Note: proposal itself is included in active_outgoing, so add its qty back to check
        effective_surplus = surplus_check["transferable_surplus"] + proposal.quantity
        if proposal.quantity > effective_surplus:
            return False, (
                f"Cannot complete: source facility would breach safety stock "
                f"(available surplus {effective_surplus}, requested {proposal.quantity})."
            )

        batch_objs = []
        for al in allocations:
            b = db.session.get(StockBatch, al["batch_id"])
            if not b or b.facility_id != proposal.source_facility_id:
                return False, f"Source batch ID {al.get('batch_id')} not found."
            if b.expiry_date <= ref or b.status != "active":
                return False, f"Blocked: batch {b.batch_number} is expired or inactive."
            if b.quantity < al["qty"]:
                return False, f"Insufficient quantity in batch {b.batch_number}."
            batch_objs.append((b, int(al["qty"])))

        # Execute transfer atomically
        for b, move_qty in batch_objs:
            b.quantity -= move_qty
            if b.quantity == 0:
                b.status = "depleted"

            dest_batch = StockBatch(
                facility_id=proposal.destination_facility_id,
                medicine_id=proposal.medicine_id,
                batch_number=f"{b.batch_number}-TRF",
                quantity=move_qty,
                initial_quantity=move_qty,
                manufacture_date=b.manufacture_date,
                expiry_date=b.expiry_date,
                received_date=ref,
                unit_cost=b.unit_cost,
                supplier_name=f"Transfer from {proposal.source_facility.code}",
                status="active",
                notes=f"Transferred via {proposal.proposal_code} (original batch {b.batch_number}).",
            )
            db.session.add(dest_batch)

        proposal.completed_at = _utc_now()

    proposal.status = new_status
    proposal.reviewed_by = actor
    proposal.updated_at = _utc_now()

    detail_msg = f"{proposal.proposal_code} marked '{new_status}' by {actor}."
    if note:
        detail_msg += f" Note: {note}"

    db.session.add(
        AuditLog(
            entity_type="transfer_proposal",
            entity_id=proposal.id,
            action=f"proposal_{new_status}",
            actor=actor,
            details=detail_msg,
        )
    )
    db.session.commit()
    return True, f"Proposal {proposal.proposal_code} updated to {new_status}."
