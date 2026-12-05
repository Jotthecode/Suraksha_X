"""
Crime-risk Random Forest trained on REAL data: NCRB district-wise crimes against women
(2001-2012, 2015, 2019, 2020) joined with Census 2011 district factors.
Source: Mendeley Data DOI 10.17632/whrdh8c5zb.1 (CC BY 4.0), files in backend/ml/ncrb_data/.

Task (forecasting, no leakage): for district d and year t, predict the risk class of the
crimes-against-women rate per 100,000 women in year t using ONLY data from earlier years
(previous reported years' rates and category mix) plus static Census 2011 factors.

  classes   Low / Medium / High = terciles of the rate over the TRAINING target years
  train     target years 2002-2015
  test      target years 2019 and 2020 (never seen in training)

Writes:
  backend/models/crime_ncrb_rf.joblib      the model (refit on all years)
  server/data/district_risk.json           current risk per district (forecast from 2020 data)
  backend/ml/reports/crime_ncrb_metrics.json, crime_ncrb_report.md

Usage:  python backend/ml/train_crime_ncrb.py [--skip-geocode]
"""

import argparse
import datetime
import difflib
import json
import os
import re
import time

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (accuracy_score, classification_report, confusion_matrix, f1_score,
                             roc_auc_score)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DATA = os.path.join(HERE, "ncrb_data")
REPORTS = os.path.join(HERE, "reports")
MODEL_OUT = os.path.join(ROOT, "backend", "models", "crime_ncrb_rf.joblib")  # the server only needs district_risk.json
DISTRICTS_OUT = os.path.join(ROOT, "server", "data", "district_risk.json")
GEOCODE_CACHE = os.path.join(DATA, "district_centroids.json")

CLASSES = ["Low Risk", "Medium Risk", "High Risk"]
# Same hyper-parameters as the previous model; fixed before looking at any result
RF_PARAMS = dict(n_estimators=100, max_depth=12, min_samples_split=4, random_state=42,
                 class_weight="balanced", n_jobs=-1)
TRAIN_YEARS = range(2002, 2016)
TEST_YEARS = (2019, 2020)
VAL_FIT_YEARS = range(2002, 2013)  # model selection: fit on these targets...
VAL_YEAR = 2015                    # ...and pick the variant with the best weighted F1 here

# Crimes specifically against women in the NCRB file
WOMEN_COLS = {
    "rape": "RAPE",
    "kidnap": "KIDNAPPING AND ABDUCTION OF WOMEN AND GIRLS",
    "dowry": "DOWRY DEATHS",
    "assault": "ASSAULT ON WOMEN WITH INTENT TO OUTRAGE HER MODESTY",
    "insult": "INSULT TO MODESTY OF WOMEN",
    "cruelty": "CRUELTY BY HUSBAND OR HIS RELATIVES",
    "importation": "IMPORTATION OF GIRLS FROM FOREIGN COUNTRIES",
}
# Rows that are police units, not districts
NON_DISTRICT = re.compile(r"TOTAL|RAILWAY|RLY|\bCID\b|CBCID|\bGRP\b|G\.R\.P|CRIME BRANCH|\bSTF\b|\bEOW\b|\bCB\b|CYBER|"
                          r"K\.RAILWAYS|W\.RLY|ECONOMIC OFFENCES|SPECIAL CELL|STATE INVESTIGATION", re.I)

STATE_ALIASES = {
    "A&NISLANDS": "ANDAMANNICOBARISLANDS", "ANDAMAN": "ANDAMANNICOBARISLANDS",
    "ANDAMANNICOBARISLANDS": "ANDAMANNICOBARISLANDS", "CHATTISGARH": "CHHATTISGARH",
    "DELHIUT": "DELHI", "NCTOFDELHI": "DELHI", "ORISSA": "ODISHA", "PONDICHERRY": "PUDUCHERRY",
    "JAMMUKASHMIR": "JAMMUKASHMIR", "DNHAVELI": "DADRANAGARHAVELI", "UTTARANCHAL": "UTTARAKHAND",
    "ANISLANDS": "ANDAMANNICOBARISLANDS", "AANDNISLANDS": "ANDAMANNICOBARISLANDS",
    "DAMAN": "DAMANDIU", "DIU": "DAMANDIU", "MANIPUREXCLSUBDIVISIONS": "MANIPUR",
    # Telangana was part of Andhra Pradesh in Census 2011
    "TELANGANA": "ANDHRAPRADESH",
}


def norm(s):
    s = re.sub(r"[^A-Z]", "", str(s).upper().replace("&", ""))
    return STATE_ALIASES.get(s, s)


# Police-unit suffixes: "Pune Commr." + "Pune Rural" are both Pune district
UNIT_WORDS = re.compile(r"\b(COMMR|COMMISSIONERATE|COMMISSIONARATE|COMMISIONERATE|CITY|RURAL|URBAN|DISTRICT|DIST|"
                        r"POLICE|PS)\b\.?", re.I)
# Official renames after Census 2011 (NCRB uses new names, the census old ones)
RENAMES = {
    "BENGALURU": "BANGALORE", "MYSURU": "MYSORE", "BELAGAVI": "BELGAUM", "KALABURAGI": "GULBARGA",
    "VIJAYAPURA": "BIJAPUR", "SHIVAMOGGA": "SHIMOGA", "TUMAKURU": "TUMKUR", "BALLARI": "BELLARY",
    "GURUGRAM": "GURGAON", "PRAYAGRAJ": "ALLAHABAD", "AYODHYA": "FAIZABAD", "NUH": "MEWAT",
    "MANGALURU": "DAKSHINAKANNADA", "HUBBALLIDHARWAD": "DHARWAD",
}


def district_key(raw):
    s = norm(UNIT_WORDS.sub(" ", str(raw)))
    return RENAMES.get(s, s)


def word_key(s):
    """Word-order-free key: 'Kameng East' and 'East Kameng' -> 'EASTKAMENG'."""
    return "".join(sorted(re.findall(r"[A-Z]+", str(s).upper())))


def num(series):
    return pd.to_numeric(series.astype(str).str.replace(",", "").str.strip(), errors="coerce")


# ------------------------------------------------------------------ load
def load_crime():
    d = pd.read_csv(os.path.join(DATA, "women-crime-india.csv"))
    d = d[pd.to_numeric(d["YEAR"], errors="coerce").notna()].dropna(subset=["DISTRICT", "STATE/UT"]).copy()
    d["YEAR"] = d["YEAR"].astype(int)
    d = d[~d["DISTRICT"].astype(str).str.contains(NON_DISTRICT)]
    d["state_key"] = d["STATE/UT"].map(norm)
    d["district_key"] = d["DISTRICT"].map(district_key)
    d = d[d["district_key"] != ""]
    for k, col in WOMEN_COLS.items():
        d[k] = num(d[col]).fillna(0).clip(lower=0)
    d["women_total"] = d[list(WOMEN_COLS)].sum(axis=1)
    # Same district reported twice in a year (split units): sum them
    agg = {k: "sum" for k in list(WOMEN_COLS) + ["women_total"]}
    agg.update({"STATE/UT": "first", "DISTRICT": "first"})
    return d.groupby(["state_key", "district_key", "YEAR"], as_index=False).agg(agg)


def load_census():
    c = pd.read_csv(os.path.join(DATA, "census-india.csv"))
    m = c["District"].astype(str).str.extract(r"District\s+(.+?)\s*\(\d+\),\s*(.+?)\s*\(\d+\)")
    c["district_key"] = m[0].map(norm)
    c["district_words"] = m[0].map(word_key)
    c["state_key"] = m[1].map(norm)
    cols = list(c.columns)
    out = pd.DataFrame({
        "state_key": c["state_key"], "district_key": c["district_key"], "district_words": c["district_words"],
        "pop": num(c["person"]), "female": num(c["Female"]), "male": num(c["Male"]),
        "growth": num(c["growthinpopulation"]),
        "urban": num(c.iloc[:, cols.index("urban")]),
        "female_lit": num(c["Flit_Rate"]), "male_lit": num(c["Mlit_Rate"]),
        "workers": num(c["Totalworkers"]),
    })
    out = out.dropna(subset=["district_key", "female"])
    out["sex_ratio"] = out["female"] / out["male"] * 1000
    out["urban_share"] = (out["urban"] / out["pop"]).clip(0, 1)
    out["worker_share"] = (out["workers"] / out["pop"]).clip(0, 1)
    out["lit_gap"] = out["male_lit"] - out["female_lit"]
    out["log_pop"] = np.log10(out["pop"].clip(lower=1))
    return out.drop_duplicates(["state_key", "district_key"])


def match_census(crime, census):
    """Map each NCRB (state, district) to a Census 2011 district by name, same state first."""
    by_state = {s: g["district_key"].tolist() for s, g in census.groupby("state_key")}
    words_by_state = {s: g["district_words"].tolist() for s, g in census.groupby("state_key")}
    all_keys = census["district_key"].tolist()
    mapping = {}
    pairs = crime[["state_key", "district_key", "DISTRICT"]].drop_duplicates(["state_key", "district_key"])
    for s, dkey, raw in pairs.itertuples(index=False):
        raw = UNIT_WORDS.sub(" ", str(raw))
        row = None
        cand = difflib.get_close_matches(dkey, by_state.get(s, []), n=1, cutoff=0.8)
        if cand:
            row = census[(census["state_key"] == s) & (census["district_key"] == cand[0])].iloc[0]
        else:
            wcand = difflib.get_close_matches(word_key(raw), words_by_state.get(s, []), n=1, cutoff=0.85)
            if wcand:
                row = census[(census["state_key"] == s) & (census["district_words"] == wcand[0])].iloc[0]
            else:
                cand = difflib.get_close_matches(dkey, all_keys, n=1, cutoff=0.9)
                if cand:
                    row = census[census["district_key"] == cand[0]].iloc[0]
        if row is not None:
            mapping[(s, dkey)] = row
    return mapping


def merge_by_census(crime, cmap):
    """Sum every NCRB unit that maps to the same Census district (e.g. a city commissionerate and the
    rural police of one district), so rates use the matching population. Unmatched units are dropped."""
    key_of = {k: (row["state_key"], row["district_key"]) for k, row in cmap.items()}
    rows = crime[[(s, d) in key_of for s, d in zip(crime["state_key"], crime["district_key"])]].copy()
    ck = [key_of[(s, d)] for s, d in zip(rows["state_key"], rows["district_key"])]
    rows["state_key"] = [c[0] for c in ck]
    rows["district_key"] = [c[1] for c in ck]
    agg = {k: "sum" for k in list(WOMEN_COLS) + ["women_total"]}
    agg.update({"STATE/UT": "first", "DISTRICT": "first"})
    merged = rows.groupby(["state_key", "district_key", "YEAR"], as_index=False).agg(agg)
    by_census = {key_of[k]: row for k, row in cmap.items()}
    return merged, by_census


# ------------------------------------------------------------------ features
CENSUS_FEATS = ["female_lit", "male_lit", "lit_gap", "sex_ratio", "urban_share", "worker_share", "growth", "log_pop"]
HIST_FEATS = ["rate_prev", "rate_prev2", "rate_hist_mean", "rate_trend", "years_since_prev",
              "share_rape", "share_kidnap", "share_dowry", "share_assault", "share_cruelty"]
FEATURES = HIST_FEATS + CENSUS_FEATS

# Random Forest variants compared on the validation year (fixed list, decided up front)
CANDIDATES = {
    "rf_default": (RF_PARAMS, FEATURES),
    "rf_large": (dict(n_estimators=400, max_depth=None, min_samples_leaf=3, random_state=42,
                      class_weight="balanced", n_jobs=-1), FEATURES),
    "rf_history_only": (RF_PARAMS, HIST_FEATS),
}


def build_rows(crime, census_map):
    rows = []
    for (s, dkey), g in crime.groupby(["state_key", "district_key"]):
        c = census_map.get((s, dkey))
        if c is None or not c["female"] or c["female"] <= 0:
            continue
        g = g.sort_values("YEAR")
        rate = (g["women_total"] / c["female"] * 1e5).to_numpy()
        years = g["YEAR"].to_numpy()
        tot = g["women_total"].to_numpy().clip(min=1)
        for i in range(1, len(g) + 1):  # i == len(g): forecast row for the next year
            target_year = years[i] if i < len(g) else years[-1] + 1
            prev = slice(0, i)
            r_prev = rate[i - 1]
            r_prev2 = rate[i - 2] if i >= 2 else r_prev
            feat = {
                "state_key": s, "district_key": dkey, "state": g["STATE/UT"].iloc[-1].strip(),
                "district": re.sub(r"\s+", " ", UNIT_WORDS.sub(" ", str(g["DISTRICT"].iloc[-1]))).strip(" .").title(),
                "year": int(target_year),
                "rate_prev": r_prev, "rate_prev2": r_prev2, "rate_hist_mean": float(np.mean(rate[prev])),
                "rate_trend": (r_prev - r_prev2) / max(1, years[i - 1] - (years[i - 2] if i >= 2 else years[i - 1] - 1)),
                "years_since_prev": int(target_year - years[i - 1]),
            }
            for k in ("rape", "kidnap", "dowry", "assault", "cruelty"):
                feat[f"share_{k}"] = g[k].iloc[i - 1] / tot[i - 1]
            for k in CENSUS_FEATS:
                feat[k] = float(c[k]) if pd.notna(c[k]) else np.nan
            feat["target_rate"] = rate[i] if i < len(g) else np.nan
            rows.append(feat)
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ geocoding (district centroids)
def geocode_districts(df):
    """Approximate centroid per district via OpenStreetMap Nominatim (1 req/s, cached)."""
    import requests
    try:  # use the OS certificate store (needed behind TLS-inspecting proxies)
        import truststore
        truststore.inject_into_ssl()
    except Exception:
        pass
    cache = json.load(open(GEOCODE_CACHE, encoding="utf-8")) if os.path.exists(GEOCODE_CACHE) else {}
    s = requests.Session()
    s.headers["User-Agent"] = "SurakshaX/3.0 (district risk table build)"
    todo = [(r.state, r.district, f"{r.state_key}|{r.district_key}") for r in df.itertuples()]
    for state, district, key in todo:
        if key in cache:
            continue
        hit = None
        for q in (f"{district} district, {state}, India", f"{district}, {state}, India"):
            try:
                res = s.get("https://nominatim.openstreetmap.org/search",
                            params={"q": q, "format": "jsonv2", "countrycodes": "in", "limit": 1}, timeout=20).json()
            except Exception as e:
                print(f"  geocode failed for {q!r}: {type(e).__name__}")
                res = []
            time.sleep(1.1)
            if res:
                hit = [float(res[0]["lat"]), float(res[0]["lon"])]
                break
        cache[key] = hit
        if len(cache) % 25 == 0:
            json.dump(cache, open(GEOCODE_CACHE, "w", encoding="utf-8"))
            print(f"  geocoded {len(cache)}/{len(todo)}")
    json.dump(cache, open(GEOCODE_CACHE, "w", encoding="utf-8"))
    return cache


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-geocode", action="store_true")
    args = ap.parse_args()

    crime = load_crime()
    census = load_census()
    cmap = match_census(crime, census)
    n_ncrb = crime[["state_key", "district_key"]].drop_duplicates().shape[0]
    crime, cmap = merge_by_census(crime, cmap)
    df = build_rows(crime, cmap)
    print(f"NCRB district series: {n_ncrb}, matched to Census 2011: {len(cmap)} census districts")

    labelled = df[df["target_rate"].notna()]

    # 1) Model selection on a validation year only: train on targets 2002-2012, validate on 2015.
    #    The test years (2019, 2020) are not touched until the chosen variant is final.
    fit_part = labelled[labelled["year"].isin(VAL_FIT_YEARS)]
    val_part = labelled[labelled["year"] == VAL_YEAR]
    vcuts = np.quantile(fit_part["target_rate"], [1 / 3, 2 / 3])
    selection = {}
    for name, (params, feats) in CANDIDATES.items():
        m = RandomForestClassifier(**params).fit(fit_part[feats].fillna(-1).to_numpy(),
                                                 np.digitize(fit_part["target_rate"], vcuts))
        vp = m.predict(val_part[feats].fillna(-1).to_numpy())
        selection[name] = float(f1_score(np.digitize(val_part["target_rate"], vcuts), vp, average="weighted"))
    chosen = max(selection, key=selection.get)
    params, feats = CANDIDATES[chosen]
    print("validation weighted F1 (2015):", {k: round(v, 4) for k, v in selection.items()}, "-> chosen:", chosen)

    # 2) Final evaluation of the chosen variant: train 2002-2015, test 2019-2020 (once)
    train = labelled[labelled["year"].isin(TRAIN_YEARS)]
    test = labelled[labelled["year"].isin(TEST_YEARS)]
    cuts = np.quantile(train["target_rate"], [1 / 3, 2 / 3])
    lab = lambda r: np.digitize(r, cuts)  # 0 Low, 1 Medium, 2 High

    Xtr, ytr = train[feats].fillna(-1).to_numpy(), lab(train["target_rate"].to_numpy())
    Xte, yte = test[feats].fillna(-1).to_numpy(), lab(test["target_rate"].to_numpy())

    rf = RandomForestClassifier(**params).fit(Xtr, ytr)
    proba = rf.predict_proba(Xte)
    pred = proba.argmax(1)

    # Honest baseline: "same class as last reported year"
    base_pred = lab(test["rate_prev"].to_numpy())

    rep = classification_report(yte, pred, target_names=CLASSES, output_dict=True, zero_division=0)
    metrics = {
        "generated": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "data": "NCRB district-wise crimes against women + Census 2011 (Mendeley DOI 10.17632/whrdh8c5zb.1, CC BY 4.0)",
        "task": "forecast next reported year's risk class (rate per 100k women) from earlier years + census",
        "class_cutoffs_rate_per_100k_women": [round(float(x), 2) for x in cuts],
        "districts_matched": len(cmap), "ncrb_district_series": n_ncrb,
        "train": {"years": f"{min(TRAIN_YEARS)}-{max(TRAIN_YEARS)}", "n": int(len(ytr)),
                  "class_counts": np.bincount(ytr, minlength=3).tolist()},
        "test": {"years": list(TEST_YEARS), "n": int(len(yte)), "class_counts": np.bincount(yte, minlength=3).tolist()},
        "model_selection": {"validation_year": VAL_YEAR, "weighted_f1_by_variant": selection, "chosen": chosen},
        "rf_params": {k: v for k, v in params.items() if k != "n_jobs"},
        "features": feats,
        "accuracy": float(accuracy_score(yte, pred)),
        "weighted_f1": float(f1_score(yte, pred, average="weighted")),
        "macro_f1": float(f1_score(yte, pred, average="macro")),
        "macro_auc_ovr": float(roc_auc_score(yte, proba, multi_class="ovr", average="macro")),
        "per_class": {c: {k: float(rep[c][k]) for k in ("precision", "recall", "f1-score", "support")} for c in CLASSES},
        "confusion_matrix": confusion_matrix(yte, pred, labels=[0, 1, 2]).tolist(),
        "baseline_last_year_class": {"accuracy": float(accuracy_score(yte, base_pred)),
                                     "weighted_f1": float(f1_score(yte, base_pred, average="weighted"))},
        "per_year": {int(y): float(accuracy_score(yte[test["year"].to_numpy() == y], pred[test["year"].to_numpy() == y]))
                     for y in TEST_YEARS},
        "feature_importances": dict(sorted(zip(feats, map(float, rf.feature_importances_)), key=lambda kv: -kv[1])),
    }
    print(json.dumps({k: metrics[k] for k in ("accuracy", "weighted_f1", "macro_f1", "macro_auc_ovr")}, indent=1))
    print("baseline (last year's class):", metrics["baseline_last_year_class"])

    # Deployed model: refit on every labelled year, then forecast the current risk per district
    Xall = labelled[feats].fillna(-1).to_numpy()
    final = RandomForestClassifier(**params).fit(Xall, lab(labelled["target_rate"].to_numpy()))
    final.set_params(n_jobs=1)
    os.makedirs(os.path.dirname(MODEL_OUT), exist_ok=True)
    joblib.dump({"model": final, "features": feats, "classes": CLASSES, "cutoffs": cuts.tolist()}, MODEL_OUT, compress=3)

    latest = df[df["target_rate"].isna()].copy()  # forecast rows (year after each district's last report)
    latest = latest[latest["year"] == latest["year"].max()]
    p = final.predict_proba(latest[feats].fillna(-1).to_numpy())
    centroids = {} if args.skip_geocode else geocode_districts(latest)
    out = []
    for r, pr in zip(latest.itertuples(), p):
        c = centroids.get(f"{r.state_key}|{r.district_key}")
        out.append({"state": r.state, "district": r.district, "lat": c[0] if c else None, "lon": c[1] if c else None,
                    "probs": [round(float(x), 4) for x in pr], "category": CLASSES[int(pr.argmax())],
                    "rate_last": round(float(r.rate_prev), 2), "year_last": int(r.year - r.years_since_prev)})
    json.dump({"source": metrics["data"], "forecast_year": int(latest["year"].max()), "cutoffs": metrics["class_cutoffs_rate_per_100k_women"],
               "districts": out}, open(DISTRICTS_OUT, "w", encoding="utf-8"), indent=0)
    print(f"wrote {MODEL_OUT} and {DISTRICTS_OUT} ({len(out)} districts, {sum(1 for o in out if o['lat'])} located)")

    os.makedirs(REPORTS, exist_ok=True)
    json.dump(metrics, open(os.path.join(REPORTS, "crime_ncrb_metrics.json"), "w"), indent=1)
    write_report(metrics)


def write_report(m):
    pc = m["per_class"]
    cm = m["confusion_matrix"]
    lines = [
        "# Crime-risk Random Forest on real NCRB data - Evaluation Report", "",
        f"Generated: {m['generated']}", "",
        f"Data: {m['data']}.", "",
        f"Task: {m['task']}. Train target years {m['train']['years']} (n={m['train']['n']}); "
        f"test target years {m['test']['years']} (n={m['test']['n']}, never seen in training).", "",
        f"Risk classes: terciles of the training rate, cut-offs {m['class_cutoffs_rate_per_100k_women']} crimes per 100,000 women.", "",
        "| metric | value |", "|---|---|",
        f"| accuracy | {m['accuracy']:.4f} |", f"| weighted F1 | {m['weighted_f1']:.4f} |",
        f"| macro F1 | {m['macro_f1']:.4f} |", f"| macro AUC-ROC (OvR) | {m['macro_auc_ovr']:.4f} |",
        f"| baseline: last year's class (accuracy / weighted F1) | {m['baseline_last_year_class']['accuracy']:.4f} / "
        f"{m['baseline_last_year_class']['weighted_f1']:.4f} |", "",
        "| class | precision | recall | F1 | support |", "|---|---|---|---|---|",
    ]
    for c in CLASSES:
        lines.append(f"| {c} | {pc[c]['precision']:.3f} | {pc[c]['recall']:.3f} | {pc[c]['f1-score']:.3f} | {int(pc[c]['support'])} |")
    lines += ["", "Confusion matrix (rows true, cols predicted: Low, Medium, High):", "```"]
    for c, row in zip(CLASSES, cm):
        lines.append(f"{c:>12} " + " ".join(f"{v:5d}" for v in row))
    lines += ["```", "", "Feature importances:", ""]
    lines += [f"- {k}: {v:.3f}" for k, v in m["feature_importances"].items()]
    open(os.path.join(REPORTS, "crime_ncrb_report.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
