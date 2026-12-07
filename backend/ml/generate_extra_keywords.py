"""
Extra TRAINING clips for the weakest keywords (help, save_me, bachao) plus sound-alike hard negatives.

Why: on the test set these classes had the lowest F1 (bachao 0.62, help 0.71, save_me 0.73). This adds
more phrasings and ~25 voices the model never trained on (other English accents, Nepali, Bangladeshi
Bengali, Pakistani Urdu, more multilingual voices), mostly shouted, and sound-alike everyday phrases
("helmet", "save the file", "bachpan") as background so false triggers do not rise.

Clips go to data/voice_extra/ with metadata_extra.csv and are used for TRAINING ONLY
(train_voice_cnn.py --extra): the validation/test split and the 3 held-out test voices are unchanged,
so results stay directly comparable with the previous model.

Usage:  python backend/ml/generate_extra_keywords.py
"""

import asyncio
import csv
import hashlib
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import ml.generate_voice_dataset as G  # noqa: E402
from ml import augment as A  # noqa: E402
from ml.audio_io import decode_audio  # noqa: E402

OUT_DIR = os.path.join(HERE, "data", "voice_extra")
NEW_VOICES = [
    "en-AU-NatashaNeural", "en-AU-WilliamMultilingualNeural", "en-CA-ClaraNeural", "en-CA-LiamNeural",
    "en-HK-SamNeural", "en-HK-YanNeural", "en-IE-ConnorNeural", "en-IE-EmilyNeural", "en-KE-AsiliaNeural",
    "en-KE-ChilembaNeural", "en-NG-AbeoNeural", "en-NG-EzinneNeural", "en-NZ-MitchellNeural",
    "en-NZ-MollyNeural", "en-PH-JamesNeural", "en-PH-RosaNeural", "en-SG-LunaNeural", "en-SG-WayneNeural",
    "en-ZA-LeahNeural", "en-ZA-LukeNeural", "ne-NP-HemkalaNeural", "ne-NP-SagarNeural",
    "bn-BD-NabanitaNeural", "bn-BD-PradeepNeural", "ur-PK-AsadNeural", "ur-PK-UzmaNeural",
]
TEXTS = {
    "help": {
        "roman": ["help", "Help!", "HELP!", "help me", "Help me!", "HELP ME!", "help me please", "please help me!",
                  "somebody help me!", "someone help!", "help me, help me!", "help, help!", "can someone help me",
                  "help me now!"],
        "deva": ["हेल्प!", "हेल्प मी!", "हेल्प हेल्प!"],
    },
    "save_me": {
        "roman": ["save me", "Save me!", "SAVE ME!", "save me please", "please save me!", "someone save me!",
                  "somebody save me", "save me, save me!", "save me now!", "please, someone save me"],
        "deva": ["सेव मी!", "सेव मी प्लीज़!"],
    },
    "bachao": {
        "roman": ["bachao", "Bachao!", "BACHAO!", "bachaao!", "bachao bachao!", "mujhe bachao!", "koi bachao!",
                  "bachao mujhe!", "koi to bachao!", "please bachao!"],
        "deva": ["बचाओ", "बचाओ!", "बचाओ बचाओ!", "मुझे बचाओ!", "कोई बचाओ!", "कोई तो बचाओ!", "बचाओ मुझे!",
                 "प्लीज़ बचाओ!"],
        "ur": ["بچاؤ!", "مجھے بچاؤ!", "کوئی بچاؤ!", "بچاؤ بچاؤ!"],
        "bn": ["বাঁচাও!", "আমাকে বাঁচাও!", "বাঁচাও বাঁচাও!"],
    },
}
# Everyday phrases that sound like the keywords: taught as background so false triggers stay low
HARD_NEGATIVES = {
    "roman": ["hello", "helmet", "helpful", "helicopter", "yellow", "health", "save the file", "save it for later",
              "I saved some money", "safe journey", "same to you", "shave", "sale", "say it again", "bachpan",
              "bachche school gaye", "bachat karo", "bacha hua khana", "bechara", "baat karo", "achha"],
    "deva": ["बचपन", "बच्चे स्कूल गए", "बचत करो", "बचा हुआ खाना", "बेचारा", "बात करो", "अच्छा"],
}
TEXTS_PER_CLASS = 6
NEG_PER_VOICE = 6


def script_for(voice):
    lang = voice.split("-")[0]
    if "Multilingual" in voice or lang in ("hi", "mr", "ne"):
        return "deva"
    return {"ur": "ur", "bn": "bn"}.get(lang, "roman")


def make_requests():
    rng = np.random.default_rng(2027)
    voices = [v for v in G.VOICES if v not in G.HELDOUT_VOICES] + NEW_VOICES
    reqs = []
    for voice in voices:
        sc = script_for(voice)
        for cls, spec in TEXTS.items():
            pool = list(spec["roman"]) + list(spec.get(sc, [])) * (2 if sc != "roman" else 1)
            for text in rng.choice(pool, size=min(TEXTS_PER_CLASS, len(pool)), replace=False):
                shouted = rng.random() < 0.7
                rate, pitch, vol = G.prosody(rng, shouted)
                reqs.append(dict(cls=cls, voice=voice, text=str(text), rate=rate, pitch=pitch, volume=vol))
        negs = HARD_NEGATIVES["roman"] + (HARD_NEGATIVES["deva"] * 2 if sc == "deva" else [])
        for text in rng.choice(negs, size=NEG_PER_VOICE, replace=False):
            rate, pitch, vol = G.prosody(rng, False)
            reqs.append(dict(cls="background", voice=voice, text=str(text), rate=rate, pitch=pitch, volume=vol))
    for r in reqs:
        key = "|".join([r["voice"], r["text"], r["rate"], r["pitch"], r["volume"]])
        r["raw_id"] = "x" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:15]
        r["cache"] = os.path.join(G.CACHE_DIR, r["raw_id"] + ".mp3")
    return reqs


def babble_pool():
    """Same babble source as the main dataset: clean TTS background speech from training voices."""
    rows = list(csv.DictReader(open(os.path.join(G.OUT_DIR, "metadata.csv"), encoding="utf-8")))
    seen, pool = set(), []
    for r in rows:
        if r["kind"] != "tts_background" or r["voice"] in G.HELDOUT_VOICES or r["raw_id"] in seen:
            continue
        seen.add(r["raw_id"])
        p = os.path.join(G.CACHE_DIR, r["raw_id"] + ".mp3")
        if os.path.exists(p):
            x = A.trim(decode_audio(p))
            if x.size >= 1600:
                pool.append((x / (np.max(np.abs(x)) + 1e-9) * 0.8).astype(np.float32))
    return pool


def main():
    try:
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        pass
    os.makedirs(G.CACHE_DIR, exist_ok=True)
    reqs = make_requests()
    print(f"{len(reqs)} TTS requests across {len(set(r['voice'] for r in reqs))} voices")
    print("edge-tts stats:", G.run_edge_tts(reqs, concurrency=4))

    raw = []
    for r in reqs:
        if not (os.path.exists(r["cache"]) and os.path.getsize(r["cache"]) > 500):
            continue
        try:
            x = A.trim(decode_audio(r["cache"]))
        except Exception as e:
            print("  decode failed", r["cache"], e)
            continue
        if x.size >= 1600:
            raw.append((r, (x / (np.max(np.abs(x)) + 1e-9) * 0.8).astype(np.float32)))
    print(f"decoded {len(raw)} clips")
    if len(raw) < 0.8 * len(reqs):
        sys.exit(f"only {len(raw)}/{len(reqs)} clips downloaded - not building a partial set (rerun; cache is kept)")

    pool = babble_pool()
    print(f"babble pool: {len(pool)} clips")
    if os.path.isdir(OUT_DIR):
        shutil.rmtree(OUT_DIR)
    jobs, meta = [], []
    for r, x in raw:
        os.makedirs(os.path.join(OUT_DIR, r["cls"]), exist_ok=True)
        p = os.path.join(OUT_DIR, r["cls"], f"{r['voice']}__{r['raw_id']}__0.wav")
        kw = r["cls"] != "background"
        jobs.append((p, x, "speech", int(r["raw_id"][1:9], 16), kw))
        meta.append(dict(path=os.path.relpath(p, OUT_DIR), cls=r["cls"], voice=r["voice"], raw_id=r["raw_id"],
                         text=r["text"], kind="tts_keyword_extra" if kw else "tts_hard_negative"))
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) - 1), initializer=G._init_worker,
                             initargs=(pool,)) as ex:
        list(ex.map(G._augment_job, jobs, chunksize=16))
    print(f"augmented {len(jobs)} clips in {time.time() - t0:.0f}s")
    with open(os.path.join(OUT_DIR, "metadata_extra.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["path", "cls", "voice", "raw_id", "text", "kind"])
        w.writeheader()
        w.writerows(meta)
    print("clips per class:", {c: sum(m["cls"] == c for m in meta) for c in ["help", "save_me", "bachao", "background"]})


if __name__ == "__main__":
    main()
