from datetime import date, datetime, timezone
import json
from app.extensions import db


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Facility(db.Model):
    __tablename__ = "facilities"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(24), unique=True, nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    facility_type = db.Column(db.String(50), nullable=False, default="Clinic")
    city = db.Column(db.String(80), nullable=False)
    region = db.Column(db.String(80), nullable=False, default="Metro District")
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    storage_capacity_units = db.Column(db.Integer, nullable=False, default=5000)
    contact_person = db.Column(db.String(100), nullable=True)
    contact_phone = db.Column(db.String(40), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    batches = db.relationship("StockBatch", backref="facility", lazy=True, cascade="all, delete-orphan")
    policies = db.relationship("FacilityMedicinePolicy", backref="facility", lazy=True, cascade="all, delete-orphan")
    consumption_records = db.relationship("ConsumptionRecord", backref="facility", lazy=True, cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Facility {self.code}: {self.name}>"


class FacilityDistance(db.Model):
    __tablename__ = "facility_distances"

    id = db.Column(db.Integer, primary_key=True)
    from_facility_id = db.Column(db.Integer, db.ForeignKey("facilities.id"), nullable=False)
    to_facility_id = db.Column(db.Integer, db.ForeignKey("facilities.id"), nullable=False)
    distance_km = db.Column(db.Float, nullable=False)
    estimated_transit_days = db.Column(db.Integer, nullable=False, default=1)
    transport_feasible = db.Column(db.Boolean, nullable=False, default=True)
    notes = db.Column(db.String(255), nullable=True)

    from_facility = db.relationship("Facility", foreign_keys=[from_facility_id])
    to_facility = db.relationship("Facility", foreign_keys=[to_facility_id])

    __table_args__ = (
        db.UniqueConstraint("from_facility_id", "to_facility_id", name="uq_facility_distance_pair"),
    )


class Medicine(db.Model):
    __tablename__ = "medicines"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(24), unique=True, nullable=False, index=True)
    name = db.Column(db.String(140), nullable=False)
    generic_name = db.Column(db.String(140), nullable=False)
    category = db.Column(db.String(60), nullable=False)
    dosage_form = db.Column(db.String(50), nullable=False, default="Tablets")
    unit = db.Column(db.String(30), nullable=False, default="packs")
    unit_cost = db.Column(db.Float, nullable=False, default=5.0)
    is_essential = db.Column(db.Boolean, nullable=False, default=True)
    storage_condition = db.Column(db.String(60), nullable=False, default="Room Temp (15-25°C)")
    description = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    batches = db.relationship("StockBatch", backref="medicine", lazy=True, cascade="all, delete-orphan")
    policies = db.relationship("FacilityMedicinePolicy", backref="medicine", lazy=True, cascade="all, delete-orphan")
    consumption_records = db.relationship("ConsumptionRecord", backref="medicine", lazy=True, cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Medicine {self.code}: {self.name}>"


class FacilityMedicinePolicy(db.Model):
    __tablename__ = "facility_medicine_policies"

    id = db.Column(db.Integer, primary_key=True)
    facility_id = db.Column(db.Integer, db.ForeignKey("facilities.id"), nullable=False, index=True)
    medicine_id = db.Column(db.Integer, db.ForeignKey("medicines.id"), nullable=False, index=True)
    safety_stock = db.Column(db.Integer, nullable=False, default=15)
    supplier_lead_time_days = db.Column(db.Integer, nullable=False, default=7)
    confirmed_incoming_stock = db.Column(db.Integer, nullable=False, default=0)
    expected_incoming_date = db.Column(db.Date, nullable=True)
    max_stock_capacity = db.Column(db.Integer, nullable=False, default=500)

    __table_args__ = (
        db.UniqueConstraint("facility_id", "medicine_id", name="uq_facility_medicine_policy"),
    )


class StockBatch(db.Model):
    __tablename__ = "stock_batches"

    id = db.Column(db.Integer, primary_key=True)
    facility_id = db.Column(db.Integer, db.ForeignKey("facilities.id"), nullable=False, index=True)
    medicine_id = db.Column(db.Integer, db.ForeignKey("medicines.id"), nullable=False, index=True)
    batch_number = db.Column(db.String(50), nullable=False, index=True)
    quantity = db.Column(db.Integer, nullable=False, default=0)
    initial_quantity = db.Column(db.Integer, nullable=False, default=0)
    manufacture_date = db.Column(db.Date, nullable=True)
    expiry_date = db.Column(db.Date, nullable=False, index=True)
    received_date = db.Column(db.Date, nullable=False, default=date.today)
    unit_cost = db.Column(db.Float, nullable=True)
    supplier_name = db.Column(db.String(120), nullable=False, default="Simulated Pharma Supply Co.")
    status = db.Column(db.String(30), nullable=False, default="active")
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    def days_to_expiry(self, reference_date=None):
        ref = reference_date or date.today()
        return (self.expiry_date - ref).days

    def is_expired(self, reference_date=None):
        return self.days_to_expiry(reference_date) <= 0

    def effective_unit_cost(self):
        if self.unit_cost is not None:
            return self.unit_cost
        return self.medicine.unit_cost if self.medicine else 0.0


class ConsumptionRecord(db.Model):
    __tablename__ = "consumption_records"

    id = db.Column(db.Integer, primary_key=True)
    facility_id = db.Column(db.Integer, db.ForeignKey("facilities.id"), nullable=False, index=True)
    medicine_id = db.Column(db.Integer, db.ForeignKey("medicines.id"), nullable=False, index=True)
    record_date = db.Column(db.Date, nullable=False, index=True)
    quantity_consumed = db.Column(db.Float, nullable=False, default=0.0)
    is_simulated = db.Column(db.Boolean, nullable=False, default=True)
    notes = db.Column(db.String(255), nullable=True)

    __table_args__ = (
        db.Index("ix_consumption_fac_med_date", "facility_id", "medicine_id", "record_date"),
    )


class TransferProposal(db.Model):
    __tablename__ = "transfer_proposals"

    id = db.Column(db.Integer, primary_key=True)
    proposal_code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    source_facility_id = db.Column(db.Integer, db.ForeignKey("facilities.id"), nullable=False)
    destination_facility_id = db.Column(db.Integer, db.ForeignKey("facilities.id"), nullable=False)
    medicine_id = db.Column(db.Integer, db.ForeignKey("medicines.id"), nullable=False)
    batch_id = db.Column(db.Integer, db.ForeignKey("stock_batches.id"), nullable=True)
    batch_allocation_json = db.Column(db.Text, nullable=False, default="[]")
    quantity = db.Column(db.Integer, nullable=False)
    distance_km = db.Column(db.Float, nullable=False, default=0.0)
    estimated_transit_days = db.Column(db.Integer, nullable=False, default=1)
    urgency = db.Column(db.String(20), nullable=False, default="Medium")
    reason = db.Column(db.Text, nullable=False)
    calculation_details_json = db.Column(db.Text, nullable=False, default="{}")
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    created_by = db.Column(db.String(80), nullable=False, default="MediGuard Engine")
    reviewed_by = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)
    completed_at = db.Column(db.DateTime, nullable=True)

    source_facility = db.relationship("Facility", foreign_keys=[source_facility_id])
    destination_facility = db.relationship("Facility", foreign_keys=[destination_facility_id])
    medicine = db.relationship("Medicine", foreign_keys=[medicine_id])
    primary_batch = db.relationship("StockBatch", foreign_keys=[batch_id])

    @property
    def batch_allocations(self):
        try:
            return json.loads(self.batch_allocation_json or "[]")
        except (TypeError, ValueError):
            return []

    @property
    def calculation_details(self):
        try:
            return json.loads(self.calculation_details_json or "{}")
        except (TypeError, ValueError):
            return {}


class ProcurementRecommendation(db.Model):
    __tablename__ = "procurement_recommendations"

    id = db.Column(db.Integer, primary_key=True)
    recommendation_code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    facility_id = db.Column(db.Integer, db.ForeignKey("facilities.id"), nullable=False, index=True)
    medicine_id = db.Column(db.Integer, db.ForeignKey("medicines.id"), nullable=False, index=True)
    recommended_quantity = db.Column(db.Integer, nullable=False)
    reorder_point = db.Column(db.Float, nullable=False)
    current_usable_stock = db.Column(db.Float, nullable=False)
    confirmed_incoming_stock = db.Column(db.Float, nullable=False, default=0.0)
    lead_time_demand = db.Column(db.Float, nullable=False)
    safety_stock = db.Column(db.Float, nullable=False)
    urgency = db.Column(db.String(20), nullable=False, default="Medium")
    expected_reorder_date = db.Column(db.Date, nullable=False, default=date.today)
    estimated_cost = db.Column(db.Float, nullable=False, default=0.0)
    reason = db.Column(db.Text, nullable=False)
    calculation_details_json = db.Column(db.Text, nullable=False, default="{}")
    status = db.Column(db.String(20), nullable=False, default="recommended", index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    facility = db.relationship("Facility", foreign_keys=[facility_id])
    medicine = db.relationship("Medicine", foreign_keys=[medicine_id])

    @property
    def calculation_details(self):
        try:
            return json.loads(self.calculation_details_json or "{}")
        except (TypeError, ValueError):
            return {}


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    entity_type = db.Column(db.String(40), nullable=False, index=True)
    entity_id = db.Column(db.Integer, nullable=True)
    action = db.Column(db.String(60), nullable=False)
    actor = db.Column(db.String(80), nullable=False, default="Demo Operator")
    details = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)


class SystemSetting(db.Model):
    __tablename__ = "system_settings"

    key = db.Column(db.String(80), primary_key=True)
    value = db.Column(db.String(255), nullable=False)
    description = db.Column(db.String(255), nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)
