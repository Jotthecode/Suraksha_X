# SurakshaX Voice-Distress CNN - Evaluation Report

Generated: 2026-12-05T11:20:54.968327+00:00  |  device: cpu

> **Data note:** distress keywords are *synthetic* speech (Microsoft neural TTS voices via edge-tts) with heavy acoustic augmentation, because no public dataset has real recordings of these words. The non-distress class also includes 479 real speakers' recordings from Google Speech Commands v0.02 (CC BY 4.0) and real background-noise recordings; `test_real` holds out 20% of those speakers entirely. Accuracy on real people shouting the keywords is not measured and will be lower than the synthetic keyword numbers.

## Dataset

| class | clips |
|---|---|
| help | 688 |
| save_me | 688 |
| emergency | 688 |
| bachao | 672 |
| madad_karo | 688 |
| madat_kara | 688 |
| vachva | 660 |
| kapaathu | 656 |
| sahajjo_koro | 688 |
| background | 1923 |

Total: 8039 clips (1.0 s, 16 kHz). Splits: {'train': 5623, 'val': 935, 'test_seen': 929, 'test_heldout': 552}.

Voices (43): bn-IN-BashkarNeural, bn-IN-TanishaaNeural, en-GB-LibbyNeural, en-GB-MaisieNeural, en-GB-RyanNeural, en-GB-SoniaNeural, en-GB-ThomasNeural, en-IN-NeerjaExpressiveNeural, en-IN-NeerjaNeural, en-IN-PrabhatNeural, en-US-AnaNeural, en-US-AndrewMultilingualNeural, en-US-AndrewNeural, en-US-AriaNeural, en-US-AvaMultilingualNeural, en-US-AvaNeural, en-US-BrianMultilingualNeural, en-US-BrianNeural, en-US-ChristopherNeural, en-US-EmmaMultilingualNeural, en-US-EmmaNeural, en-US-EricNeural, en-US-GuyNeural, en-US-JennyNeural, en-US-MichelleNeural, en-US-RogerNeural, en-US-SteffanNeural, gu-IN-DhwaniNeural, gu-IN-NiranjanNeural, hi-IN-MadhurNeural, hi-IN-SwaraNeural, kn-IN-GaganNeural, kn-IN-SapnaNeural, ml-IN-MidhunNeural, ml-IN-SobhanaNeural, mr-IN-AarohiNeural, mr-IN-ManoharNeural, ta-IN-PallaviNeural, ta-IN-ValluvarNeural, te-IN-MohanNeural, te-IN-ShrutiNeural, ur-IN-GulNeural, ur-IN-SalmanNeural

Held-out speakers (never seen in training): **hi-IN-SwaraNeural, en-GB-RyanNeural, ta-IN-ValluvarNeural**

## Model

- 4-Layer CNN (2x Conv2D + BatchNorm + ReLU + MaxPool, 2x FC, Softmax); 839,626 parameters; ONNX opset 17, 3.36 MB; ONNX-vs-torch max |diff| 4.8e-06
- Features: 40-dim MFCC, 25 ms Hamming / 10 ms hop, 1.0 s window (40x101), per-utterance mean/var norm (numpy, `ml/features.py`)
- Training: 28 epochs (best 20), 1423 s, AdamW(wd=1e-3) + 1-epoch warm-up + cosine LR (time-budget aware), dropout 0.2/0.3, SpecAugment (p=0.6) 1 freq (<=6) + 2 time (<=10) masks

## Results

| split | n | accuracy | macro F1 | distress P @0.85 | distress R @0.85 | distress F1 @0.85 | FPR @0.85 |
|---|---|---|---|---|---|---|---|
| val | 935 | 0.6781 | 0.7006 | 0.9499 | 0.5070 | 0.6612 | 0.0844 |
| test_seen | 929 | 0.6566 | 0.6775 | 0.9484 | 0.4902 | 0.6463 | 0.0876 |
| test_heldout | 552 | 0.7138 | 0.7322 | 0.9512 | 0.5417 | 0.6903 | 0.1000 |
| test_all | 1481 | 0.6779 | 0.6987 | 0.9495 | 0.5096 | 0.6633 | 0.0920 |
| test_real | 1706 | 0.9197 | 0.0958 | 0.0000 | 0.0000 | 0.0000 | 0.0094 |

`test_seen` = unseen utterances from training voices; `test_heldout` = speakers never seen in training.

### Per-class (test_all)

| class | precision | recall | F1 | support |
|---|---|---|---|---|
| help | 0.697 | 0.719 | 0.708 | 128 |
| save_me | 0.636 | 0.859 | 0.731 | 128 |
| emergency | 0.824 | 0.805 | 0.814 | 128 |
| bachao | 0.606 | 0.635 | 0.620 | 126 |
| madad_karo | 0.538 | 0.836 | 0.654 | 128 |
| madat_kara | 0.699 | 0.617 | 0.656 | 128 |
| vachva | 0.782 | 0.825 | 0.803 | 126 |
| kapaathu | 0.667 | 0.758 | 0.709 | 124 |
| sahajjo_koro | 0.776 | 0.891 | 0.829 | 128 |
| background | 0.651 | 0.359 | 0.463 | 337 |

Confusion matrix (test_all; rows = true, cols = predicted; order help, save_me, emergency, bachao, madad_karo, madat_kara, vachva, kapaathu, sahajjo_koro, background):

```
         help   92    7    0    2    0    2    1    5    0   19
      save_me    1  110    0    1    3    2    0    0    1   10
    emergency    0    4  103    3    4    0    1    9    1    3
       bachao    7    0    0   80   17    3    6    6    4    3
   madad_karo    3    0    0    1  107    8    0    1    3    5
   madat_kara    3    1    1    2   34   79    1    3    2    2
       vachva    0    0    1    7    3    2  104    1    0    8
     kapaathu    2    4    0    2    5    1    2   94    3   11
 sahajjo_koro    1    1    0    4    4    0    0    0  114    4
   background   23   46   20   30   22   16   18   22   19  121
```

### Per-class (test_heldout)

| class | precision | recall | F1 | support |
|---|---|---|---|---|
| help | 0.767 | 0.688 | 0.725 | 48 |
| save_me | 0.700 | 0.875 | 0.778 | 48 |
| emergency | 0.804 | 0.854 | 0.828 | 48 |
| bachao | 0.625 | 0.625 | 0.625 | 48 |
| madad_karo | 0.609 | 0.812 | 0.696 | 48 |
| madat_kara | 0.660 | 0.729 | 0.693 | 48 |
| vachva | 0.772 | 0.917 | 0.838 | 48 |
| kapaathu | 0.710 | 0.917 | 0.800 | 48 |
| sahajjo_koro | 0.833 | 0.938 | 0.882 | 48 |
| background | 0.683 | 0.342 | 0.456 | 120 |

Confusion matrix (test_heldout; rows = true, cols = predicted; order help, save_me, emergency, bachao, madad_karo, madat_kara, vachva, kapaathu, sahajjo_koro, background):

```
         help   33    2    0    2    0    1    1    0    0    9
      save_me    0   42    0    1    0    1    0    0    0    4
    emergency    0    2   41    0    1    0    1    2    1    0
       bachao    2    0    0   30    7    2    3    2    2    0
   madad_karo    0    0    0    0   39    6    0    0    1    2
   madat_kara    0    0    0    1    9   35    1    1    0    1
       vachva    0    0    0    1    0    1   44    0    0    2
     kapaathu    0    2    0    0    0    0    0   44    1    1
 sahajjo_koro    0    0    0    0    3    0    0    0   45    0
   background    8   12   10   13    5    7    7   13    4   41
```

## CPU inference latency

- ONNX Runtime, 1 thread, one 1 s window: 1.01 ms model + 1.27 ms MFCC = **2.28 ms**
- 3 s clip (9 sliding windows, batched): 16.68 ms
- PyTorch CPU single window (training env): 2.05 ms
