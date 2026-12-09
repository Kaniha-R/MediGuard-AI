from datetime import date, timedelta
import unittest

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import (
    ConsumptionRecord,
    Facility,
    FacilityMedicinePolicy,
    Medicine,
    ProcurementRecommendation,
    StockBatch,
)
from app.services.procurement import (
    calculate_procurement_need,
    generate_procurement_recommendations,
    update_procurement_status,
)


class TestProcurementCalculations(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestingConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        self.fac = Facility(code="FAC-P1", name="Proc Clinic", city="TestCity")
        self.med = Medicine(code="MED-P1", name="Proc Med", generic_name="Proc", category="General", unit="packs", unit_cost=10.0)
        db.session.add_all([self.fac, self.med])
        db.session.flush()

        db.session.add(
            FacilityMedicinePolicy(
                facility_id=self.fac.id,
                medicine_id=self.med.id,
                safety_stock=15,
                supplier_lead_time_days=6,
                confirmed_incoming_stock=5,
            )
        )
        ref = date.today()
        db.session.add(
            StockBatch(
                facility_id=self.fac.id,
                medicine_id=self.med.id,
                batch_number="P-01",
                quantity=8,
                initial_quantity=8,
                expiry_date=ref + timedelta(days=90),
                status="active",
            )
        )
        for i in range(10):
            db.session.add(
                ConsumptionRecord(
                    facility_id=self.fac.id,
                    medicine_id=self.med.id,
                    record_date=ref - timedelta(days=i),
                    quantity_consumed=2.0,
                )
            )
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_reorder_formula_and_duplicate_prevention(self):
        ref = date.today()
        need = calculate_procurement_need(self.fac.id, self.med.id, reference_date=ref)
        # lead_time_demand = 2.0 * 6 = 12, safety = 15 => ROP = 27
        # usable (8) + incoming (5) = 13 => recommended_qty = 27 - 13 = 14
        self.assertAlmostEqual(need["lead_time_demand"], 12.0, places=1)
        self.assertAlmostEqual(need["reorder_point"], 27.0, places=1)
        self.assertEqual(need["recommended_quantity"], 14)

        first = generate_procurement_recommendations(reference_date=ref, persist=True)
        self.assertEqual(len(first), 1)
        self.assertEqual(ProcurementRecommendation.query.count(), 1)

        # Second call must not duplicate open shortage recommendation
        second = generate_procurement_recommendations(reference_date=ref, persist=True)
        self.assertEqual(len(second), 0)
        self.assertEqual(ProcurementRecommendation.query.count(), 1)

        # Ordering updates confirmed_incoming_stock
        rec = first[0]
        ok, _ = update_procurement_status(rec.id, "ordered", actor="Test Buyer", reference_date=ref)
        self.assertTrue(ok)
        policy = FacilityMedicinePolicy.query.filter_by(
            facility_id=self.fac.id, medicine_id=self.med.id
        ).first()
        self.assertEqual(policy.confirmed_incoming_stock, 5 + 14)


if __name__ == "__main__":
    unittest.main()
