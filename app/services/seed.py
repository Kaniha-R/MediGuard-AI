from datetime import date, timedelta
import math
import random

from app.extensions import db
from app.models import (
    AuditLog,
    ConsumptionRecord,
    Facility,
    FacilityDistance,
    FacilityMedicinePolicy,
    Medicine,
    ProcurementRecommendation,
    StockBatch,
    SystemSetting,
    TransferProposal,
)
from app.services.procurement import generate_procurement_recommendations
from app.services.redistribution import generate_transfer_proposals


def _generate_consumption_series(
    facility_id: int,
    medicine_id: int,
    base_daily: float,
    days: int = 35,
    seed_offset: int = 0,
    trend_per_day: float = 0.0,
    reference_date: date = None,
):
    """Create realistic simulated daily consumption history with weekday/weekend variation."""
    ref = reference_date or date.today()
    rng = random.Random(1000 + facility_id * 37 + medicine_id * 13 + seed_offset)
    records = []
    for i in range(days):
        d = ref - timedelta(days=days - 1 - i)
        dow = d.weekday()
        weekend_factor = 0.78 if dow >= 5 else 1.08
        noise = rng.uniform(0.82, 1.18)
        qty = max(0.0, round((base_daily + trend_per_day * i) * weekend_factor * noise, 2))
        records.append(
            ConsumptionRecord(
                facility_id=facility_id,
                medicine_id=medicine_id,
                record_date=d,
                quantity_consumed=qty,
                is_simulated=True,
                notes="Simulated historical dispensing record",
            )
        )
    db.session.add_all(records)


def _generate_exact_avg_series(
    facility_id: int,
    medicine_id: int,
    target_avg: float,
    days: int = 30,
    reference_date: date = None,
):
    """Generate varied daily consumption records whose mean closely matches target_avg."""
    ref = reference_date or date.today()
    pattern = [0.8, 1.0, 1.2, 1.0, 1.1, 0.9, 1.0]
    records = []
    for i in range(days):
        d = ref - timedelta(days=days - 1 - i)
        factor = pattern[i % len(pattern)]
        qty = round(target_avg * factor, 2)
        records.append(
            ConsumptionRecord(
                facility_id=facility_id,
                medicine_id=medicine_id,
                record_date=d,
                quantity_consumed=qty,
                is_simulated=True,
                notes="Simulated demo scenario dispensing record",
            )
        )
    db.session.add_all(records)


def seed_database(reset: bool = False, actor: str = "System Seeder") -> dict:
    """
    Populate SQLite database with simulated multi-facility healthcare supply-chain data,
    including the exact A/B/C & X/Y/Z Demo Scenario.
    If reset=True, clears existing operational data first.
    """
    if not reset and Facility.query.first() is not None:
        return {"seeded": False, "message": "Database already initialized."}

    if reset:
        AuditLog.query.delete()
        ProcurementRecommendation.query.delete()
        TransferProposal.query.delete()
        ConsumptionRecord.query.delete()
        StockBatch.query.delete()
        FacilityMedicinePolicy.query.delete()
        FacilityDistance.query.delete()
        Medicine.query.delete()
        Facility.query.delete()
        SystemSetting.query.delete()
        db.session.commit()

    ref = date.today()

    # Default system settings
    settings = [
        SystemSetting(
            key="max_transport_distance_km",
            value="350",
            description="Maximum feasible inter-facility transfer distance in km",
        ),
        SystemSetting(
            key="prediction_lookback_days",
            value="30",
            description="Historical window (days) used for consumption analytics and forecasting",
        ),
        SystemSetting(
            key="min_destination_shelf_life_days",
            value="3",
            description="Minimum usable days remaining required after transit at destination",
        ),
    ]
    db.session.add_all(settings)

    # 1. Facilities (A, B, C, D, E)
    facilities_data = [
        {
            "code": "FAC-A",
            "name": "Facility A — Metro General Clinic",
            "facility_type": "Clinic",
            "city": "Metro Center",
            "region": "Central Metro",
            "latitude": 13.0827,
            "longitude": 80.2707,
            "storage_capacity_units": 2500,
            "contact_person": "Dr. A. Nair (Simulated)",
            "contact_phone": "+1-555-0101",
        },
        {
            "code": "FAC-B",
            "name": "Facility B — Central Regional Depot",
            "facility_type": "Regional Depot",
            "city": "Central Hub",
            "region": "Central Metro",
            "latitude": 13.1986,
            "longitude": 80.0250,
            "storage_capacity_units": 15000,
            "contact_person": "R. Patel, PharmD (Simulated)",
            "contact_phone": "+1-555-0102",
        },
        {
            "code": "FAC-C",
            "name": "Facility C — Eastside Community Hospital",
            "facility_type": "General Hospital",
            "city": "Eastside",
            "region": "Eastern District",
            "latitude": 12.9716,
            "longitude": 80.2400,
            "storage_capacity_units": 6000,
            "contact_person": "M. Chen, PharmD (Simulated)",
            "contact_phone": "+1-555-0103",
        },
        {
            "code": "FAC-D",
            "name": "Facility D — Northgate Primary Care",
            "facility_type": "Primary Health Center",
            "city": "Northgate",
            "region": "Northern Zone",
            "latitude": 13.4100,
            "longitude": 80.1200,
            "storage_capacity_units": 3000,
            "contact_person": "S. Iyer (Simulated)",
            "contact_phone": "+1-555-0104",
        },
        {
            "code": "FAC-E",
            "name": "Facility E — Southport District Hospital",
            "facility_type": "General Hospital",
            "city": "Southport",
            "region": "Southern Coast",
            "latitude": 11.9416,
            "longitude": 79.8083,
            "storage_capacity_units": 7500,
            "contact_person": "L. Gomez (Simulated)",
            "contact_phone": "+1-555-0105",
        },
    ]
    fac_map = {}
    for fd in facilities_data:
        f = Facility(**fd)
        db.session.add(f)
        db.session.flush()
        fac_map[f.code] = f

    # 2. Pairwise distances
    distances = [
        ("FAC-A", "FAC-B", 42.0, 1, True, "Metro express corridor"),
        ("FAC-A", "FAC-C", 18.5, 1, True, "Intra-city cold-chain van"),
        ("FAC-A", "FAC-D", 54.0, 1, True, "North arterial highway"),
        ("FAC-A", "FAC-E", 162.0, 2, True, "Coastal regional route"),
        ("FAC-B", "FAC-C", 48.0, 1, True, "Depot-to-Eastside shuttle"),
        ("FAC-B", "FAC-D", 38.0, 1, True, "Depot-to-Northgate shuttle"),
        ("FAC-B", "FAC-E", 175.0, 2, True, "Depot-to-Southport freight"),
        ("FAC-C", "FAC-D", 68.0, 1, True, "Outer ring road"),
        ("FAC-C", "FAC-E", 145.0, 2, True, "Coastal highway"),
        ("FAC-D", "FAC-E", 390.0, 4, False, "Exceeds 350 km single-day cold-chain limit"),
    ]
    for c1, c2, km, tdays, feasible, note in distances:
        db.session.add(
            FacilityDistance(
                from_facility_id=fac_map[c1].id,
                to_facility_id=fac_map[c2].id,
                distance_km=km,
                estimated_transit_days=tdays,
                transport_feasible=feasible,
                notes=note,
            )
        )

    # 3. Medicines (X, Y, Z + 8 essential medicines = 11 medicines)
    medicines_data = [
        {
            "code": "MED-X",
            "name": "Medicine X — Amoxicillin 500mg",
            "generic_name": "Amoxicillin Trihydrate",
            "category": "Antibiotic",
            "dosage_form": "Capsules",
            "unit": "packs",
            "unit_cost": 12.50,
            "is_essential": True,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "Broad-spectrum penicillin antibiotic (Demo Scenario Medicine X).",
        },
        {
            "code": "MED-Y",
            "name": "Medicine Y — Paracetamol 500mg",
            "generic_name": "Acetaminophen",
            "category": "Analgesic",
            "dosage_form": "Tablets",
            "unit": "packs",
            "unit_cost": 4.20,
            "is_essential": True,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "First-line antipyretic and analgesic (Demo Scenario Medicine Y).",
        },
        {
            "code": "MED-Z",
            "name": "Medicine Z — Insulin Glargine 100U/mL",
            "generic_name": "Insulin Glargine",
            "category": "Antidiabetic",
            "dosage_form": "Vials",
            "unit": "vials",
            "unit_cost": 28.00,
            "is_essential": True,
            "storage_condition": "Cold Chain (2-8°C)",
            "description": "Long-acting basal insulin requiring cold-chain handling (Demo Scenario Medicine Z).",
        },
        {
            "code": "MED-004",
            "name": "Salbutamol 100mcg Inhaler",
            "generic_name": "Albuterol Sulfate",
            "category": "Respiratory",
            "dosage_form": "Inhaler",
            "unit": "inhalers",
            "unit_cost": 9.80,
            "is_essential": True,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "Short-acting bronchodilator for acute bronchospasm and asthma.",
        },
        {
            "code": "MED-005",
            "name": "Metformin 850mg",
            "generic_name": "Metformin Hydrochloride",
            "category": "Antidiabetic",
            "dosage_form": "Tablets",
            "unit": "packs",
            "unit_cost": 6.10,
            "is_essential": True,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "Oral antihyperglycemic agent for Type 2 diabetes management.",
        },
        {
            "code": "MED-006",
            "name": "Amlodipine 5mg",
            "generic_name": "Amlodipine Besylate",
            "category": "Cardiovascular",
            "dosage_form": "Tablets",
            "unit": "packs",
            "unit_cost": 5.40,
            "is_essential": True,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "Calcium channel blocker for hypertension and angina.",
        },
        {
            "code": "MED-007",
            "name": "Normal Saline 0.9% 500mL",
            "generic_name": "Sodium Chloride 0.9%",
            "category": "IV Fluids",
            "dosage_form": "IV Bags",
            "unit": "bags",
            "unit_cost": 3.90,
            "is_essential": True,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "Isotonic intravenous crystalloid solution.",
        },
        {
            "code": "MED-008",
            "name": "Ceftriaxone 1g Injection",
            "generic_name": "Ceftriaxone Sodium",
            "category": "Antibiotic",
            "dosage_form": "Vials",
            "unit": "vials",
            "unit_cost": 14.50,
            "is_essential": True,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "Third-generation cephalosporin for severe bacterial infections.",
        },
        {
            "code": "MED-009",
            "name": "Epinephrine 1mg/mL",
            "generic_name": "Adrenaline",
            "category": "Emergency",
            "dosage_form": "Ampoules",
            "unit": "boxes",
            "unit_cost": 22.00,
            "is_essential": True,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "Emergency vasopressor for anaphylaxis and cardiac resuscitation.",
        },
        {
            "code": "MED-010",
            "name": "Oral Rehydration Salts (ORS)",
            "generic_name": "Glucose-Electrolyte Mix",
            "category": "Emergency",
            "dosage_form": "Sachets",
            "unit": "boxes",
            "unit_cost": 3.20,
            "is_essential": True,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "WHO-formula oral rehydration therapy.",
        },
        {
            "code": "MED-011",
            "name": "Atorvastatin 20mg",
            "generic_name": "Atorvastatin Calcium",
            "category": "Cardiovascular",
            "dosage_form": "Tablets",
            "unit": "packs",
            "unit_cost": 7.60,
            "is_essential": False,
            "storage_condition": "Room Temp (15-25°C)",
            "description": "HMG-CoA reductase inhibitor for dyslipidemia.",
        },
    ]
    med_map = {}
    for md in medicines_data:
        m = Medicine(**md)
        db.session.add(m)
        db.session.flush()
        med_map[m.code] = m

    # =========================================================================
    # DEMO SCENARIO: Medicine X across Facilities A, B, C (A=5, B=100, C=20)
    # =========================================================================
    # Facility A: 5 units, ~1.25/day -> ~4.0 days remaining!
    db.session.add(
        FacilityMedicinePolicy(
            facility_id=fac_map["FAC-A"].id,
            medicine_id=med_map["MED-X"].id,
            safety_stock=10,
            supplier_lead_time_days=7,
            confirmed_incoming_stock=0,
            max_stock_capacity=200,
        )
    )
    db.session.add(
        StockBatch(
            facility_id=fac_map["FAC-A"].id,
            medicine_id=med_map["MED-X"].id,
            batch_number="AMX-A-2601",
            quantity=5,
            initial_quantity=30,
            manufacture_date=ref - timedelta(days=270),
            expiry_date=ref + timedelta(days=95),
            received_date=ref - timedelta(days=45),
            supplier_name="Apex Generics (Simulated)",
            status="active",
            notes="Demo Scenario: Facility A low stock (5 units)",
        )
    )
    _generate_exact_avg_series(
        fac_map["FAC-A"].id, med_map["MED-X"].id, target_avg=1.25, days=30, reference_date=ref
    )

    # Facility B: 100 units (25 near-expiry in 13 days + 75 long-dated in 180 days), safety=30 -> 70 surplus
    db.session.add(
        FacilityMedicinePolicy(
            facility_id=fac_map["FAC-B"].id,
            medicine_id=med_map["MED-X"].id,
            safety_stock=30,
            supplier_lead_time_days=5,
            confirmed_incoming_stock=0,
            max_stock_capacity=500,
        )
    )
    db.session.add_all(
        [
            StockBatch(
                facility_id=fac_map["FAC-B"].id,
                medicine_id=med_map["MED-X"].id,
                batch_number="AMX-B-NEAR13",
                quantity=25,
                initial_quantity=40,
                manufacture_date=ref - timedelta(days=340),
                expiry_date=ref + timedelta(days=13),
                received_date=ref - timedelta(days=120),
                supplier_name="Apex Generics (Simulated)",
                status="active",
                notes="Demo Scenario: Near-expiry surplus batch at Facility B",
            ),
            StockBatch(
                facility_id=fac_map["FAC-B"].id,
                medicine_id=med_map["MED-X"].id,
                batch_number="AMX-B-2609",
                quantity=75,
                initial_quantity=100,
                manufacture_date=ref - timedelta(days=90),
                expiry_date=ref + timedelta(days=180),
                received_date=ref - timedelta(days=20),
                supplier_name="Apex Generics (Simulated)",
                status="active",
                notes="Demo Scenario: Main reserve stock at Facility B",
            ),
        ]
    )
    _generate_consumption_series(
        fac_map["FAC-B"].id, med_map["MED-X"].id, base_daily=2.0, days=30, reference_date=ref
    )

    # Facility C: 20 units, safety=10, ~1.0/day
    db.session.add(
        FacilityMedicinePolicy(
            facility_id=fac_map["FAC-C"].id,
            medicine_id=med_map["MED-X"].id,
            safety_stock=10,
            supplier_lead_time_days=6,
            confirmed_incoming_stock=0,
            max_stock_capacity=250,
        )
    )
    db.session.add(
        StockBatch(
            facility_id=fac_map["FAC-C"].id,
            medicine_id=med_map["MED-X"].id,
            batch_number="AMX-C-2604",
            quantity=20,
            initial_quantity=50,
            manufacture_date=ref - timedelta(days=150),
            expiry_date=ref + timedelta(days=140),
            received_date=ref - timedelta(days=30),
            supplier_name="Apex Generics (Simulated)",
            status="active",
            notes="Demo Scenario: Facility C balanced stock (20 units)",
        )
    )
    _generate_consumption_series(
        fac_map["FAC-C"].id, med_map["MED-X"].id, base_daily=1.0, days=30, reference_date=ref
    )

    # =========================================================================
    # Additional realistic multi-facility data across MED-Y, MED-Z, MED-004..011
    # Including expired batches, 7/15/30/60-day expiry buckets, shortages, surpluses
    # =========================================================================
    inventory_matrix = [
        # (fac, med, safety, lead_time, incoming, avg_daily, batches: [(batch_no, qty, days_to_exp, status)])
        # Medicine Y
        ("FAC-A", "MED-Y", 25, 5, 0, 4.2, [("PCM-A-01", 65, 160, "active"), ("PCM-A-OLD", 8, -4, "active")]),
        ("FAC-B", "MED-Y", 60, 4, 0, 5.5, [("PCM-B-01", 210, 240, "active"), ("PCM-B-NEAR", 35, 22, "active")]),
        ("FAC-C", "MED-Y", 30, 5, 20, 3.8, [("PCM-C-01", 28, 110, "active")]),
        ("FAC-D", "MED-Y", 20, 6, 0, 3.1, [("PCM-D-01", 18, 5, "active"), ("PCM-D-02", 40, 130, "active")]),
        ("FAC-E", "MED-Y", 35, 7, 0, 4.0, [("PCM-E-01", 95, 190, "active")]),
        # Medicine Z (Cold Chain Insulin)
        ("FAC-A", "MED-Z", 12, 8, 0, 1.5, [("INS-A-01", 24, 75, "active")]),
        ("FAC-B", "MED-Z", 25, 6, 0, 2.2, [("INS-B-01", 80, 120, "active"), ("INS-B-EXP18", 18, 19, "active")]),
        ("FAC-C", "MED-Z", 15, 7, 0, 1.8, [("INS-C-01", 32, 95, "active")]),
        ("FAC-D", "MED-Z", 12, 9, 0, 2.4, [("INS-D-01", 7, 65, "active")]),  # Critical shortage (~3d)
        # Salbutamol MED-004
        ("FAC-A", "MED-004", 10, 6, 0, 1.4, [("SAL-A-01", 26, 150, "active")]),
        ("FAC-B", "MED-004", 20, 5, 0, 1.6, [("SAL-B-01", 55, 48, "active")]),
        ("FAC-E", "MED-004", 15, 7, 0, 1.9, [("SAL-E-EXP", 10, -2, "active"), ("SAL-E-02", 34, 110, "active")]),
        # Metformin MED-005
        ("FAC-B", "MED-005", 40, 5, 0, 4.0, [("MET-B-01", 140, 210, "active")]),
        ("FAC-C", "MED-005", 25, 6, 0, 3.2, [("MET-C-01", 42, 42, "active")]),
        ("FAC-D", "MED-005", 20, 7, 0, 2.5, [("MET-D-01", 38, 120, "active")]),
        # Amlodipine MED-006
        ("FAC-A", "MED-006", 15, 5, 0, 2.1, [("AML-A-01", 44, 175, "active")]),
        ("FAC-C", "MED-006", 20, 6, 0, 2.8, [("AML-C-01", 52, 85, "active")]),
        ("FAC-E", "MED-006", 20, 8, 15, 3.0, [("AML-E-01", 16, 100, "active")]),
        # Normal Saline MED-007
        ("FAC-A", "MED-007", 30, 4, 0, 5.0, [("NS-A-01", 85, 220, "active")]),
        ("FAC-B", "MED-007", 80, 4, 0, 7.5, [("NS-B-01", 260, 260, "active"), ("NS-B-02", 40, 27, "active")]),
        ("FAC-C", "MED-007", 40, 5, 0, 6.2, [("NS-C-01", 24, 140, "active")]),  # High/Critical shortage
        # Ceftriaxone MED-008
        ("FAC-B", "MED-008", 20, 6, 0, 1.8, [("CEF-B-01", 68, 130, "active")]),
        ("FAC-C", "MED-008", 15, 7, 0, 2.2, [("CEF-C-01", 9, 80, "active")]),  # Critical/High shortage
        ("FAC-E", "MED-008", 18, 8, 0, 2.0, [("CEF-E-01", 46, 55, "active")]),
        # Epinephrine MED-009
        ("FAC-A", "MED-009", 8, 7, 0, 0.9, [("EPI-A-01", 3, 90, "active")]),   # Critical shortage (~3.3d)
        ("FAC-B", "MED-009", 12, 5, 0, 0.8, [("EPI-B-01", 34, 160, "active")]),
        ("FAC-C", "MED-009", 10, 6, 0, 0.7, [("EPI-C-01", 16, 6, "active")]),   # 7-day expiry bucket
        # ORS MED-010
        ("FAC-D", "MED-010", 20, 5, 0, 2.6, [("ORS-D-01", 60, 190, "active")]),
        ("FAC-E", "MED-010", 25, 6, 0, 2.9, [("ORS-E-01", 72, 200, "active")]),
        # Atorvastatin MED-011
        ("FAC-A", "MED-011", 12, 6, 0, 1.3, [("ATV-A-01", 35, 145, "active")]),
        ("FAC-D", "MED-011", 15, 7, 0, 1.4, [("ATV-D-01", 30, 12, "active")]),  # 15-day expiry bucket
    ]

    for fac_code, med_code, safety, lead, inc, avg_d, batches in inventory_matrix:
        f_id = fac_map[fac_code].id
        m_id = med_map[med_code].id
        db.session.add(
            FacilityMedicinePolicy(
                facility_id=f_id,
                medicine_id=m_id,
                safety_stock=safety,
                supplier_lead_time_days=lead,
                confirmed_incoming_stock=inc,
                max_stock_capacity=600,
            )
        )
        for b_no, qty, d_exp, b_status in batches:
            db.session.add(
                StockBatch(
                    facility_id=f_id,
                    medicine_id=m_id,
                    batch_number=b_no,
                    quantity=qty,
                    initial_quantity=qty + 10,
                    manufacture_date=ref - timedelta(days=200),
                    expiry_date=ref + timedelta(days=d_exp),
                    received_date=ref - timedelta(days=40),
                    supplier_name="MedLink Simulated Pharma",
                    status=b_status,
                    notes="Simulated inventory batch",
                )
            )
        _generate_consumption_series(
            f_id, m_id, base_daily=avg_d, days=32, reference_date=ref
        )

    db.session.commit()

    # Generate initial pending transfer proposals and procurement recommendations
    proposals = generate_transfer_proposals(reference_date=ref, persist=True, actor=actor)
    procurements = generate_procurement_recommendations(
        reference_date=ref, persist=True, actor=actor
    )

    db.session.add(
        AuditLog(
            entity_type="demo_reset",
            entity_id=None,
            action="seed_initialized",
            actor=actor,
            details=(
                f"Seeded {len(fac_map)} facilities, {len(med_map)} medicines, "
                f"{len(proposals)} transfer proposals, and {len(procurements)} procurement plans (simulated data)."
            ),
        )
    )
    db.session.commit()

    return {
        "seeded": True,
        "facilities": len(fac_map),
        "medicines": len(med_map),
        "proposals": len(proposals),
        "procurements": len(procurements),
    }
