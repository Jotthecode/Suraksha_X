"""
Compare the old voice model, the current one, and an ensemble (average of their probabilities) on the
SAME held-out test data, with the same protocols as train_voice_cnn.py (10-way) and eval_detection.py
(paper-style detection by noise level, same seed so every model hears identical noisy clips).

Usage:  python backend/ml/eval_ensemble.py
"""

import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import onnxruntime as ort  # noqa: E402
from sklearn.metrics import f1_score  # noqa: E402

from ml import eval_detection as E  # noqa: E402
from ml.audio_io import _decode_wav_stdlib, decode_audio  # noqa: E402
from ml.features import fix_length, mfcc  # noqa: E402

COMPARE = os.path.join(HERE, "data", "compare")
THRESHOLD = 0.85
WORDS = ["help", "save_me", "bachao", "madad_karo", "emergency"]


def session(name):
    return ort.InferenceSession(os.path.join(COMPARE, name, "voice_cnn.onnx"), providers=["CPUExecutionProvider"])


def probs(sess, X):
    lg = np.concatenate([sess.run(["logits"], {"mfcc": X[i:i + 512]})[0] for i in range(0, len(X), 512)])
    p = np.exp(lg - lg.max(1, keepdims=True))
    return p / p.sum(1, keepdims=True)


def main():
    classes = json.load(open(os.path.join(COMPARE, "current", "voice_cnn_labels.json"), encoding="utf-8"))["classes"]
    bg = classes.index("background")
    old, cur = session("old"), session("current")
    models = {"old": lambda X: probs(old, X), "current": lambda X: probs(cur, X),
              "ensemble": lambda X: 0.5 * probs(old, X) + 0.5 * probs(cur, X)}

    split = json.load(open(os.path.join(E.REPORTS, "voice_test_split.json"), encoding="utf-8"))
    syn = [(rel, rel.replace("\\", "/").split("/")[0]) for rel in split["synthetic_test"]]
    Xs = np.stack([mfcc(fix_length(_decode_wav_stdlib(os.path.join(E.VOICE_DIR, r))))[None] for r, _ in syn]).astype(np.float32)
    ys = np.array([classes.index(c) for _, c in syn])
    held = {g.split(":", 1)[1] for g in split["real_test_groups"] if g.startswith("speaker:")}
    real = [f for f in sorted(os.listdir(E.REAL_DIR))
            if f.startswith("sc_") and "_nohash_" in f and f.split("_nohash_")[0].split("_")[-1] in held]
    Xr = np.stack([mfcc(fix_length(decode_audio(os.path.join(E.REAL_DIR, f))))[None] for f in real]).astype(np.float32)

    out = {}
    for name, f in models.items():
        P = f(Xs)
        pred = P.argmax(1)
        per = f1_score(ys, pred, labels=range(len(classes)), average=None)
        Pr = f(Xr)
        out[name] = {
            "accuracy_10way": float((pred == ys).mean()),
            "macro_f1": float(per.mean()),
            "f1": {w: float(per[classes.index(w)]) for w in WORDS},
            "recall": {w: float(((pred == ys) & (ys == classes.index(w))).sum() / (ys == classes.index(w)).sum()) for w in WORDS},
            "false_trigger_real_speech": float((np.delete(Pr, bg, 1).max(1) >= THRESHOLD).mean()),
        }

    # paper-style detection by noise (identical noisy clips for every model)
    clips = [(fix_length(_decode_wav_stdlib(os.path.join(E.VOICE_DIR, r))), c != "background") for r, c in syn]
    clips += [(fix_length(decode_audio(os.path.join(E.REAL_DIR, f))), False) for f in real]
    noises = [decode_audio(os.path.join(E.NOISE_DIR, f)) for f in sorted(os.listdir(E.NOISE_DIR))]
    truth = np.array([t for _, t in clips])
    rng = np.random.default_rng(7)
    for _, _, (lo, hi) in E.BANDS:
        X = np.stack([mfcc(E.mix(a, noises[rng.integers(len(noises))], rng.uniform(lo, hi), rng).astype(np.float32))[None]
                      for a, _ in clips]).astype(np.float32)
        for name, f in models.items():
            det = np.delete(f(X), bg, 1).max(1) >= THRESHOLD
            d = out[name].setdefault("detection", [])
            d.append({"acc": float((det == truth).mean()), "recall": float(det[truth].mean()),
                      "false_trigger": float(det[~truth].mean())})
    for name in models:
        d = out[name]["detection"]
        out[name]["detection_overall"] = float(np.mean([b["acc"] for b in d]))
        out[name]["false_trigger_overall"] = float(np.mean([b["false_trigger"] for b in d]))
    json.dump(out, open(os.path.join(E.REPORTS, "voice_ensemble_comparison.json"), "w"), indent=1)

    print(f"{'':28s}" + "".join(f"{n:>11s}" for n in models))
    rows = [("10-way accuracy", "accuracy_10way"), ("macro F1", "macro_f1")]
    for label, k in rows:
        print(f"{label:28s}" + "".join(f"{out[n][k]:11.3f}" for n in models))
    for w in WORDS:
        print(f"{'F1 ' + w:28s}" + "".join(f"{out[n]['f1'][w]:11.3f}" for n in models))
        print(f"{'  recall ' + w:28s}" + "".join(f"{out[n]['recall'][w]:11.3f}" for n in models))
    print(f"{'false trigger, real speech':28s}" + "".join(f"{out[n]['false_trigger_real_speech']:11.3f}" for n in models))
    for b, (label, snr, _) in enumerate(E.BANDS):
        print(f"{'detect ' + snr + ' dB':28s}" + "".join(f"{out[n]['detection'][b]['acc']:11.3f}" for n in models))
    print(f"{'detection overall':28s}" + "".join(f"{out[n]['detection_overall']:11.3f}" for n in models))
    print(f"{'false triggers overall':28s}" + "".join(f"{out[n]['false_trigger_overall']:11.3f}" for n in models))


if __name__ == "__main__":
    main()
