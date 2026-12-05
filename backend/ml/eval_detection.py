"""
Paper-style evaluation of the voice model: distress DETECTION accuracy per noise level.

The IJRASET paper (Table 3) reports "keyword detection accuracy" per ambient-noise band. This script
measures the same thing for our model, on held-out data only:

  distress clips      synthetic keyword clips from the test split (unseen utterances + unseen TTS voices)
  non-distress clips  synthetic background test clips + real recordings of Google Speech Commands
                      speakers held out from training (they never appear in the training set)
  noise               real recordings NOT used in training (running tap, cat miaowing) and white/pink noise,
                      mixed at a random SNR inside each band

A clip counts as detected when the max non-background softmax probability >= 0.85 (the app's threshold).
Detection accuracy = (correctly detected distress + correctly ignored non-distress) / all clips.

Usage:  python backend/ml/eval_detection.py [--model path/to/voice_cnn.onnx] [--out name]
"""

import argparse
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)

from ml.audio_io import _decode_wav_stdlib, decode_audio  # noqa: E402
from ml.features import SAMPLE_RATE, fix_length, mfcc  # noqa: E402

VOICE_DIR = os.path.join(HERE, "data", "voice")
REAL_DIR = os.path.join(HERE, "data", "voice_real", "background")
NOISE_DIR = os.path.join(HERE, "data", "sc_noise")
REPORTS = os.path.join(HERE, "reports")
THRESHOLD = 0.85

# Same bands as the paper's Table 3; SNR drawn uniformly inside each band
BANDS = [
    ("Quiet environment", "> 30", (30.0, 40.0)),
    ("Office background", "20-30", (20.0, 30.0)),
    ("Street / traffic noise", "10-20", (10.0, 20.0)),
    ("Crowd / market noise", "5-10", (5.0, 10.0)),
    ("Extreme noise", "< 5", (0.0, 5.0)),
]


def mix(clean, noise, snr_db, rng):
    start = rng.integers(0, max(1, len(noise) - len(clean)))
    n = noise[start:start + len(clean)]
    if len(n) < len(clean):
        n = np.resize(n, len(clean))
    ps = np.mean(clean ** 2) + 1e-10
    pn = np.mean(n ** 2) + 1e-10
    return clean + n * np.sqrt(ps / (pn * 10 ** (snr_db / 10)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=os.path.join(BACKEND, "models", "voice_cnn.onnx"))
    ap.add_argument("--labels", default=None)
    ap.add_argument("--out", default="voice_detection_by_noise")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    import onnxruntime as ort
    labels_path = args.labels or os.path.join(os.path.dirname(args.model), "voice_cnn_labels.json")
    classes = json.load(open(labels_path, encoding="utf-8"))["classes"]
    bg = classes.index("background")
    sess = ort.InferenceSession(args.model, providers=["CPUExecutionProvider"])

    split = json.load(open(os.path.join(REPORTS, "voice_test_split.json"), encoding="utf-8"))
    clips = []  # (audio, is_distress, source)
    for rel in split["synthetic_test"]:
        cls = rel.replace("\\", "/").split("/")[0]
        clips.append((fix_length(_decode_wav_stdlib(os.path.join(VOICE_DIR, rel))), cls != "background",
                      "synthetic_keyword" if cls != "background" else "synthetic_background"))
    held_speakers = {g.split(":", 1)[1] for g in split["real_test_groups"] if g.startswith("speaker:")}
    for f in sorted(os.listdir(REAL_DIR)):
        if f.startswith("sc_") and "_nohash_" in f and f.split("_nohash_")[0].split("_")[-1] in held_speakers:
            clips.append((fix_length(decode_audio(os.path.join(REAL_DIR, f))), False, "real_speech"))
    noises = [decode_audio(os.path.join(NOISE_DIR, f)) for f in sorted(os.listdir(NOISE_DIR))]

    n_pos = sum(c[1] for c in clips)
    print(f"test clips: {len(clips)} ({n_pos} distress, {len(clips) - n_pos} non-distress, "
          f"{sum(c[2] == 'real_speech' for c in clips)} real held-out speech from {len(held_speakers)} speakers)")

    rng = np.random.default_rng(args.seed)
    rows = []
    for name, snr_label, (lo, hi) in BANDS:
        X, truth, src = [], [], []
        for audio, is_kw, source in clips:
            noise = noises[rng.integers(len(noises))]
            X.append(mfcc(mix(audio, noise, rng.uniform(lo, hi), rng).astype(np.float32))[None])
            truth.append(is_kw)
            src.append(source)
        X = np.stack(X).astype(np.float32)
        logits = np.concatenate([sess.run(["logits"], {"mfcc": X[i:i + 512]})[0] for i in range(0, len(X), 512)])
        p = np.exp(logits - logits.max(1, keepdims=True))
        p /= p.sum(1, keepdims=True)
        detected = np.delete(p, bg, axis=1).max(1) >= THRESHOLD
        truth = np.array(truth)
        src = np.array(src)
        tp, tn = int(np.sum(detected & truth)), int(np.sum(~detected & ~truth))
        fp, fn = int(np.sum(detected & ~truth)), int(np.sum(~detected & truth))
        rows.append({
            "condition": name, "snr_db": snr_label, "n": len(truth),
            "detection_accuracy": (tp + tn) / len(truth),
            "distress_recall": tp / max(1, tp + fn),
            "false_trigger_rate": fp / max(1, fp + tn),
            "false_trigger_rate_real_speech": float(np.mean(detected[src == "real_speech"])) if (src == "real_speech").any() else None,
            "tp": tp, "tn": tn, "fp": fp, "fn": fn,
        })
        r = rows[-1]
        print(f"{name:24s} SNR {snr_label:>6s} dB  acc {r['detection_accuracy']:.4f}  recall {r['distress_recall']:.4f}  "
              f"false-trigger {r['false_trigger_rate']:.4f}")

    out = {"model": os.path.relpath(args.model, BACKEND), "threshold": THRESHOLD, "n_clips": len(clips),
           "n_distress": n_pos, "held_out_real_speakers": len(held_speakers),
           "noise_files": sorted(os.listdir(NOISE_DIR)), "bands": rows,
           "overall_detection_accuracy": float(np.mean([r["detection_accuracy"] for r in rows])),
           "overall_false_trigger_rate": float(np.mean([r["false_trigger_rate"] for r in rows]))}
    os.makedirs(REPORTS, exist_ok=True)
    json.dump(out, open(os.path.join(REPORTS, args.out + ".json"), "w"), indent=1)
    print(f"overall detection accuracy {out['overall_detection_accuracy']:.4f}, "
          f"false-trigger rate {out['overall_false_trigger_rate']:.4f}")


if __name__ == "__main__":
    main()
