from datetime import date, timedelta
import unittest

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import ConsumptionRecord, Facility, Medicine, StockBatch
from app.services.expiry import analyze_expiry


class TestExpiryIntelligence(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestingConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        self.fac = Facility(code="FAC-E1", name="Expiry Test Clinic", city="TestCity")
        self.med = Medicine(code="MED-E1", name="Expiry Med", generic_name="Test", category="General", unit="packs", unit_cost=5.0)
        db.session.add_all([self.fac, self.med])
        db.session.flush()
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_expiry_buckets_and_fefo_unused_estimation(self):
        ref = date.today()
        db.session.add_all([
            StockBatch(facility_id=self.fac.id, medicine_id=self.med.id, batch_number="B-EXP", quantity=5, initial_quantity=5, expiry_date=ref - timedelta(days=1), status="active"),
            StockBatch(facility_id=self.fac.id, medicine_id=self.med.id, batch_number="B-7D", quantity=10, initial_quantity=10, expiry_date=ref + timedelta(days=5), status="active"),
            StockBatch(facility_id=self.fac.id, medicine_id=self.med.id, batch_number="B-15D", quantity=20, initial_quantity=20, expiry_date=ref + timedelta(days=12), status="active"),
            StockBatch(facility_id=self.fac.id, medicine_id=self.med.id, batch_number="B-30D", quantity=15, initial_quantity=15, expiry_date=ref + timedelta(days=25), status="active"),
            StockBatch(facility_id=self.fac.id, medicine_id=self.med.id, batch_number="B-60D", quantity=30, initial_quantity=30, expiry_date=ref + timedelta(days=45), status="active"),
        ])
        # Daily consumption = 1.0/day
        for i in range(10):
            db.session.add(
                ConsumptionRecord(
                    facility_id=self.fac.id,
                    medicine_id=self.med.id,
                    record_date=ref - timedelta(days=i),
                    quantity_consumed=1.0,
                )
            )
        db.session.commit()

        result = analyze_expiry(facility_id=self.fac.id, medicine_id=self.med.id, reference_date=ref)
        self.assertEqual(result["counts"]["expired"], 1)
        self.assertEqual(result["counts"]["within_7"], 1)
        self.assertEqual(result["counts"]["within_15"], 1)
        self.assertEqual(result["counts"]["within_30"], 1)
        self.assertEqual(result["counts"]["within_60"], 1)

        # Expired batch must never be transfer eligible
        self.assertFalse(result["buckets"]["expired"][0]["transfer_eligible"])

        # B-7D: 10 units, 5 days at 1/day -> 5 consumed, 5 unused
        b7 = result["buckets"]["within_7"][0]
        self.assertEqual(b7["estimated_unused"], 5)


if __name__ == "__main__":
    unittest.main()
