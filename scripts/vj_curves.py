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
  voice  syllables: the vocal stem with a fast release and a noise gate, so it falls back to 0 between words
         (drives the lead's jaw; the smooth `vocal` stays up through a whole phrase)
  snare  1 on each snare / clap (drum stem 1.5-5 kHz onsets away from the kicks), decaying in ~0.25 s
  loud   1 inside the loud sections (chorus / drop), 0 elsewhere: effects that should stop between drops gate on it
  build  0 -> 1 over the 2 bars before a loud section starts (the lead powers up)
  drop   1 at the first frame of a loud section that follows a quieter one, decaying in ~0.5 s (a white flash)
  bands  per frame a list of NBANDS values 0..1: the mix's spectrum in log-spaced bands from 40 Hz to 12 kHz
         (low first), each band normalised on its own so the highs move as much as the bass; the "trail"
         template turns their history into a sculpture
Stems come from analyze_audio.py --stems; without them every curve is taken from the mix.
"""
import argparse
import json
from pathlib import Path

import numpy as np

HOP = 512
SR = 22050
NBANDS = 24


def bands(path, n, fps, nb=NBANDS, lo=40.0, hi=12000.0):
    """frames x nb: log-spaced band energies of the mix, each band compressed and normalised on its own."""
    import librosa
    y, _ = librosa.load(str(path), sr=SR, mono=True)
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=HOP))
    f = librosa.fft_frequencies(sr=SR, n_fft=2048)
    edges = np.geomspace(lo, hi, nb + 1)
    out = np.zeros((n, nb))
    for b in range(nb):
        m = (f >= edges[b]) & (f < edges[b + 1])
        if not m.any():   # a low band narrower than one FFT bin: the nearest bin
            m = np.zeros_like(f, dtype=bool)
            m[np.argmin(np.abs(f - (edges[b] + edges[b + 1]) / 2))] = True
        e = np.sqrt(S[m].mean(axis=0))   # compress: quiet bands still show some movement
        x = resample(e, n, fps)
        lo_p, hi_p = np.percentile(x, 10), np.percentile(x, 97)
        out[:, b] = envelope(np.clip((x - lo_p) / max(hi_p - lo_p, 1e-6), 0, 1), 0.7, 0.18)
    return out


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


def snare_times(drums, kicks, min_gap=0.12):
    import librosa
    y, sr = librosa.load(str(drums), sr=SR, mono=True)
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=HOP))
    f = librosa.fft_frequencies(sr=sr, n_fft=2048)
    mid = librosa.amplitude_to_db(S[(f >= 1500) & (f < 5000)], ref=np.max)
    env = librosa.onset.onset_strength(S=mid, sr=sr, hop_length=HOP)
    fr = librosa.onset.onset_detect(onset_envelope=env, sr=sr, hop_length=HOP)
    if not len(fr):
        return []
    keep = fr[env[fr] >= np.percentile(env[fr], 60)]
    k = np.array(kicks or [-9.0])
    out = []
    for t in librosa.frames_to_time(keep, sr=sr, hop_length=HOP):
        if np.min(np.abs(k - t)) > 0.06 and (not out or t - out[-1] >= min_gap):
            out.append(float(t))
    return out


def voice_curve(vocals, n, fps):
    """Syllable-level vocal: fast attack and release, gated at the quiet end of the singing."""
    import librosa
    y, _ = librosa.load(str(vocals), sr=SR, mono=True)
    r = resample(librosa.feature.rms(y=y, frame_length=1024, hop_length=HOP // 2)[0], n, fps)
    sung = r[r > np.percentile(r, 40)]
    if not len(sung):
        return r * 0
    lo, hi = np.percentile(sung, 30), np.percentile(sung, 95)
    return envelope(np.clip((r - lo) / max(hi - lo, 1e-6), 0, 1), 0.85, 0.45)


def harmony_curves(path, n, fps):
    """From analysis/harmony.json (scripts/harmony.py): tension 0..1 (rises over half a bar on dominant / borrowed
    chords and into a chorus, lets go fast on the home chord), glow (a major lift / chorus downbeat, dies over a
    bar), chordhit (1 at each chord change, decays in 0.35 s). {} without the file."""
    if not path.exists():
        return {}
    import harmony
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not doc.get("chords"):
        return {}
    mc = harmony.motion_curve(doc, step=1 / fps)
    tension, glow = np.zeros(n), np.zeros(n)
    for t, ts, _, _, g in mc:
        f = int(round(t * fps))
        if 0 <= f < n:
            tension[f], glow[f] = ts, g
    last = len(mc) - 1
    if last + 1 < n and mc:   # past the last chord: hold the last values
        tension[last + 1:], glow[last + 1:] = mc[-1][1], 0
    changes = [c["start"] for c in doc["chords"][1:] if c["name"]]
    # chordno: which chord this is (counts every change - a new light look per chord); chorddeg: the chord's root
    # in semitones above the key's tonic + 12 for minor chords, -1 in no chord (the same chord, the same colour)
    kroot = harmony.parse_chord(doc.get("key", "C").split()[0])[0] or 0
    chordno, chorddeg = np.zeros(n), np.full(n, -1.0)
    for i, c in enumerate(doc["chords"]):
        a, b = int(round(c["start"] * fps)), int(round(c["end"] * fps)) if i + 1 < len(doc["chords"]) else n
        chordno[a:b] = i
        root, q = harmony.parse_chord(c["name"]) if c["name"] else (None, None)
        if root is not None:
            chorddeg[a:b] = (root - kroot) % 12 + (12 if q == "min" else 0)
    return {"tension": tension, "glow": glow, "chordhit": impulses(changes, n, fps, 0.35),
            "chordno": chordno, "chorddeg": chorddeg}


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

    voice = voice_curve(stem("vocals"), n, fps) if stem("vocals") else vocal * 0
    snares = snare_times(stem("drums"), kicks) if stem("drums") else []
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

    # loud sections: clearly above the song's typical energy (relative: a quiet song still has its choruses)
    en = np.array([s_.get("mean_energy", 0.5) for s_ in beats["sections"]])
    thr = max(np.median(en) + 0.25 * (en.max() - np.median(en)), np.percentile(en, 40)) if len(en) > 1 else 2.0
    med = float(np.median(en)) if len(en) else 0.5
    def loud_sec(s_, e):   # choruses / drops by name, other sections only when clearly loud; never intro / outro
        nm = str(s_.get("name", "")).lower()
        if any(w in nm for w in ("intro", "outro", "break", "bridge")):
            return bool(e >= en.max() - 0.02 and e > med + 0.1)
        if any(w in nm for w in ("chorus", "drop", "hook")):
            return bool(e >= med - 0.08)
        return bool(e >= thr)
    is_loud = [loud_sec(s_, e) for s_, e in zip(beats["sections"], en)]
    loud, build, drop = np.zeros(n), np.zeros(n), np.zeros(n)
    for k, s_ in enumerate(beats["sections"]):
        a, b = int(round(s_["start"] * fps)), int(round(s_["end"] * fps))
        if not is_loud[k]:
            continue
        loud[a:b] = 1
        if k > 0 and not is_loud[k - 1]:
            m = max(1, int(round(2 * bar_len * fps)))   # power up over the 2 bars before it
            lo_ = max(0, a - m)
            build[lo_:a] = np.linspace(0, 1, a - lo_, endpoint=False) ** 2 if a > lo_ else 0
            d = max(1, int(round(0.5 * fps)))
            drop[a:a + d] = np.maximum(drop[a:a + d], 1 - np.arange(min(d, n - a)) / d)
    harm = harmony_curves(Path(args.beats).with_name("harmony.json"), n, fps)
    r3 = lambda x: [round(float(v), 3) for v in x]
    out = {"fps": fps, "frames": n, "duration": dur, "kick_source": src,
           "kick": r3(impulses(kicks, n, fps, 0.3)), "beat": r3(impulses(beats["beats"], n, fps, 0.2)),
           "bass": r3(bass), "vocal": r3(vocal), "high": r3(high), "level": r3(level), "phase": r3(phase),
           "sec": [int(x) for x in sec], "voice": r3(voice), "snare": r3(impulses(snares, n, fps, 0.25)),
           "loud": r3(loud), "build": r3(build), "drop": r3(drop),
           "bands": [[round(float(v), 2) for v in row] for row in bands(mix, n, fps)],
           "sections": [{"name": s["name"], "start": s["start"], "end": s["end"],
                         "energy": s.get("mean_energy", 0.5), "loud": is_loud[k]}
                        for k, s in enumerate(beats["sections"])]}
    out.update({k: r3(v) for k, v in harm.items()})
    Path(args.out).write_text(json.dumps(out), encoding="utf-8")
    print(f"vj curves: {n} frames @ {fps} fps, {len(kicks)} kicks ({src}), {len(snares)} snares, "
          f"{len(out['sections'])} sections ({sum(is_loud)} loud) -> {args.out}")


if __name__ == "__main__":
    main()
