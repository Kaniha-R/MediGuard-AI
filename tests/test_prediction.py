from datetime import date, timedelta
import unittest

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import ConsumptionRecord, Facility, FacilityMedicinePolicy, Medicine, StockBatch
from app.services.prediction import predict_stockout


class TestStockoutPrediction(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestingConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        self.fac = Facility(code="FAC-T1", name="Test Clinic", city="TestCity")
        self.med = Medicine(code="MED-T1", name="Test Med", generic_name="Test", category="General", unit="packs", unit_cost=10.0)
        db.session.add_all([self.fac, self.med])
        db.session.flush()

        db.session.add(
            FacilityMedicinePolicy(
                facility_id=self.fac.id,
                medicine_id=self.med.id,
                safety_stock=10,
                supplier_lead_time_days=5,
                confirmed_incoming_stock=0,
            )
        )
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_expired_batches_excluded_from_usable_stock(self):
        ref = date.today()
        db.session.add_all([
            StockBatch(
                facility_id=self.fac.id,
                medicine_id=self.med.id,
                batch_number="EXP-1",
                quantity=50,
                initial_quantity=50,
                expiry_date=ref - timedelta(days=1),
                status="active",
            ),
            StockBatch(
                facility_id=self.fac.id,
                medicine_id=self.med.id,
                batch_number="ACT-1",
                quantity=12,
                initial_quantity=12,
                expiry_date=ref + timedelta(days=60),
                status="active",
            ),
        ])
        for i in range(10):
            db.session.add(
                ConsumptionRecord(
                    facility_id=self.fac.id,
                    medicine_id=self.med.id,
                    record_date=ref - timedelta(days=i),
                    quantity_consumed=3.0,
                )
            )
        db.session.commit()

        pred = predict_stockout(self.fac.id, self.med.id, reference_date=ref)
        self.assertEqual(pred["usable_stock"], 12)
        self.assertEqual(pred["expired_stock"], 50)
        self.assertAlmostEqual(pred["days_remaining"], 4.0, places=1)
        self.assertEqual(pred["risk_level"], "Critical")

    def test_zero_consumption_handled_safely(self):
        ref = date.today()
        db.session.add(
            StockBatch(
                facility_id=self.fac.id,
                medicine_id=self.med.id,
                batch_number="ACT-Z",
                quantity=25,
                initial_quantity=25,
                expiry_date=ref + timedelta(days=90),
                status="active",
            )
        )
        db.session.commit()

        pred = predict_stockout(self.fac.id, self.med.id, reference_date=ref)
        self.assertEqual(pred["usable_stock"], 25)
        self.assertIsNone(pred["days_remaining"])
        self.assertIsNone(pred["predicted_stockout_date"])
        self.assertEqual(pred["risk_level"], "Low")

    def test_sklearn_forecast_triggers_with_sufficient_history(self):
        ref = date.today()
        db.session.add(
            StockBatch(
                facility_id=self.fac.id,
                medicine_id=self.med.id,
                batch_number="ACT-ML",
                quantity=40,
                initial_quantity=40,
                expiry_date=ref + timedelta(days=120),
                status="active",
            )
        )
        for i in range(25):
            db.session.add(
                ConsumptionRecord(
                    facility_id=self.fac.id,
                    medicine_id=self.med.id,
                    record_date=ref - timedelta(days=24 - i),
                    quantity_consumed=2.0 + (i % 3) * 0.2,
                )
            )
        db.session.commit()

        pred = predict_stockout(self.fac.id, self.med.id, reference_date=ref)
        self.assertIn("Scikit-learn Ridge Regression", pred["model_method"])
        self.assertIsNotNone(pred["model_mae"])
        self.assertGreaterEqual(pred["model_mae"], 0.0)


if __name__ == "__main__":
    unittest.main()
