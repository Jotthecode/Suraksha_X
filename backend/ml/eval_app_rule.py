"""
Detection accuracy of the voice trigger AS THE APP USES IT, per noise level (paper Table 3 bands).

eval_detection.py scores single 1 s clips at a fixed 0.85 threshold. The app instead:
  * records 3 s windows; the server (/voice_sos) slides 1 s windows over each and keeps the best
    distress probability (server/app/services/voice.py, run here unchanged), and
  * triggers on ONE window >= CONFIDENT, or on TWO CONSECUTIVE windows >= THRESHOLD
    (mobile/src/hooks/useVoiceGuard.js) - people in distress repeat the word.

Protocol (no test data is used for any choice):
  1. Tune THRESHOLD and CONFIDENT on the VALIDATION split (synthetic val utterances, the same fixed-seed
     split as train_voice_cnn.py) mixed with the two noise recordings used in training. Objective: highest
     mean detection accuracy with a validation false-trigger rate <= 1.3% (the paper's figure).
  2. Report once on the TEST split: unseen utterances + unseen TTS voices + 95 real speakers never used in
     training, mixed with noise recordings never used in training.

An event is two consecutive 3 s windows: distress = two utterances of the same word by the same voice;
non-distress = two clips from the same source (same real speaker, or synthetic background).

Usage:  python backend/ml/eval_app_rule.py
"""

import csv
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "server"))

from ml.audio_io import _decode_wav_stdlib, decode_audio  # noqa: E402
from ml.features import SAMPLE_RATE  # noqa: E402
from sklearn.model_selection import train_test_split  # noqa: E402

from app.services.voice import get_voice_classifier  # noqa: E402
from ml.generate_voice_dataset import CLASSES, HELDOUT_VOICES  # noqa: E402  (same constants as training)

VOICE_DIR = os.path.join(HERE, "data", "voice")
REAL_DIR = os.path.join(HERE, "data", "voice_real", "background")
TEST_NOISE_DIR = os.path.join(HERE, "data", "sc_noise")
REPORTS = os.path.join(HERE, "reports")
SEED = 42
REC_SECONDS = 3.0
MAX_FP = 0.013  # paper's false-positive rate
BANDS = [
    ("Quiet environment", "> 30", (30.0, 40.0)),
    ("Office background", "20-30", (20.0, 30.0)),
    ("Street / traffic noise", "10-20", (10.0, 20.0)),
    ("Crowd / market noise", "5-10", (5.0, 10.0)),
    ("Extreme noise", "< 5", (0.0, 5.0)),
]


def rebuild_split():
    """Same split as train_voice_cnn.main(): stratified by raw utterance, seed 42, 3 held-out voices."""
    rows = list(csv.DictReader(open(os.path.join(VOICE_DIR, "metadata.csv"), encoding="utf-8")))
    cls = np.array([r["cls"] for r in rows])
    voices = np.array([r["voice"] for r in rows])
    groups = np.array([r["raw_id"] for r in rows])
    held = np.isin(voices, HELDOUT_VOICES)
    seen = np.where(~held)[0]
    uniq, first = np.unique(groups[seen], return_index=True)
    y = np.array([CLASSES.index(c) for c in cls])
    g_cls = y[seen][first]
    _, g_tmp, _, c_tmp = train_test_split(uniq, g_cls, test_size=0.25, stratify=g_cls, random_state=SEED)
    g_val, g_test = train_test_split(g_tmp, test_size=0.5, stratify=c_tmp, random_state=SEED)
    split = np.full(len(rows), "train", dtype=object)
    split[np.isin(groups, g_val) & ~held] = "val"
    split[np.isin(groups, g_test) & ~held] = "test"
    split[held] = "test"
    return rows, split


def clip_items(rows, split, which):
    items = []  # (path, is_distress, source_key)
    for r, s in zip(rows, split):
        if s == which:
            kw = r["cls"] != "background"
            items.append((os.path.join(VOICE_DIR, r["path"]), kw, f"syn:{r['voice']}:{r['cls']}"))
    return items


def record(clip, noise, snr_db, rng):
    """A 3 s recording: the utterance at a random offset, noise over the whole window at the given SNR."""
    n = int(REC_SECONDS * SAMPLE_RATE)
    clip = clip[:n]
    x = np.zeros(n, np.float32)
    off = rng.integers(0, n - clip.size + 1)
    x[off:off + clip.size] = clip
    start = rng.integers(0, max(1, len(noise) - n))
    nz = np.resize(noise[start:start + n], n)
    ps = np.mean(clip ** 2) + 1e-10
    pn = np.mean(nz ** 2) + 1e-10
    return (x + nz * np.sqrt(ps / (pn * 10 ** (snr_db / 10)))).astype(np.float32)


def posteriors(items, noises, clf, seed):
    """Best distress probability the server returns for each clip, per band: array [bands, clips]."""
    audio = [_decode_wav_stdlib(p) if p.startswith(VOICE_DIR) else decode_audio(p) for p, _, _ in items]
    rng = np.random.default_rng(seed)
    out = np.zeros((len(BANDS), len(items)))
    for b, (_, _, (lo, hi)) in enumerate(BANDS):
        for i, a in enumerate(audio):
            rec = record(a, noises[rng.integers(len(noises))], rng.uniform(lo, hi), rng)
            r = clf.classify_audio_array(rec)
            out[b, i] = r.get("posterior_probability") or 0.0  # best distress-class probability
        print(f"  {BANDS[b][0]}: done", flush=True)
    return out


def partners(items, seed):
    """For each clip, a different clip from the same source (same voice+word, or same real speaker)."""
    rng = np.random.default_rng(seed)
    by = {}
    for i, (_, _, k) in enumerate(items):
        by.setdefault(k, []).append(i)
    out = []
    for i, (_, _, k) in enumerate(items):
        pool = [j for j in by[k] if j != i] or [i]
        out.append(int(rng.choice(pool)))
    return np.array(out)


def score(P, truth, part, thr, conf, two_window=True):
    rows = []
    for b in range(P.shape[0]):
        p1, p2 = P[b], P[b][part]
        det = (np.maximum(p1, p2) >= conf) | (np.minimum(p1, p2) >= thr) if two_window else p1 >= thr
        tp, tn = np.sum(det & truth), np.sum(~det & ~truth)
        fp, fn = np.sum(det & ~truth), np.sum(~det & truth)
        rows.append({"acc": (tp + tn) / len(truth), "recall": tp / max(1, tp + fn), "fp": fp / max(1, fp + tn)})
    return rows


def main():
    clf = get_voice_classifier()
    assert clf._ensure_session(), "server voice model not found"
    rows, split = rebuild_split()

    # sanity: our test split is exactly the one the model was evaluated on
    saved = json.load(open(os.path.join(REPORTS, "voice_test_split.json"), encoding="utf-8"))
    ours = sorted(r["path"] for r, s in zip(rows, split) if s == "test")
    assert ours == sorted(saved["synthetic_test"]), "rebuilt split differs from the training run"

    val = clip_items(rows, split, "val")
    test = clip_items(rows, split, "test")
    held = {g.split(":", 1)[1] for g in saved["real_test_groups"] if g.startswith("speaker:")}
    for f in sorted(os.listdir(REAL_DIR)):
        if f.startswith("sc_") and "_nohash_" in f:
            spk = f.split("_nohash_")[0].split("_")[-1]
            if spk in held:
                test.append((os.path.join(REAL_DIR, f), False, "real:" + spk))
    train_noise = [decode_audio(os.path.join(REAL_DIR, f)) for f in sorted(os.listdir(REAL_DIR)) if f.startswith("noise_")]
    test_noise = [decode_audio(os.path.join(TEST_NOISE_DIR, f)) for f in sorted(os.listdir(TEST_NOISE_DIR))]
    print(f"val clips {len(val)} (noise: {len(train_noise)} training recordings); "
          f"test clips {len(test)} (noise: {len(test_noise)} unseen files)")

    # ---- 1. tune on validation only
    print("validation posteriors ...")
    Pv = posteriors(val, train_noise, clf, seed=1)
    tv, pv = np.array([t for _, t, _ in val]), partners(val, seed=1)
    grid = []
    for thr in np.round(np.arange(0.30, 0.96, 0.025), 3):
        for conf in np.round(np.arange(max(thr, 0.80), 1.0001, 0.01), 3):
            s = score(Pv, tv, pv, thr, conf)
            grid.append((float(np.mean([r["acc"] for r in s])), float(np.mean([r["fp"] for r in s])), thr, conf))
    ok = [g for g in grid if g[1] <= MAX_FP] or grid
    acc_v, fp_v, THR, CONF = max(ok, key=lambda g: (g[0], -g[1]))
    print(f"chosen on validation: threshold {THR}, confident {CONF} (val acc {acc_v:.4f}, val FP {fp_v:.4f})")

    # ---- 2. test once
    print("test posteriors ...")
    Pt = posteriors(test, test_noise, clf, seed=2)
    tt, pt = np.array([t for _, t, _ in test]), partners(test, seed=2)
    src = np.array([k.split(":")[0] for _, _, k in test])
    base = score(Pt, tt, pt, 0.85, 1.01, two_window=False)       # one 3 s window at 0.85
    cur = score(Pt, tt, pt, 0.85, 0.95)                          # app rule with current constants
    new = score(Pt, tt, pt, THR, CONF)                           # app rule with tuned constants
    real = (src == "real")
    real_fp = []
    for b in range(len(BANDS)):
        p1, p2 = Pt[b][real], Pt[b][pt][real]
        real_fp.append(float(np.mean((np.maximum(p1, p2) >= CONF) | (np.minimum(p1, p2) >= THR))))

    bands = []
    for b, (name, snr, _) in enumerate(BANDS):
        bands.append({"condition": name, "snr_db": snr,
                      "single_window_085": base[b], "app_rule_current": cur[b], "app_rule_tuned": new[b],
                      "app_rule_tuned_fp_real_speech": real_fp[b]})
        print(f"{name:24s} {snr:>6s}  single {base[b]['acc']:.4f}  app(0.85/0.95) {cur[b]['acc']:.4f}  "
              f"app(tuned) {new[b]['acc']:.4f}  recall {new[b]['recall']:.4f}  FP {new[b]['fp']:.4f}")
    mean = lambda rs, k: float(np.mean([r[k] for r in rs]))  # noqa: E731
    out = {"protocol": __doc__.strip().split("\n\n")[1:3],
           "n_val_clips": len(val), "n_test_clips": len(test), "n_test_distress": int(tt.sum()),
           "real_test_speakers": len(held), "tuned_threshold": THR, "tuned_confident": CONF,
           "val_accuracy": acc_v, "val_false_trigger": fp_v, "bands": bands,
           "overall": {k: {"accuracy": mean(v, "acc"), "recall": mean(v, "recall"), "false_trigger": mean(v, "fp")}
                       for k, v in [("single_window_085", base), ("app_rule_current", cur), ("app_rule_tuned", new)]}}
    # Upper bound only: best constants chosen ON THE TEST SET (not a valid result; shows what tuning could ever give)
    best = max(((float(np.mean([r["acc"] for r in score(Pt, tt, pt, t, c)])), t, c)
                for t in np.round(np.arange(0.05, 0.96, 0.025), 3)
                for c in np.round(np.arange(max(t, 0.5), 1.0001, 0.01), 3)))
    single_best = max((float(np.mean([r["acc"] for r in score(Pt, tt, pt, t, 1.01, two_window=False)])), t)
                      for t in np.round(np.arange(0.05, 0.99, 0.01), 3))
    out["test_oracle_upper_bound"] = {"app_rule": {"accuracy": best[0], "threshold": best[1], "confident": best[2]},
                                      "single_window": {"accuracy": single_best[0], "threshold": single_best[1]}}
    print("oracle upper bound (tuned on test, NOT a result):", out["test_oracle_upper_bound"])
    np.savez(os.path.join(REPORTS, "voice_app_rule_scores.npz"), Pv=Pv, Pt=Pt, tv=tv, tt=tt, pv=pv, pt=pt)
    json.dump(out, open(os.path.join(REPORTS, "voice_app_rule_by_noise.json"), "w"), indent=1)
    print("overall:", json.dumps(out["overall"], indent=1))


if __name__ == "__main__":
    main()
