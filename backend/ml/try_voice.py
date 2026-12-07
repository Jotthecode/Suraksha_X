"""
Try the voice models yourself: speak into the laptop microphone and see what each model hears.

Compares, side by side, using the server's real processing (server/app/services/voice.py):
  old       model before the real-data retraining   (backend/ml/data/compare/old)
  current   real-data model                           (backend/ml/data/compare/current)
  combined  old + current averaged - what the server now uses (server/models)
  retrained model trained with extra bachao/help/save-me clips, if present (backend/models/voice_cnn.onnx,
            only when it differs from current)

Usage:
  python backend/ml/try_voice.py              # press Enter, speak for 3 s, repeat; q + Enter to quit
  python backend/ml/try_voice.py clip.wav     # score audio files instead (wav/m4a/mp3/webm)
"""

import hashlib
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "server"))

from app.services.voice import CNNVoiceSOSClassifier  # noqa: E402

COMPARE = os.path.join(HERE, "data", "compare")
SECONDS = 3.0
RATE = 16000
CONFIDENT = 0.95  # app: one window this sure triggers at once; otherwise two windows in a row >= 0.85


def _md5(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()


def load_models():
    models = []
    for name in ("old", "current"):
        d = os.path.join(COMPARE, name)
        if os.path.exists(os.path.join(d, "voice_cnn.onnx")):
            models.append((name, CNNVoiceSOSClassifier(os.path.join(d, "voice_cnn.onnx"),
                                                       os.path.join(d, "voice_cnn_labels.json"))))
    server = os.path.join(ROOT, "server", "models")
    models.append(("combined", CNNVoiceSOSClassifier(os.path.join(server, "voice_cnn.onnx"),
                                                     os.path.join(server, "voice_cnn_labels.json"))))
    new = os.path.join(os.path.dirname(HERE), "models", "voice_cnn.onnx")
    cur = os.path.join(COMPARE, "current", "voice_cnn.onnx")
    if os.path.exists(new) and (not os.path.exists(cur) or _md5(new) != _md5(cur)):
        models.append(("retrained", CNNVoiceSOSClassifier(new, os.path.join(os.path.dirname(new), "voice_cnn_labels.json"))))
    for name, m in models:
        if not m._ensure_session():
            sys.exit(f"could not load the {name} model")
    return models


def show(models, audio):
    level = 20 * np.log10(np.max(np.abs(audio)) + 1e-9)
    print(f"  loudest point {level:.0f} dBFS" + ("   (very quiet - speak closer)" if level < -35 else ""))
    print(f"  {'model':10s} {'verdict':16s} {'word':14s} confidence")
    for name, m in models:
        r = m.classify_audio_array(audio, RATE)
        word = r.get("top_candidate") or "-"
        p = r.get("posterior_probability") or 0.0
        if p >= CONFIDENT:
            verdict = "SOS (instant)"
        elif p >= m.threshold:
            verdict = "SOS if repeated"
        else:
            verdict = "no SOS"
        shown = word if p >= m.threshold else f"(closest: {word})"
        print(f"  {name:10s} {verdict:16s} {shown:14s} {p * 100:5.1f}%")


def main():
    models = load_models()
    print("models:", ", ".join(n for n, _ in models))
    if len(sys.argv) > 1:
        sys.path.insert(0, os.path.dirname(HERE))
        from ml.audio_io import decode_audio
        for path in sys.argv[1:]:
            print(f"\n{path}")
            show(models, decode_audio(path))
        return
    import sounddevice as sd
    print("Words: help me, save me, bachao, emergency, madad karo, madat kara, vachva, kapaathu, sahajjo koro.")
    print("Also try ordinary sentences: a good model says 'no SOS' to them.")
    while True:
        cmd = input("\nPress Enter, then speak for 3 seconds (q + Enter to quit): ").strip().lower()
        if cmd == "q":
            break
        print("  recording ...", flush=True)
        audio = sd.rec(int(SECONDS * RATE), samplerate=RATE, channels=1, dtype="float32")
        sd.wait()
        show(models, audio[:, 0])


if __name__ == "__main__":
    main()
