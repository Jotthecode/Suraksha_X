"""District risk from the real-data NCRB model: nearest-district lookup and score combination."""

import datetime

import numpy as np

from app.services import risk as R

NOON = datetime.datetime(2026, 12, 5, 12, 0)
MIDNIGHT = datetime.datetime(2026, 12, 5, 1, 0)


def _predictor(monkeypatch, probs_low, probs_high):
    p = R.CrimeHotspotPredictor()
    rows = [
        {"district": "Quietpur", "state": "Test", "category": "Low Risk", "rate_last": 10.0, "year_last": 2020,
         "lat": 20.0, "lon": 75.0, "probs": probs_low},
        {"district": "Riskabad", "state": "Test", "category": "High Risk", "rate_last": 80.0, "year_last": 2020,
         "lat": 25.0, "lon": 80.0, "probs": probs_high},
    ]
    monkeypatch.setattr(p, "districts", rows)
    monkeypatch.setattr(p, "district_xy", np.array([(r["lat"], r["lon"]) for r in rows]))
    monkeypatch.setattr(p, "district_probs", np.array([r["probs"] for r in rows]))
    return p


def test_nearest_district_and_fallback(monkeypatch):
    p = _predictor(monkeypatch, [0.8, 0.15, 0.05], [0.05, 0.15, 0.8])
    d, km = p.district_for(20.1, 75.1)
    assert d["district"] == "Quietpur" and km < 20
    far, _ = p.district_for(8.0, 95.0)  # Andaman sea, > 150 km from both
    assert far is None
    probs = p.district_probs_for([(20.1, 75.1), (8.0, 95.0)])
    assert np.allclose(probs[0], [0.8, 0.15, 0.05])
    assert np.allclose(probs[1], R.NEUTRAL_PROBS)


def test_high_risk_district_scores_higher_same_local_conditions(monkeypatch):
    p = _predictor(monkeypatch, [0.8, 0.15, 0.05], [0.05, 0.15, 0.8])
    same = dict(lighting=np.array([0.5]), density=np.array([0.5]), police_km=np.array([2.0]), timestamp=NOON)
    low, _ = p.predict_batch(points=[(20.0, 75.0)], **same)
    high, _ = p.predict_batch(points=[(25.0, 80.0)], **same)
    assert high[0] - low[0] > 0.4
    assert R.category_index(low)[0] == 0 and R.category_index(high)[0] == 2


def test_night_darkness_raises_risk(monkeypatch):
    p = _predictor(monkeypatch, [1 / 3] * 3, [1 / 3] * 3)
    day, _ = p.predict_batch(np.array([0.9]), np.array([0.9]), np.array([0.5]), NOON, points=[(20.0, 75.0)])
    night, _ = p.predict_batch(np.array([0.0]), np.array([0.0]), np.array([8.0]), MIDNIGHT, points=[(20.0, 75.0)])
    assert night[0] > day[0] + 0.15


def test_predict_reports_district(monkeypatch):
    p = _predictor(monkeypatch, [0.05, 0.15, 0.8], [0.05, 0.15, 0.8])
    out = p.predict(20.0, 75.0, timestamp=NOON, lighting=0.5, density=0.5)
    assert out["district"]["name"] == "Quietpur"
    assert out["factors"]["district_risk"] == "Low Risk"
    assert out["model_version"] == R.MODEL_VERSION
    assert set(out["probabilities"]) == {"low", "medium", "high"}
