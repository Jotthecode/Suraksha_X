"""
Area crime risk (India-wide)
SurakshaX – AI-Based Women Safety Platform

Two parts:

1. District risk – a Random Forest trained on REAL NCRB data (district-wise crimes against women,
   2001-2020, + Census 2011 factors; Mendeley DOI 10.17632/whrdh8c5zb.1, CC BY 4.0). It forecasts each
   district's Low / Medium / High risk class (rate per 100,000 women) from earlier years. Training and
   evaluation: backend/ml/train_crime_ncrb.py; the per-district forecast is in data/district_risk.json
   and the point's district is the nearest district centroid.

2. Local adjustment – a documented rule (not a trained model) that raises or lowers the district risk
   for the time of day, street lighting and activity around the point (bundled OpenStreetMap grid) and
   the distance to the nearest police station. NCRB publishes no incident-level time or location data,
   so this part cannot be learned from real labels.

risk_score = 0.18·P(low) + 0.50·P(medium) + 0.85·P(high) of the district, + local adjustment.
Categories: Low (< 0.40), Medium (0.40 - 0.62), High (>= 0.62).
"""

import datetime
import json
import os

import numpy as np

from ..config import DATA_DIR
from . import area_grid
from . import geo as geo_service

POLICE_FILE = os.path.join(DATA_DIR, "india_police_stations.json")
DISTRICT_FILE = os.path.join(DATA_DIR, "district_risk.json")
MODEL_VERSION = "ncrb-district-rf-v1"
MAX_DISTRICT_KM = 150.0  # beyond this no district centroid is a sensible proxy

TIME_WINDOWS = ["Late Night (00-04)", "Early Morning (04-08)", "Morning (08-12)",
                "Afternoon (12-16)", "Evening (16-20)", "Night (20-24)"]
CATEGORIES = {0: "Low Risk", 1: "Medium Risk", 2: "High Risk"}
CLASS_WEIGHTS = np.array([0.18, 0.50, 0.85])
LOW_MAX, MEDIUM_MAX = 0.40, 0.62
NEUTRAL_PROBS = np.array([1 / 3, 1 / 3, 1 / 3])


def get_time_of_day_bin(hour: int) -> int:
    """24 h -> 6 bins: 0 late night, 1 early morning, 2 morning, 3 afternoon, 4 evening, 5 night."""
    return min(5, max(0, hour // 4))


def category_index(score):
    return np.where(score < LOW_MAX, 0, np.where(score < MEDIUM_MAX, 1, 2))


def local_adjustment(time_bin, day_of_week, lighting, density, police_km):
    """Documented rule: night, darkness, isolation and distance from police raise risk; busy daytime lowers it."""
    lighting = np.asarray(lighting, dtype=float)
    density = np.asarray(density, dtype=float)
    police_km = np.asarray(police_km, dtype=float)
    night = time_bin in (0, 5)
    adj = {0: 0.10, 1: 0.02, 2: -0.03, 3: -0.03, 4: 0.04, 5: 0.08}[time_bin]
    if night:
        adj = adj + 0.10 * (1 - lighting) + 0.06 * (1 - density) + (0.02 if day_of_week >= 4 else 0.0)
    else:
        adj = adj + 0.03 * (1 - density)
    return adj + 0.04 * np.minimum(police_km, 8.0) / 8.0 - 0.02


def _load_police():
    try:
        with open(POLICE_FILE, encoding="utf-8") as f:
            data = json.load(f)["stations"]
        for st in data:  # some OSM names are signs/notes rather than station names
            name = st.get("name", "")
            if len(name) > 60 or "no entry" in name.lower():
                st["name"] = "Police Station"
            st["phone"] = st.get("phone") or "112"
        return data, np.array([(s["lat"], s["lon"]) for s in data], dtype=float)
    except Exception:
        return [], np.zeros((0, 2))


def _load_districts():
    try:
        with open(DISTRICT_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        rows = [d for d in raw["districts"] if d.get("lat") is not None]
        return (rows, np.array([(d["lat"], d["lon"]) for d in rows], dtype=float),
                np.array([d["probs"] for d in rows], dtype=float), raw.get("forecast_year"))
    except Exception:
        return [], np.zeros((0, 2)), np.zeros((0, 3)), None


class CrimeHotspotPredictor:
    def __init__(self):
        self.police, self.police_xy = _load_police()
        self.districts, self.district_xy, self.district_probs, self.forecast_year = _load_districts()

    # ---------------------------------------------------------------- lookups
    def police_distance_km(self, lat, lon):
        if len(self.police_xy) == 0:
            return 15.0, None
        d = geo_service.haversine_km(lat, lon, self.police_xy[:, 0], self.police_xy[:, 1])
        i = int(np.argmin(d))
        return float(min(d[i], 15.0)), self.police[i]

    def nearest_police(self, lat, lon, top_k=2):
        if len(self.police_xy) == 0:
            return []
        d = geo_service.haversine_km(lat, lon, self.police_xy[:, 0], self.police_xy[:, 1])
        out = []
        for i in np.argsort(d)[:top_k]:
            s = dict(self.police[i])
            s["distance_km"] = round(float(d[i]), 2)
            out.append(s)
        return out

    def district_for(self, lat, lon):
        """(district record or None, distance km) for the nearest district centroid."""
        if len(self.district_xy) == 0:
            return None, None
        d = geo_service.haversine_km(lat, lon, self.district_xy[:, 0], self.district_xy[:, 1])
        i = int(np.argmin(d))
        return (self.districts[i] if d[i] <= MAX_DISTRICT_KM else None), float(d[i])

    def district_probs_for(self, points):
        """Real-data district class probabilities for each (lat, lon); neutral where no district is near."""
        out = np.tile(NEUTRAL_PROBS, (len(points), 1))
        if len(self.district_xy) == 0:
            return out
        for k, (lat, lon) in enumerate(points):
            d = geo_service.haversine_km(lat, lon, self.district_xy[:, 0], self.district_xy[:, 1])
            i = int(np.argmin(d))
            if d[i] <= MAX_DISTRICT_KM:
                out[k] = self.district_probs[i]
        return out

    def location_features(self, points, area=None, fetch=True):
        """(lighting, density, police_km, source) for each point."""
        pts = [(float(a), float(b)) for a, b in points]
        police_km = np.array([self.police_distance_km(a, b)[0] for a, b in pts])
        # Bundled OpenStreetMap grid first: instant and independent of the public Overpass servers
        if area is None:
            grid = area_grid.features(pts)
            if grid is not None:
                return grid[0], grid[1], police_km, area_grid.SOURCE_LABEL
        if area is None and fetch:
            area = geo_service.fetch_area(pts[:: max(1, len(pts) // 60)] or pts, radius_m=600, timeout_s=12)
        lighting, density, _ = geo_service.features_at(pts, area)
        return lighting, density, police_km, ("openstreetmap" if area is not None else "defaults (map data unavailable)")

    # ---------------------------------------------------------------- prediction
    def predict_batch(self, lighting, density, police_km, timestamp=None, points=None):
        """Risk score per point and the district class probabilities behind it."""
        timestamp = timestamp or datetime.datetime.now()
        n = len(lighting)
        probs = self.district_probs_for(points) if points is not None else np.tile(NEUTRAL_PROBS, (n, 1))
        base = probs @ CLASS_WEIGHTS
        adj = local_adjustment(get_time_of_day_bin(timestamp.hour), timestamp.weekday(), lighting, density, police_km)
        risk = np.clip(base + adj, 0.02, 0.98)
        return risk, probs

    def predict(self, lat: float, lon: float, timestamp: datetime.datetime = None,
                lighting: float = None, density: float = None):
        """
        Risk for one location. lighting/density may be supplied by the client; otherwise
        they are derived from OpenStreetMap around the point.
        """
        timestamp = timestamp or datetime.datetime.now()
        source = "client"
        if lighting is None or density is None:
            l_arr, d_arr, _, source = self.location_features([(lat, lon)])
            lighting = float(l_arr[0]) if lighting is None else lighting
            density = float(d_arr[0]) if density is None else density
        police_km, station = self.police_distance_km(lat, lon)
        district, district_km = self.district_for(lat, lon)

        risk, probs = self.predict_batch(np.array([lighting]), np.array([density]), np.array([police_km]),
                                         timestamp, points=[(lat, lon)])
        score = float(risk[0])
        cat = int(category_index(score))
        probs = probs[0]
        tb = get_time_of_day_bin(timestamp.hour)
        police_txt = f"{station['name']} (~{police_km:.1f} km)" if station else "No mapped station nearby – dial 112"
        return {
            "risk_score": round(score, 3),
            "category": CATEGORIES[cat],
            "confidence": round(float(probs.max()), 3),
            # district-level model output (real NCRB data)
            "probabilities": {"low": round(float(probs[0]), 3), "medium": round(float(probs[1]), 3),
                              "high": round(float(probs[2]), 3)},
            "district": ({"name": district["district"], "state": district["state"], "category": district["category"],
                          "crimes_per_100k_women": district["rate_last"], "data_year": district["year_last"],
                          "forecast_year": self.forecast_year, "distance_km": round(district_km, 1)}
                         if district else None),
            "factors": {
                "time_window": TIME_WINDOWS[tb],
                "street_lighting": "Adequate" if lighting >= 0.6 else ("Moderate" if lighting >= 0.35 else "Poor / Insufficient"),
                "population_density": "Busy / Active" if density >= 0.5 else ("Moderate" if density >= 0.2 else "Isolated / Low Activity"),
                "district_risk": district["category"] if district else "No NCRB district data nearby",
                "nearest_police": police_txt,
                # kept for older clients
                "nearest_hotspot_proximity": police_txt,
            },
            "features": {"lighting": round(float(lighting), 3), "density": round(float(density), 3),
                         "police_distance_km": round(police_km, 2)},
            "data_source": source,
            "model_version": MODEL_VERSION,
        }

    def get_grid_hotspots(self, center_lat: float = 18.52, center_lon: float = 73.86,
                          radius_km: float = 2.5, step_km: float = 0.5):
        """Risk grid around a centre point (any city) for the heat-map overlay."""
        lat_step = step_km / 111.0
        lon_step = step_km / (111.0 * max(0.2, np.cos(np.radians(center_lat))))
        n = int(radius_km / step_km)
        cells = [(center_lat + i * lat_step, center_lon + j * lon_step)
                 for i in range(-n, n + 1) for j in range(-n, n + 1)]
        area = None if area_grid.available() else geo_service.fetch_area(
            [(center_lat, center_lon)], radius_m=int(radius_km * 1000 + 500), timeout_s=20)
        lighting, density, police_km, source = self.location_features(cells, area=area, fetch=False)
        risk, _ = self.predict_batch(lighting, density, police_km, points=cells)
        cats = category_index(risk)
        out = []
        for (lat, lon), r, c in zip(cells, risk, cats):
            out.append({"lat": round(lat, 5), "lon": round(lon, 5), "risk_score": round(float(r), 3),
                        "category": CATEGORIES[int(c)], "intensity": round(float(r), 2)})
        return out, source


_crime_predictor_instance = None


def get_crime_predictor():
    global _crime_predictor_instance
    if _crime_predictor_instance is None:
        _crime_predictor_instance = CrimeHotspotPredictor()
    return _crime_predictor_instance
