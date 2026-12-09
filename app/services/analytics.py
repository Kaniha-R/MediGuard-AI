from datetime import date, timedelta
import math
import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error

from app.extensions import db
from app.models import (
    ConsumptionRecord,
    Facility,
    FacilityDistance,
    FacilityMedicinePolicy,
    StockBatch,
    SystemSetting,
)


def get_setting_float(key: str, default: float) -> float:
    setting = db.session.get(SystemSetting, key)
    if setting is not None:
        try:
            return float(setting.value)
        except (TypeError, ValueError):
            pass
    return float(default)


def get_setting_int(key: str, default: int) -> int:
    setting = db.session.get(SystemSetting, key)
    if setting is not None:
        try:
            return int(float(setting.value))
        except (TypeError, ValueError):
            pass
    return int(default)


def get_policy(facility_id: int, medicine_id: int) -> FacilityMedicinePolicy:
    policy = FacilityMedicinePolicy.query.filter_by(
        facility_id=facility_id, medicine_id=medicine_id
    ).first()
    if policy is None:
        return FacilityMedicinePolicy(
            facility_id=facility_id,
            medicine_id=medicine_id,
            safety_stock=10,
            supplier_lead_time_days=7,
            confirmed_incoming_stock=0,
            max_stock_capacity=500,
        )
    return policy


def get_usable_batches(facility_id: int, medicine_id: int, reference_date: date = None):
    """Return active, non-empty, non-expired batches ordered by FEFO (expiry_date ASC)."""
    ref = reference_date or date.today()
    return (
        StockBatch.query.filter(
            StockBatch.facility_id == facility_id,
            StockBatch.medicine_id == medicine_id,
            StockBatch.status == "active",
            StockBatch.quantity > 0,
            StockBatch.expiry_date > ref,
        )
        .order_by(StockBatch.expiry_date.asc(), StockBatch.id.asc())
        .all()
    )


def get_expired_batches(facility_id: int = None, medicine_id: int = None, reference_date: date = None):
    """Return batches that are expired (expiry_date <= ref) or quarantined with quantity > 0."""
    ref = reference_date or date.today()
    query = StockBatch.query.filter(
        StockBatch.quantity > 0,
        db.or_(StockBatch.expiry_date <= ref, StockBatch.status == "quarantined"),
    )
    if facility_id is not None:
        query = query.filter(StockBatch.facility_id == facility_id)
    if medicine_id is not None:
        query = query.filter(StockBatch.medicine_id == medicine_id)
    return query.order_by(StockBatch.expiry_date.asc()).all()


def get_usable_stock(facility_id: int, medicine_id: int, reference_date: date = None) -> int:
    batches = get_usable_batches(facility_id, medicine_id, reference_date=reference_date)
    return int(sum(b.quantity for b in batches))


def get_expired_stock(facility_id: int, medicine_id: int, reference_date: date = None) -> int:
    batches = get_expired_batches(facility_id, medicine_id, reference_date=reference_date)
    return int(sum(b.quantity for b in batches))


def get_inventory_value(facility_id: int, medicine_id: int, reference_date: date = None) -> float:
    batches = get_usable_batches(facility_id, medicine_id, reference_date=reference_date)
    return round(sum(b.quantity * b.effective_unit_cost() for b in batches), 2)


def _haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def get_facility_distance(from_facility_id: int, to_facility_id: int):
    """Return dict with distance_km, estimated_transit_days, transport_feasible."""
    if from_facility_id == to_facility_id:
        return {"distance_km": 0.0, "estimated_transit_days": 0, "transport_feasible": True}

    dist = FacilityDistance.query.filter(
        db.or_(
            db.and_(
                FacilityDistance.from_facility_id == from_facility_id,
                FacilityDistance.to_facility_id == to_facility_id,
            ),
            db.and_(
                FacilityDistance.from_facility_id == to_facility_id,
                FacilityDistance.to_facility_id == from_facility_id,
            ),
        )
    ).first()

    max_km = get_setting_float("max_transport_distance_km", 350.0)
    if dist is not None:
        feasible = bool(dist.transport_feasible and dist.distance_km <= max_km)
        return {
            "distance_km": round(float(dist.distance_km), 1),
            "estimated_transit_days": int(max(1, dist.estimated_transit_days)),
            "transport_feasible": feasible,
        }

    f1 = db.session.get(Facility, from_facility_id)
    f2 = db.session.get(Facility, to_facility_id)
    if f1 and f2 and None not in (f1.latitude, f1.longitude, f2.latitude, f2.longitude):
        road_km = round(_haversine_km(f1.latitude, f1.longitude, f2.latitude, f2.longitude) * 1.25, 1)
        transit_days = max(1, int(math.ceil(road_km / 220.0)))
        return {
            "distance_km": road_km,
            "estimated_transit_days": transit_days,
            "transport_feasible": road_km <= max_km,
        }

    return {
        "distance_km": 999.0,
        "estimated_transit_days": 5,
        "transport_feasible": False,
    }


def get_consumption_stats(
    facility_id: int,
    medicine_id: int,
    lookback_days: int = None,
    reference_date: date = None,
) -> dict:
    """
    Compute historical consumption statistics and an explainable demand forecast.
    Uses Scikit-learn Ridge regression with trend + weekly seasonality when >= 14 days
    of positive consumption data exist; falls back transparently to moving average otherwise.
    """
    ref = reference_date or date.today()
    lookback = lookback_days or get_setting_int("prediction_lookback_days", 30)
    start_date = ref - timedelta(days=lookback - 1)

    records = (
        ConsumptionRecord.query.filter(
            ConsumptionRecord.facility_id == facility_id,
            ConsumptionRecord.medicine_id == medicine_id,
            ConsumptionRecord.record_date >= start_date,
            ConsumptionRecord.record_date <= ref,
        )
        .order_by(ConsumptionRecord.record_date.asc())
        .all()
    )

    if not records:
        return {
            "days_observed": 0,
            "lookback_days": lookback,
            "total_consumed": 0.0,
            "avg_daily_consumption": 0.0,
            "std_daily_consumption": 0.0,
            "recent_7d_avg": 0.0,
            "forecast_daily_demand": 0.0,
            "model_method": "No Historical Consumption Data",
            "model_mae": None,
            "trend_slope": 0.0,
            "series": [],
        }

    df = pd.DataFrame(
        [
            {"date": r.record_date, "qty": max(0.0, float(r.quantity_consumed))}
            for r in records
        ]
    )
    daily = df.groupby("date", as_index=False)["qty"].sum().sort_values("date")

    # Fill missing dates inside the observed span with 0 only if records exist across multiple days
    full_idx = pd.date_range(start=daily["date"].min(), end=ref, freq="D")
    daily_indexed = daily.set_index(pd.to_datetime(daily["date"]))["qty"].reindex(full_idx, fill_value=0.0)

    values = daily_indexed.values.astype(float)
    days_observed = len(values)
    total_consumed = float(np.sum(values))
    avg_daily = float(np.mean(values)) if days_observed > 0 else 0.0
    std_daily = float(np.std(values)) if days_observed > 1 else 0.0
    recent_7d_avg = float(np.mean(values[-7:])) if days_observed >= 1 else 0.0

    forecast_daily = avg_daily
    model_method = "Simple Moving Average (Insufficient History < 14 days)"
    model_mae = None
    trend_slope = 0.0

    if days_observed >= 14 and avg_daily > 0:
        dates_dt = daily_indexed.index
        t = np.arange(days_observed, dtype=float)
        dow = dates_dt.dayofweek.values.astype(float)
        is_weekend = (dow >= 5).astype(float)
        sin_dow = np.sin(2 * np.pi * dow / 7.0)
        cos_dow = np.cos(2 * np.pi * dow / 7.0)
        X = np.column_stack([t, is_weekend, sin_dow, cos_dow])
        y = values

        # Honest holdout MAE on last 5 days when >= 20 days available, else residual MAE
        if days_observed >= 20:
            split = days_observed - 5
            eval_model = Ridge(alpha=2.0)
            eval_model.fit(X[:split], y[:split])
            val_preds = np.clip(eval_model.predict(X[split:]), 0.0, None)
            model_mae = round(float(mean_absolute_error(y[split:], val_preds)), 3)
        else:
            eval_model = Ridge(alpha=2.0)
            eval_model.fit(X, y)
            preds_in = np.clip(eval_model.predict(X), 0.0, None)
            model_mae = round(float(mean_absolute_error(y, preds_in)), 3)

        model = Ridge(alpha=2.0)
        model.fit(X, y)
        trend_slope = round(float(model.coef_[0]), 4)

        # Predict next 7 days and average them as steady daily forecast
        future_start = ref + timedelta(days=1)
        future_dates = pd.date_range(start=future_start, periods=7, freq="D")
        ft = np.arange(days_observed, days_observed + 7, dtype=float)
        fdow = future_dates.dayofweek.values.astype(float)
        X_future = np.column_stack(
            [
                ft,
                (fdow >= 5).astype(float),
                np.sin(2 * np.pi * fdow / 7.0),
                np.cos(2 * np.pi * fdow / 7.0),
            ]
        )
        raw_forecast = float(np.mean(np.clip(model.predict(X_future), 0.0, None)))
        # Guardrail against noisy small-sample extrapolation
        lower = avg_daily * 0.5
        upper = avg_daily * 1.75
        forecast_daily = float(np.clip(raw_forecast, lower, upper))
        model_method = "Scikit-learn Ridge Regression (Trend + Weekly Seasonality)"

    series = [
        {"date": idx.strftime("%Y-%m-%d"), "qty": round(float(val), 2)}
        for idx, val in zip(daily_indexed.index, values)
    ]

    return {
        "days_observed": days_observed,
        "lookback_days": lookback,
        "total_consumed": round(total_consumed, 2),
        "avg_daily_consumption": round(avg_daily, 3),
        "std_daily_consumption": round(std_daily, 3),
        "recent_7d_avg": round(recent_7d_avg, 3),
        "forecast_daily_demand": round(forecast_daily, 3),
        "model_method": model_method,
        "model_mae": model_mae,
        "trend_slope": trend_slope,
        "series": series,
    }
