from datetime import date, timedelta
import unittest

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import (
    ConsumptionRecord,
    Facility,
    FacilityDistance,
    FacilityMedicinePolicy,
    Medicine,
    StockBatch,
    TransferProposal,
)
from app.services.analytics import get_usable_stock
from app.services.prediction import predict_stockout
from app.services.redistribution import (
    calculate_transferable_surplus,
    generate_transfer_proposals,
    update_proposal_status,
)
from app.services.seed import seed_database


class TestRedistributionEngine(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestingConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_demo_scenario_dynamic_transfer_and_execution(self):
        seed_database(reset=True, actor="Test")
        ref = date.today()

        fac_a = Facility.query.filter_by(code="FAC-A").first()
        fac_b = Facility.query.filter_by(code="FAC-B").first()
        fac_c = Facility.query.filter_by(code="FAC-C").first()
        med_x = Medicine.query.filter_by(code="MED-X").first()

        self.assertEqual(get_usable_stock(fac_a.id, med_x.id, ref), 5)
        self.assertEqual(get_usable_stock(fac_b.id, med_x.id, ref), 100)
        self.assertEqual(get_usable_stock(fac_c.id, med_x.id, ref), 20)

        pred_a = predict_stockout(fac_a.id, med_x.id, reference_date=ref)
        self.assertGreaterEqual(pred_a["days_remaining"], 3.5)
        self.assertLessEqual(pred_a["days_remaining"], 4.5)
        self.assertEqual(pred_a["risk_level"], "Critical")

        proposal = TransferProposal.query.filter_by(
            source_facility_id=fac_b.id,
            destination_facility_id=fac_a.id,
            medicine_id=med_x.id,
        ).first()
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal.status, "pending")
        self.assertGreater(proposal.quantity, 0)
        self.assertLessEqual(proposal.quantity, pred_a["shortage_qty"])

        # Should allocate from near-expiry batch AMX-B-NEAR13 first (FEFO)
        allocs = proposal.batch_allocations
        self.assertTrue(any(a["batch_number"] == "AMX-B-NEAR13" for a in allocs))

        # Approve and complete proposal
        ok, _ = update_proposal_status(proposal.id, "approved", actor="Test Admin", reference_date=ref)
        self.assertTrue(ok)
        ok, _ = update_proposal_status(proposal.id, "completed", actor="Test Admin", reference_date=ref)
        self.assertTrue(ok)

        self.assertEqual(get_usable_stock(fac_a.id, med_x.id, ref), 5 + proposal.quantity)
        self.assertEqual(get_usable_stock(fac_b.id, med_x.id, ref), 100 - proposal.quantity)

    def test_never_transfers_expired_or_infeasible_distance(self):
        ref = date.today()
        f1 = Facility(code="F1", name="Source", city="City1")
        f2 = Facility(code="F2", name="Dest", city="City2")
        med = Medicine(code="M1", name="Med", generic_name="Med", category="General", unit="packs", unit_cost=5.0)
        db.session.add_all([f1, f2, med])
        db.session.flush()

        # Route marked infeasible
        db.session.add(FacilityDistance(from_facility_id=f1.id, to_facility_id=f2.id, distance_km=500.0, estimated_transit_days=3, transport_feasible=False))
        db.session.add(FacilityMedicinePolicy(facility_id=f1.id, medicine_id=med.id, safety_stock=10, supplier_lead_time_days=5))
        db.session.add(FacilityMedicinePolicy(facility_id=f2.id, medicine_id=med.id, safety_stock=10, supplier_lead_time_days=5))

        # Expired batch at source + valid batch at source
        db.session.add(StockBatch(facility_id=f1.id, medicine_id=med.id, batch_number="EXP", quantity=100, initial_quantity=100, expiry_date=ref - timedelta(days=2), status="active"))
        db.session.add(StockBatch(facility_id=f2.id, medicine_id=med.id, batch_number="LOW", quantity=2, initial_quantity=2, expiry_date=ref + timedelta(days=60), status="active"))
        for i in range(10):
            db.session.add(ConsumptionRecord(facility_id=f2.id, medicine_id=med.id, record_date=ref - timedelta(days=i), quantity_consumed=2.0))
        db.session.commit()

        # Expired batch yields 0 transferable surplus
        surplus = calculate_transferable_surplus(f1.id, med.id, reference_date=ref)
        self.assertEqual(surplus["transferable_surplus"], 0)

        proposals = generate_transfer_proposals(reference_date=ref, persist=True)
        self.assertEqual(len(proposals), 0)


if __name__ == "__main__":
    unittest.main()
