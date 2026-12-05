"""Per-frame audio curves that drive the Blender VJ renderer (scripts/blender_vj.py).

Usage:
    python scripts/vj_curves.py [--beats analysis/beats.json] [--audio audio/song.wav]
        [--stems stems/htdemucs_6s/song] [--fps 24] [--out analysis/vj_curves.json]

Curves (one value per video frame, 0..1):
  kick   1 on each kick drum hit (Demucs drum stem, low band; beat grid without stems), decaying in ~0.3 s
  beat   1 on each beat of the grid, decaying in ~0.2 s
  bass   bass stem loudness (fast attack, slow release)
  vocal  vocal stem loudness
  high   hi-hats / cymbals: drum stem above 5 kHz
  level  whole mix loudness
  phase  position inside the current bar (0 at the downbeat .. 1)
  sec    index of the section in beats.json
Stems come from analyze_audio.py --stems; without them every curve is taken from the mix.
"""
import argparse
import json
from pathlib import Path

import numpy as np

HOP = 512
SR = 22050


def rms(path, n, fps):
    """RMS per video frame of an audio file, normalised to its 95th percentile."""
    import librosa
    y, _ = librosa.load(str(path), sr=SR, mono=True)
    r = librosa.feature.rms(y=y, frame_length=2048, hop_length=HOP)[0]
    return norm(resample(r, n, fps))


def band(path, n, fps, lo, hi):
    import librosa
    y, _ = librosa.load(str(path), sr=SR, mono=True)
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=HOP))
    f = librosa.fft_frequencies(sr=SR, n_fft=2048)
    e = S[(f >= lo) & (f < hi)].mean(axis=0)
    return norm(resample(e, n, fps))


def resample(x, n, fps):
    """Audio-hop series -> one value per video frame (mean over each frame's window)."""
    t_hop = np.arange(len(x)) * HOP / SR
    idx = np.minimum((t_hop * fps).astype(int), n - 1)
    out, cnt = np.zeros(n), np.zeros(n)
    np.add.at(out, idx, x)
    np.add.at(cnt, idx, 1)
    return np.where(cnt > 0, out / np.maximum(cnt, 1), 0.0)


def norm(x):
    p = np.percentile(x, 95) or 1.0
    return np.clip(x / p, 0, 1)


def envelope(x, attack=0.6, release=0.12):
    """One-pole follower per frame: rises fast, falls slowly (smooth motion without jitter)."""
    out, v = np.zeros_like(x), 0.0
    for i, s in enumerate(x):
        v += (s - v) * (attack if s > v else release)
        out[i] = v
    return out


def impulses(times, n, fps, decay):
    """1 at each hit, falling linearly to 0 over `decay` seconds."""
    out = np.zeros(n)
    k = max(1, round(decay * fps))
    ramp = 1 - np.arange(k) / k
    for t in times:
        f = int(round(t * fps))
        if 0 <= f < n:
            m = min(k, n - f)
            out[f:f + m] = np.maximum(out[f:f + m], ramp[:m])
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--beats", default="analysis/beats.json")
    ap.add_argument("--audio", default="audio/song.wav")
    ap.add_argument("--stems", default="stems/htdemucs_6s/song")
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--out", default="analysis/vj_curves.json")
    args = ap.parse_args()

    beats = json.loads(Path(args.beats).read_text(encoding="utf-8"))
    fps, dur = args.fps, beats["duration"]
    n = int(np.ceil(dur * fps)) + 1
    stems = Path(args.stems)
    stem = lambda name: stems / f"{name}.wav" if (stems / f"{name}.wav").exists() else None
    mix = Path(args.audio)

    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from beat_fx import kick_times
    kicks = kick_times(stem("drums")) if stem("drums") else []
    src = "drum stem" if kicks else "beat grid"
    if not kicks:
        kicks = beats["beats"]

    level = envelope(rms(mix, n, fps), 0.5, 0.08)
    bass = envelope(rms(stem("bass"), n, fps) if stem("bass") else band(mix, n, fps, 30, 160), 0.5, 0.1)
    vocal = envelope(rms(stem("vocals"), n, fps), 0.4, 0.08) if stem("vocals") else level * 0
    high = envelope(band(stem("drums") or mix, n, fps, 5000, 11000), 0.8, 0.25)

    t = np.arange(n) / fps
    downs = np.array(beats["downbeats"] or [0.0])
    i = np.clip(np.searchsorted(downs, t, side="right") - 1, 0, len(downs) - 1)
    bar_len = np.median(np.diff(downs)) if len(downs) > 1 else 2.0
    nxt = np.where(i + 1 < len(downs), downs[np.minimum(i + 1, len(downs) - 1)], downs[i] + bar_len)
    phase = np.clip((t - downs[i]) / np.maximum(nxt - downs[i], 1e-3), 0, 1)
    sec = np.zeros(n, dtype=int)
    for k, s in enumerate(beats["sections"]):
        sec[(t >= s["start"]) & (t < s["end"])] = k
    sec[t >= beats["sections"][-1]["end"]] = len(beats["sections"]) - 1

    r3 = lambda x: [round(float(v), 3) for v in x]
    out = {"fps": fps, "frames": n, "duration": dur, "kick_source": src,
           "kick": r3(impulses(kicks, n, fps, 0.3)), "beat": r3(impulses(beats["beats"], n, fps, 0.2)),
           "bass": r3(bass), "vocal": r3(vocal), "high": r3(high), "level": r3(level), "phase": r3(phase),
           "sec": [int(x) for x in sec],
           "sections": [{"name": s["name"], "start": s["start"], "end": s["end"],
                         "energy": s.get("mean_energy", 0.5)} for s in beats["sections"]]}
    Path(args.out).write_text(json.dumps(out), encoding="utf-8")
    print(f"vj curves: {n} frames @ {fps} fps, {len(kicks)} kicks ({src}), {len(out['sections'])} sections -> {args.out}")


if __name__ == "__main__":
    main()
