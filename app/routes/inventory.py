from datetime import date, timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for

from app.extensions import db
from app.models import (
    AuditLog,
    ConsumptionRecord,
    Facility,
    FacilityDistance,
    FacilityMedicinePolicy,
    Medicine,
    StockBatch,
)
from app.security import (
    current_demo_user,
    login_required,
    parse_date,
    parse_non_negative_float,
    parse_non_negative_int,
    parse_positive_int,
    write_access_required,
)
from app.services.analytics import get_usable_batches
from app.services.expiry import analyze_expiry
from app.services.prediction import predict_all_stockouts, predict_stockout

inventory_bp = Blueprint("inventory", __name__)


@inventory_bp.route("/facilities", methods=["GET", "POST"])
@login_required
def facilities():
    if request.method == "POST":
        user = current_demo_user()
        if not user.get("can_write"):
            flash("Read-Only Auditor cannot add facilities.", "warning")
            return redirect(url_for("inventory.facilities"))

        code = request.form.get("code", "").strip().upper()
        name = request.form.get("name", "").strip()
        facility_type = request.form.get("facility_type", "Clinic").strip()
        city = request.form.get("city", "").strip()
        region = request.form.get("region", "Metro District").strip()
        contact_person = request.form.get("contact_person", "").strip()
        contact_phone = request.form.get("contact_phone", "").strip()

        if not code or not name or not city:
            flash("Facility code, name, and city are required.", "danger")
            return redirect(url_for("inventory.facilities"))

        if Facility.query.filter_by(code=code).first():
            flash(f"Facility code '{code}' already exists.", "danger")
            return redirect(url_for("inventory.facilities"))

        try:
            capacity = parse_positive_int(
                request.form.get("storage_capacity_units", 3000), "Storage Capacity", 1000000
            )
        except ValueError as err:
            flash(str(err), "danger")
            return redirect(url_for("inventory.facilities"))

        fac = Facility(
            code=code,
            name=name,
            facility_type=facility_type,
            city=city,
            region=region,
            storage_capacity_units=capacity,
            contact_person=contact_person or "Simulated Coordinator",
            contact_phone=contact_phone or "+1-555-0199",
        )
        db.session.add(fac)
        db.session.flush()

        # Optional initial distance to an existing facility
        link_fac_id = request.form.get("link_facility_id")
        link_dist = request.form.get("link_distance_km")
        if link_fac_id and link_dist:
            try:
                other_id = int(link_fac_id)
                km = parse_non_negative_float(link_dist, "Distance (km)", 5000.0)
                if other_id != fac.id:
                    db.session.add(
                        FacilityDistance(
                            from_facility_id=fac.id,
                            to_facility_id=other_id,
                            distance_km=km,
                            estimated_transit_days=max(1, int((km // 200) + 1)),
                            transport_feasible=km <= 350.0,
                            notes="Added with new facility",
                        )
                    )
            except ValueError:
                pass

        db.session.add(
            AuditLog(
                entity_type="facility",
                entity_id=fac.id,
                action="facility_created",
                actor=user["display_name"],
                details=f"Created facility {fac.code}: {fac.name} ({fac.city}).",
            )
        )
        db.session.commit()
        flash(f"Facility {fac.code} created.", "success")
        return redirect(url_for("inventory.facilities"))

    all_facilities = Facility.query.order_by(Facility.code.asc()).all()
    all_preds = predict_all_stockouts()
    fac_stats = {}
    for f in all_facilities:
        f_preds = [p for p in all_preds if p["facility_id"] == f.id]
        fac_stats[f.id] = {
            "medicines_count": len(f_preds),
            "usable_units": sum(p["usable_stock"] for p in f_preds),
            "inventory_value": round(sum(p["inventory_value"] for p in f_preds), 2),
            "critical_count": sum(1 for p in f_preds if p["risk_level"] == "Critical"),
            "high_count": sum(1 for p in f_preds if p["risk_level"] == "High"),
        }

    return render_template("facilities.html", facilities=all_facilities, fac_stats=fac_stats)


@inventory_bp.route("/facilities/<int:facility_id>", methods=["GET", "POST"])
@login_required
def facility_detail(facility_id):
    fac = db.get_or_404(Facility, facility_id)

    if request.method == "POST":
        user = current_demo_user()
        if not user.get("can_write"):
            flash("Read-Only Auditor cannot update facility policies or distances.", "warning")
            return redirect(url_for("inventory.facility_detail", facility_id=fac.id))

        action = request.form.get("action")
        if action == "save_distance":
            try:
                other_id = int(request.form.get("other_facility_id"))
                km = parse_non_negative_float(request.form.get("distance_km"), "Distance (km)", 5000.0)
                transit = parse_positive_int(request.form.get("transit_days", 1), "Transit days", 30)
                feasible = request.form.get("transport_feasible") == "on"
            except (TypeError, ValueError) as err:
                flash(str(err), "danger")
                return redirect(url_for("inventory.facility_detail", facility_id=fac.id))

            if other_id == fac.id:
                flash("Cannot set distance to the same facility.", "danger")
                return redirect(url_for("inventory.facility_detail", facility_id=fac.id))

            dist = FacilityDistance.query.filter(
                db.or_(
                    db.and_(
                        FacilityDistance.from_facility_id == fac.id,
                        FacilityDistance.to_facility_id == other_id,
                    ),
                    db.and_(
                        FacilityDistance.from_facility_id == other_id,
                        FacilityDistance.to_facility_id == fac.id,
                    ),
                )
            ).first()
            if dist:
                dist.distance_km = km
                dist.estimated_transit_days = transit
                dist.transport_feasible = feasible
            else:
                db.session.add(
                    FacilityDistance(
                        from_facility_id=fac.id,
                        to_facility_id=other_id,
                        distance_km=km,
                        estimated_transit_days=transit,
                        transport_feasible=feasible,
                    )
                )
            db.session.commit()
            flash("Transport route distance saved.", "success")
            return redirect(url_for("inventory.facility_detail", facility_id=fac.id))

    preds = predict_all_stockouts(facility_id=fac.id)
    expiry_data = analyze_expiry(facility_id=fac.id)
    batches = (
        StockBatch.query.filter(StockBatch.facility_id == fac.id, StockBatch.quantity > 0)
        .order_by(StockBatch.expiry_date.asc())
        .all()
    )
    distances = FacilityDistance.query.filter(
        db.or_(
            FacilityDistance.from_facility_id == fac.id,
            FacilityDistance.to_facility_id == fac.id,
        )
    ).all()
    other_facilities = Facility.query.filter(Facility.id != fac.id).order_by(Facility.code.asc()).all()

    return render_template(
        "facility_detail.html",
        facility=fac,
        predictions=preds,
        expiry_data=expiry_data,
        batches=batches,
        distances=distances,
        other_facilities=other_facilities,
        today=date.today(),
    )


@inventory_bp.route("/inventory")
@login_required
def inventory():
    ref = date.today()
    q = request.args.get("q", "").strip().lower()
    fac_id = request.args.get("facility_id", type=int)
    category = request.args.get("category", "").strip()
    status_filter = request.args.get("status", "all").strip()
    sort_by = request.args.get("sort", "expiry").strip()

    query = StockBatch.query.join(Facility).join(Medicine).filter(StockBatch.quantity > 0)
    if fac_id:
        query = query.filter(StockBatch.facility_id == fac_id)
    if category:
        query = query.filter(Medicine.category == category)

    batches = query.all()

    filtered = []
    for b in batches:
        dte = b.days_to_expiry(ref)
        is_usable = b.status == "active" and dte > 0
        if status_filter == "usable" and not is_usable:
            continue
        elif status_filter == "near_expiry" and not (is_usable and dte <= 30):
            continue
        elif status_filter == "expired" and is_usable:
            continue

        if q:
            hay = f"{b.batch_number} {b.medicine.code} {b.medicine.name} {b.facility.code} {b.facility.name}".lower()
            if q not in hay:
                continue

        filtered.append(
            {
                "batch": b,
                "days_to_expiry": dte,
                "is_usable": is_usable,
                "total_value": round(b.quantity * b.effective_unit_cost(), 2),
            }
        )

    if sort_by == "qty_desc":
        filtered.sort(key=lambda x: -x["batch"].quantity)
    elif sort_by == "qty_asc":
        filtered.sort(key=lambda x: x["batch"].quantity)
    elif sort_by == "medicine":
        filtered.sort(key=lambda x: x["batch"].medicine.code)
    else:
        filtered.sort(key=lambda x: (x["days_to_expiry"], x["batch"].facility.code))

    facilities_list = Facility.query.order_by(Facility.code.asc()).all()
    medicines_list = Medicine.query.order_by(Medicine.code.asc()).all()
    categories = sorted({m.category for m in medicines_list})

    return render_template(
        "inventory.html",
        items=filtered,
        facilities=facilities_list,
        medicines=medicines_list,
        categories=categories,
        filters={
            "q": request.args.get("q", ""),
            "facility_id": fac_id,
            "category": category,
            "status": status_filter,
            "sort": sort_by,
        },
        today=ref,
    )


@inventory_bp.route("/inventory/add-medicine", methods=["POST"])
@login_required
@write_access_required
def add_medicine():
    user = current_demo_user()
    code = request.form.get("code", "").strip().upper()
    name = request.form.get("name", "").strip()
    generic_name = request.form.get("generic_name", "").strip() or name
    category = request.form.get("category", "General").strip()
    dosage_form = request.form.get("dosage_form", "Tablets").strip()
    unit = request.form.get("unit", "packs").strip()
    storage_condition = request.form.get("storage_condition", "Room Temp (15-25°C)").strip()
    description = request.form.get("description", "").strip()

    if not code or not name:
        flash("Medicine code and name are required.", "danger")
        return redirect(url_for("inventory.inventory"))
    if Medicine.query.filter_by(code=code).first():
        flash(f"Medicine code '{code}' already exists.", "danger")
        return redirect(url_for("inventory.inventory"))

    try:
        unit_cost = parse_non_negative_float(request.form.get("unit_cost", 5.0), "Unit Cost", 50000.0)
    except ValueError as err:
        flash(str(err), "danger")
        return redirect(url_for("inventory.inventory"))

    med = Medicine(
        code=code,
        name=name,
        generic_name=generic_name,
        category=category,
        dosage_form=dosage_form,
        unit=unit,
        unit_cost=unit_cost,
        is_essential=request.form.get("is_essential") == "on",
        storage_condition=storage_condition,
        description=description,
    )
    db.session.add(med)
    db.session.flush()
    db.session.add(
        AuditLog(
            entity_type="medicine",
            entity_id=med.id,
            action="medicine_created",
            actor=user["display_name"],
            details=f"Added medicine {med.code}: {med.name}.",
        )
    )
    db.session.commit()
    flash(f"Medicine {med.code} added to catalog.", "success")
    return redirect(url_for("inventory.medicine_detail", medicine_id=med.id))


@inventory_bp.route("/inventory/add-batch", methods=["POST"])
@login_required
@write_access_required
def add_batch():
    user = current_demo_user()
    try:
        fac_id = int(request.form.get("facility_id"))
        med_id = int(request.form.get("medicine_id"))
        qty = parse_positive_int(request.form.get("quantity"), "Batch Quantity", 500000)
        expiry_date = parse_date(request.form.get("expiry_date"), "Expiry Date")
        safety_stock = parse_non_negative_int(
            request.form.get("safety_stock", 15), "Safety Stock", 100000
        )
        lead_time = parse_positive_int(
            request.form.get("lead_time_days", 7), "Supplier Lead Time", 120
        )
    except (TypeError, ValueError) as err:
        flash(str(err), "danger")
        return redirect(url_for("inventory.inventory"))

    batch_number = request.form.get("batch_number", "").strip().upper()
    supplier_name = request.form.get("supplier_name", "").strip() or "Simulated Supplier"
    if not batch_number:
        flash("Batch number is required.", "danger")
        return redirect(url_for("inventory.inventory"))

    fac = db.session.get(Facility, fac_id)
    med = db.session.get(Medicine, med_id)
    if not fac or not med:
        flash("Selected facility or medicine was not found.", "danger")
        return redirect(url_for("inventory.inventory"))

    policy = FacilityMedicinePolicy.query.filter_by(facility_id=fac.id, medicine_id=med.id).first()
    if not policy:
        policy = FacilityMedicinePolicy(
            facility_id=fac.id,
            medicine_id=med.id,
            safety_stock=safety_stock,
            supplier_lead_time_days=lead_time,
        )
        db.session.add(policy)
    else:
        policy.safety_stock = safety_stock
        policy.supplier_lead_time_days = lead_time

    batch = StockBatch(
        facility_id=fac.id,
        medicine_id=med.id,
        batch_number=batch_number,
        quantity=qty,
        initial_quantity=qty,
        expiry_date=expiry_date,
        received_date=date.today(),
        supplier_name=supplier_name,
        status="active",
        notes="Manual entry via Inventory UI",
    )
    db.session.add(batch)
    db.session.flush()
    db.session.add(
        AuditLog(
            entity_type="batch",
            entity_id=batch.id,
            action="batch_added",
            actor=user["display_name"],
            details=f"Added batch {batch.batch_number} ({qty} {med.unit} of {med.code}) to {fac.code}, exp {expiry_date}.",
        )
    )
    db.session.commit()
    flash(f"Batch {batch.batch_number} added ({qty} {med.unit} at {fac.code}).", "success")
    return redirect(url_for("inventory.inventory"))


@inventory_bp.route("/inventory/record-consumption", methods=["POST"])
@login_required
@write_access_required
def record_consumption():
    """Dispense units using strict FEFO across usable non-expired batches and log consumption."""
    user = current_demo_user()
    ref = date.today()
    try:
        fac_id = int(request.form.get("facility_id"))
        med_id = int(request.form.get("medicine_id"))
        qty = parse_positive_int(request.form.get("quantity"), "Dispensed Quantity", 100000)
    except (TypeError, ValueError) as err:
        flash(str(err), "danger")
        return redirect(url_for("inventory.inventory"))

    usable = get_usable_batches(fac_id, med_id, reference_date=ref)
    total_usable = sum(b.quantity for b in usable)
    if qty > total_usable:
        flash(
            f"Cannot dispense {qty} units: only {total_usable} usable (non-expired) units available.",
            "danger",
        )
        return redirect(url_for("inventory.inventory"))

    rem = qty
    for b in usable:
        if rem <= 0:
            break
        take = min(rem, b.quantity)
        b.quantity -= take
        if b.quantity == 0:
            b.status = "depleted"
        rem -= take

    db.session.add(
        ConsumptionRecord(
            facility_id=fac_id,
            medicine_id=med_id,
            record_date=ref,
            quantity_consumed=float(qty),
            is_simulated=True,
            notes="FEFO dispensing logged via UI",
        )
    )
    db.session.add(
        AuditLog(
            entity_type="batch",
            action="fefo_dispense",
            actor=user["display_name"],
            details=f"Dispensed {qty} units (FEFO) at facility_id={fac_id}, medicine_id={med_id}.",
        )
    )
    db.session.commit()
    flash(f"Dispensed {qty} units using FEFO batch rotation and logged daily consumption.", "success")
    return redirect(request.referrer or url_for("inventory.inventory"))


@inventory_bp.route("/inventory/quarantine-batch/<int:batch_id>", methods=["POST"])
@login_required
@write_access_required
def quarantine_batch(batch_id):
    user = current_demo_user()
    batch = db.get_or_404(StockBatch, batch_id)
    batch.status = "quarantined"
    db.session.add(
        AuditLog(
            entity_type="batch",
            entity_id=batch.id,
            action="batch_quarantined",
            actor=user["display_name"],
            details=f"Quarantined batch {batch.batch_number} ({batch.quantity} units) at {batch.facility.code}.",
        )
    )
    db.session.commit()
    flash(f"Batch {batch.batch_number} quarantined and excluded from usable stock.", "info")
    return redirect(request.referrer or url_for("inventory.inventory"))


@inventory_bp.route("/medicines/<int:medicine_id>")
@login_required
def medicine_detail(medicine_id):
    med = db.get_or_404(Medicine, medicine_id)
    ref = date.today()
    preds = predict_all_stockouts(medicine_id=med.id, reference_date=ref)
    batches = (
        StockBatch.query.filter(StockBatch.medicine_id == med.id, StockBatch.quantity > 0)
        .order_by(StockBatch.expiry_date.asc())
        .all()
    )
    expiry_data = analyze_expiry(medicine_id=med.id, reference_date=ref)

    return render_template(
        "medicine_detail.html",
        medicine=med,
        predictions=preds,
        batches=batches,
        expiry_data=expiry_data,
        today=ref,
    )
