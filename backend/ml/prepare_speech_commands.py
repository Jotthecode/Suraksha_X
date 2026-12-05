"""Extract the real-speech data used by train_voice_cnn.py and eval_detection.py.

Source: Google Speech Commands v0.02 (Warden 2018, CC BY 4.0)
  https://download.tensorflow.org/data/speech_commands_v0.02.tar.gz  (2.3 GB)

Streams the archive once and writes:
  data/voice_real/background/sc_<word>_<speaker>_nohash_<n>.wav  120 clips per word (35 words = 4,200)
  data/voice_real/background/noise_<name>.wav                    2 noise recordings used in training
  data/sc_noise/<name>.wav                                       4 noise files held out for evaluation

Usage:  python backend/ml/prepare_speech_commands.py path/to/speech_commands_v0.02.tar.gz
"""
import collections
import os
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_CLIPS = os.path.join(HERE, "data", "voice_real", "background")
OUT_HELDOUT_NOISE = os.path.join(HERE, "data", "sc_noise")
PER_WORD = 120
TRAIN_NOISE = {"doing_the_dishes.wav", "exercise_bike.wav"}
HELDOUT_NOISE = {"dude_miaowing.wav", "pink_noise.wav", "running_tap.wav", "white_noise.wav"}


def main(src):
    os.makedirs(OUT_CLIPS, exist_ok=True)
    os.makedirs(OUT_HELDOUT_NOISE, exist_ok=True)
    taken = collections.Counter()
    with tarfile.open(src, "r:gz") as tf:
        for m in tf:
            if not m.isfile() or not m.name.endswith(".wav"):
                continue
            parts = m.name.replace("\\", "/").lstrip("./").split("/")
            if len(parts) != 2:
                continue
            word, fname = parts[0], os.path.basename(parts[1])
            if word == "_background_noise_":
                if fname in TRAIN_NOISE:
                    dest = os.path.join(OUT_CLIPS, "noise_" + fname)
                elif fname in HELDOUT_NOISE:
                    dest = os.path.join(OUT_HELDOUT_NOISE, fname)
                else:
                    continue
            else:
                if taken[word] >= PER_WORD:
                    continue
                taken[word] += 1
                dest = os.path.join(OUT_CLIPS, f"sc_{word}_{fname}")
            with open(dest, "wb") as f:
                f.write(tf.extractfile(m).read())
    print("words:", len(taken), "clips:", sum(taken.values()))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
