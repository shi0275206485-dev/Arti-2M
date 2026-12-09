"""Sample remix: vocal samples cut from an uploaded recording, laid over a new backing track.

Run inside a song folder (songs/<id>/), in two steps around the backing generation:

  remix.py prep --source music/upload_x/song.mp3
      remix/source.wav, Demucs stems (remix/stems/htdemucs_6s/source/), the source's bar grid
      (remix/source_beats.json), its key, and the vocal samples (remix/samples/*.wav + remix/samples.json:
      the hook = the most repeated vocal phrase, a few other phrases, a one-bar chop).
      Prints REMIX_INFO {"bpm", "key", ...} for the backing's style text.

  (the backing: gen_music.py --instrumental with the source's BPM and key -> audio/song.wav + analysis/score.abc)

  remix.py mix [--backing audio/song.wav]
      keeps the backing as remix/backing.wav (+ its score as remix/backing_score.abc, so later analyses of the
      song take the audio path and find the vocals), analyses its bar grid, stretches / pitch-shifts each sample
      to the backing's tempo and key (ffmpeg rubberband, formants kept), places them by section (hook in the
      choruses, phrases in the verses, stutter chops in breaks / build-ups), ducks the backing under the vocals
      and writes audio/song.wav (-14 LUFS) + remix/remix.json (what went where).

Only audio math (numpy / librosa / ffmpeg): no model writes code or audio here; the backing comes from YuE2.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
SR = 44100
R = Path("remix")
KEYS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# Krumhansl-Kessler key profiles
MAJ = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MIN = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def run(cmd, **kw):
    print("$", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def analyse(audio, out, cwd, score=None):
    """Bar grid of a recording with analyze_audio.py (audio path unless a score is given)."""
    cmd = [sys.executable, HERE / "analyze_audio.py", audio, "--out", out]
    cmd += ["--score", score] if score else ["--no-score"]
    run(cmd, cwd=cwd)
    return json.loads((Path(cwd) / out).read_text(encoding="utf-8"))


def kick_grid(beats, drums_path, what="source", sr=22050):
    """Move the bar grid onto the kick drum. The audio-only grid can lock onto the off-beats (hi-hats, a
    syncopated bass: 0.3 beat off in the first test), and a sample cut there starts and lands off the beat.
    Phase = where the drum stem's low band (< 150 Hz) hits hardest on the folded beat; downbeat = the strongest
    of the bar's beats."""
    y, _ = librosa.load(str(drums_path), sr=sr, mono=True)
    from scipy.signal import butter, sosfilt
    low = sosfilt(butter(4, 150, "low", fs=sr, output="sos"), y)
    env = librosa.onset.onset_strength(y=low, sr=sr, hop_length=256)
    t = librosa.times_like(env, sr=sr, hop_length=256)
    p, t0 = beats["alignment"]["period"], beats["alignment"]["t0"]
    bpb = beats.get("beats_per_bar", 4)
    nb = 48
    ph = ((t - t0) / p) % 1
    fold = np.array([env[(ph >= k / nb) & (ph < (k + 1) / nb)].mean() for k in range(nb)])
    fold = np.convolve(np.r_[fold[-1:], fold, fold[:1]], [0.25, 0.5, 0.25], "valid")
    shift = int(np.argmax(fold)) / nb
    shift = shift - 1 if shift > 0.5 else shift     # nearest way round
    beat_no = np.floor((t - t0) / p - shift + 0.5).astype(int) % bpb
    near = np.abs(((t - t0) / p - shift + 0.5) % 1 - 0.5) < 0.08
    per_beat = [env[near & (beat_no == q)].mean() if (near & (beat_no == q)).any() else 0 for q in range(bpb)]
    q = int(np.argmax(per_beat))
    delta = (shift + q) * p
    delta -= np.floor(delta / (bpb * p) + 0.5) * bpb * p    # within half a bar either way
    if abs(delta) > 1e-3:
        print(f"  kick grid: moved the {what}'s bars by {delta:+.3f}s ({shift:+.2f} beat phase, downbeat +{q})")
    dur = beats["duration"]
    for b in beats["bars"]:
        b["start"] = float(min(dur, max(0.0, b["start"] + delta)))
        b["end"] = float(min(dur, max(0.0, b["end"] + delta)))
    beats["bars"] = [b for b in beats["bars"] if b["end"] - b["start"] > 0.5 * bpb * p]
    beats["alignment"]["t0"] = t0 + delta
    return beats


def detect_key(y, sr):
    """(tonic 0-11, 'major'|'minor', confidence) from the harmonic part's chroma."""
    chroma = librosa.feature.chroma_cqt(y=librosa.effects.harmonic(y), sr=sr).mean(axis=1)
    best = (-2.0, 0, "major")
    scores = []
    for t in range(12):
        for mode, prof in (("major", MAJ), ("minor", MIN)):
            r = float(np.corrcoef(np.roll(prof, t), chroma)[0, 1])
            scores.append(r)
            best = max(best, (r, t, mode))
    second = sorted(scores)[-2]
    return best[1], best[2], round(best[0] - second, 3)


def key_name(tonic, mode):
    return f"{KEYS[tonic]} {mode}"


def semitone_shift(src, dst):
    """Smallest pitch shift (-6..+5) taking the source key onto the backing's: minor keys compared through their
    relative major, so A minor -> C major is no shift."""
    def rel(k):
        t, m = k
        return t if m == "major" else (t + 3) % 12
    d = (rel(dst) - rel(src)) % 12
    return d - 12 if d > 5 else d


def bar_chroma(y, sr, bars, beats_per_bar):
    """Per bar: the vocal's chroma on each beat (beats_per_bar x 12), for finding repeated phrases."""
    hop = 512
    ch = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop)
    out = []
    for b in bars:
        edges = np.linspace(b["start"], b["end"], beats_per_bar + 1)
        f = librosa.time_to_frames(edges, sr=sr, hop_length=hop)
        cols = [ch[:, a:max(a + 1, c)].mean(axis=1) for a, c in zip(f[:-1], f[1:])]
        out.append(np.concatenate(cols))
    return np.array(out)


def pick_samples(vocals, sr, beats, max_phrases=3):
    """The hook (4 bars, the vocal phrase that repeats most), up to 3 other phrases unlike it, and a one-bar chop.
    Each sample keeps one beat of pre-roll (sung pickups start before the bar line)."""
    bars = beats["bars"]
    bpb = beats.get("beats_per_bar", 4)
    mono = vocals.mean(axis=0) if vocals.ndim == 2 else vocals
    rms = np.array([np.sqrt(np.mean(mono[int(b["start"] * sr):max(int(b["start"] * sr) + 1, int(b["end"] * sr))] ** 2))
                    for b in bars])
    on = rms > 0.3 * np.percentile(rms, 90)
    feats = bar_chroma(mono, sr, bars, bpb)
    feats = feats / (np.linalg.norm(feats, axis=1, keepdims=True) + 1e-9)

    def seg_feat(i, n):
        return np.concatenate(feats[i:i + n]) / np.sqrt(n)

    def candidates(n):
        out = []
        for i in range(0, len(bars) - n + 1):
            if on[i:i + n].sum() >= n - (1 if n >= 4 else 0) and on[i]:
                out.append(i)
        return out

    def score_rep(i, n, cands):
        f = seg_feat(i, n)
        return sum(1 for j in cands if abs(j - i) >= n and float(seg_feat(j, n) @ f) > 0.85)

    picked = []
    c4 = candidates(4)
    if c4:
        reps = {i: score_rep(i, 4, c4) for i in c4}
        hook = max(c4, key=lambda i: (reps[i], rms[i:i + 4].mean()))
        picked.append({"name": "hook", "bar": hook, "bars": 4, "repeats": reps[hook]})
    pool = [(i, n) for n in (4, 2) for i in candidates(n)]
    pool.sort(key=lambda x: -rms[x[0]:x[0] + x[1]].mean())
    for i, n in pool:
        if len(picked) >= 1 + max_phrases:
            break
        if any(not (i + n <= p["bar"] or p["bar"] + p["bars"] <= i) for p in picked):
            continue   # overlaps a sample already taken
        f = seg_feat(i, n)
        if any(float(seg_feat(p["bar"], n) @ f) > 0.8 for p in picked if p["bar"] + n <= len(bars)):
            continue   # sounds like one already taken
        picked.append({"name": f"phrase{len(picked)}", "bar": i, "bars": n})
    if picked:   # the chop: the loudest bar of the hook (or of the first phrase)
        h = picked[0]
        cb = max(range(h["bar"], h["bar"] + h["bars"]), key=lambda k: rms[k])
        picked.append({"name": "chop", "bar": cb, "bars": 1})
    for p in picked:
        a, e = bars[p["bar"]], bars[p["bar"] + p["bars"] - 1]
        beat = (a["end"] - a["start"]) / bpb
        p["pre"] = round(min(beat, a["start"]), 4)
        p["start"], p["end"] = round(a["start"] - p["pre"], 4), round(e["end"], 4)
    return picked


def cut(audio, sr, a, b, fade_in=0.004, fade_out=0.06):
    x = audio[:, int(a * sr):int(b * sr)].copy()
    n_in, n_out = int(fade_in * sr), int(fade_out * sr)
    if x.shape[1] > n_in + n_out:
        x[:, :n_in] *= np.linspace(0, 1, n_in)
        x[:, -n_out:] *= np.linspace(1, 0, n_out)
    return x


def load_stereo(path, sr=SR):
    y, _ = librosa.load(str(path), sr=sr, mono=False)
    return np.vstack([y, y]) if y.ndim == 1 else y[:2]


# ------------------------------------------------------------------ prep
def prep(args):
    R.mkdir(exist_ok=True)
    src = R / "source.wav"
    run(["ffmpeg", "-y", "-v", "error", "-i", args.source, "-ac", "2", "-ar", SR, src])
    stem_dir = R / "stems/htdemucs_6s/source"
    if not (stem_dir / "vocals.wav").exists():
        run([sys.executable, "-m", "demucs", "-n", "htdemucs_6s", "-o", "stems", "source.wav"], cwd=R)
    beats = kick_grid(analyse("source.wav", "source_beats.json", R), stem_dir / "drums.wav")
    (R / "source_beats.json").write_text(json.dumps(beats, indent=1), encoding="utf-8")
    vocals = load_stereo(stem_dir / "vocals.wav")
    inst = sum(librosa.load(str(stem_dir / f"{k}.wav"), sr=22050, mono=True)[0]
               for k in ("other", "bass", "piano", "guitar") if (stem_dir / f"{k}.wav").exists())
    tonic, mode, conf = detect_key(inst, 22050)
    samples = pick_samples(vocals, SR, beats)
    if not samples:
        raise SystemExit("remix: no vocal phrase found in the recording (is it instrumental?)")
    (R / "samples").mkdir(exist_ok=True)
    for p in samples:
        sf.write(R / "samples" / f"{p['name']}.wav", cut(vocals, SR, p["start"], p["end"]).T, SR)
        print(f"  sample {p['name']}: bars {p['bar']}-{p['bar'] + p['bars'] - 1} "
              f"({p['start']:.2f}-{p['end']:.2f}s){' repeats x' + str(p['repeats']) if 'repeats' in p else ''}")
    info = {"bpm": round(beats["tempo_bpm"], 2), "key": key_name(tonic, mode), "tonic": tonic, "mode": mode,
            "key_confidence": conf, "beats_per_bar": beats.get("beats_per_bar", 4), "samples": samples,
            "duration": beats["duration"], "bars": len(beats["bars"])}
    (R / "samples.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    print(f"  source: {info['bpm']} BPM, {info['key']} (confidence {conf}), {len(beats['bars'])} bars")
    print("REMIX_INFO " + json.dumps({k: info[k] for k in ("bpm", "key", "duration", "bars")}), flush=True)


# ------------------------------------------------------------------ mix
def conform(path, out, tempo, semis):
    """Stretch (tempo factor >1 = faster) and pitch-shift a sample, keeping the voice's formants."""
    filt = f"rubberband=tempo={tempo:.5f}:pitch={2 ** (semis / 12):.5f}:formant=preserved:pitchq=quality"
    run(["ffmpeg", "-y", "-v", "error", "-i", path, "-af", filt, "-ar", SR, out])
    return load_stereo(out)


def tempo_factor(src_bpm, dst_bpm):
    """Stretch factor taking the source onto the backing's tempo; half / double time when that is closer."""
    r = dst_bpm / src_bpm
    return min((r, r * 2, r / 2), key=lambda x: abs(np.log(x)))


def section_kinds(secs):
    """What each section of the backing is, from its energy and place (an instrumental's section names say
    little): quiet first / last section = intro / outro, loud = chorus, very quiet in the middle = break, a
    verse right before a chorus = build-up ('pre'), else verse."""
    if not secs:
        return []
    e = [s["mean_energy"] for s in secs]
    hi = float(np.percentile(e, 60))
    kinds = []
    for i, s in enumerate(secs):
        n = s.get("n_bars", 0)
        if e[i] >= hi:
            k = "chorus"
        elif i == 0 and n >= 4:
            k = "intro"
        elif i == len(secs) - 1:
            k = "outro"
        elif e[i] < 0.6 * hi:
            k = "break"
        else:
            k = "verse"
        kinds.append(k)
    for i in range(len(kinds) - 1):
        if kinds[i] == "verse" and kinds[i + 1] == "chorus":
            kinds[i] = "pre"
    return kinds


def arrange(bbeats, samples):
    """[(sample name, backing bar index, mode)] by section: mode 'full' plays the sample from its bar on,
    'stutter' repeats the chop's first beat / half beat over one bar (build-ups and breaks)."""
    bars, secs = bbeats["bars"], bbeats["sections"]
    names = [s["name"] for s in samples]
    hook = "hook" if "hook" in names else names[0]
    phrases = [n for n in names if n.startswith("phrase")] or [hook]
    by_name = {s["name"]: s for s in samples}
    kinds = section_kinds(secs)
    print("  backing sections: " + ", ".join(f"{s.get('start_bar', 0)}+{s.get('n_bars', 0)} {k}"
                                             for s, k in zip(secs, kinds)))
    plan, k, nh = [], 0, 0
    for si, s in enumerate(secs):
        first = s.get("start_bar", 0)
        n = s.get("n_bars") or len([b for b in bars if b.get("section_index") == si])
        kind = kinds[si]
        last = si == len(secs) - 1
        blocks = list(range(first, first + n, 4))
        for bi, b0 in enumerate(blocks):
            room = first + n - b0
            if kind == "intro":   # the hook, muffled, in the last whole block before the song starts
                hb = by_name[hook]["bars"]
                if n >= 8 and b0 == first + ((n - hb) // 4) * 4:
                    plan.append((hook, b0, "filtered"))
            elif kind == "outro":
                if bi == 0 and room >= by_name[hook]["bars"]:
                    plan.append((hook, b0, "fade" if last else "full"))
            elif kind == "chorus":   # the hook on every block; every second one cut after 3 bars into a roll
                hb = by_name[hook]["bars"]
                for b in range(b0, min(b0 + 4, first + n), hb):
                    if first + n - b >= hb:
                        nh += 1
                        if hb == 4 and nh % 2 == 0 and "chop" in by_name:
                            plan.append((hook, b, "cut3"))
                            plan.append(("chop", b + 3, "stutter"))
                        else:
                            plan.append((hook, b, "full"))
            elif kind == "break":
                if bi % 2 == 1 and "chop" in by_name:
                    plan.append(("chop", b0 + min(3, room - 1), "stutter"))
            else:   # verse / pre-chorus: phrases on alternate blocks, stutter build at the end of a pre-chorus
                if bi % 2 == 0:
                    ph = phrases[k % len(phrases)]
                    k += 1
                    if room >= by_name[ph]["bars"]:
                        plan.append((ph, b0, "full"))
                if kind == "pre" and bi == len(blocks) - 1 and "chop" in by_name:
                    plan.append(("chop", first + n - 1, "stutter"))
    # a stutter must not sit on top of a phrase
    taken = {}
    out = []
    for name, b, mode in sorted(plan, key=lambda x: (x[1], x[2] == "stutter")):
        span = 1 if mode == "stutter" else 3 if mode == "cut3" else by_name[name]["bars"]
        if any(taken.get(x) for x in range(b, b + span)):
            continue
        for x in range(b, b + span):
            taken[x] = name
        out.append((name, b, mode))
    return out


def stutter(chop, beat_s, bar_s, sr):
    """One bar of the chop's first beat: quarters, then eighths, then sixteenths (a build-up roll)."""
    x = np.zeros((2, int(bar_s * sr) + 1))
    pattern = [(0, 1)] * 2 + [(2, 0.5)] * 2 + [(3, 0.25)] * 4
    pos = 0.0
    for _, length in pattern:
        n = int(length * beat_s * sr)
        piece = chop[:, :n].copy()
        f = min(int(0.004 * sr), piece.shape[1] // 4)
        if f:
            piece[:, -f:] *= np.linspace(1, 0, f)
        a = int(pos * sr)
        x[:, a:a + piece.shape[1]] += piece[:, :x.shape[1] - a]
        pos += length * beat_s
    return x


def lowpass(x, sr, cutoff=1200):
    from scipy.signal import butter, sosfilt
    return sosfilt(butter(4, cutoff, "low", fs=sr, output="sos"), x, axis=1)


def envelope(x, sr, attack=0.01, release=0.35):
    from scipy.signal import lfilter
    a = np.abs(x).max(axis=0)
    # peak follower: fast rise, slow fall (two one-pole filters, the slower one wins on the way down)
    up = lfilter([1 - np.exp(-1 / (attack * sr))], [1, -np.exp(-1 / (attack * sr))], a)
    down = lfilter([1 - np.exp(-1 / (release * sr))], [1, -np.exp(-1 / (release * sr))], a)
    return np.maximum(up, down)


def mix(args):
    info = json.loads((R / "samples.json").read_text(encoding="utf-8"))
    backing = Path(args.backing)
    kept = R / "backing.wav"
    if backing.resolve() != kept.resolve():
        run(["ffmpeg", "-y", "-v", "error", "-i", backing, "-ac", "2", "-ar", SR, kept])
    score = Path("analysis/score.abc")
    if score.exists():   # the backing's score has no vocals: keep it beside the remix, out of the song's analysis
        (R / "backing_score.abc").write_bytes(score.read_bytes())
        score.unlink()
    # the audio's own bar grid: YuE2 often plays a few bars more or less than its score (6 in the first test)
    bbeats = analyse("backing.wav", "backing_beats.json", R)
    bbeats = kick_grid(bbeats, kept, what="backing")   # instrumental: its low band is kick + bass
    tonic_b, mode_b, conf_b = detect_key(librosa.load(str(kept), sr=22050, mono=True)[0], 22050)
    bpm_b = bbeats["tempo_bpm"]
    tf = tempo_factor(info["bpm"], bpm_b)
    semis = semitone_shift((info["tonic"], info["mode"]), (tonic_b, mode_b)) if not args.no_pitch else 0
    print(f"  backing: {bpm_b:.2f} BPM, {key_name(tonic_b, mode_b)} (confidence {conf_b}); "
          f"samples x{tf:.4f} tempo, {semis:+d} semitones")
    (R / "conformed").mkdir(exist_ok=True)
    samples = {}
    for s in info["samples"]:
        y = conform(R / "samples" / f"{s['name']}.wav", R / "conformed" / f"{s['name']}.wav", tf, semis)
        samples[s["name"]] = (y, s["pre"] / tf)
    bars = {b["index"]: b for b in bbeats["bars"]}
    bpb = bbeats.get("beats_per_bar", 4)
    plan = arrange(bbeats, info["samples"])
    back = load_stereo(kept)
    voc = np.zeros_like(back)
    placed = []
    for name, bi, mode in plan:
        if bi not in bars:
            continue
        bar = bars[bi]
        bar_s = bar["end"] - bar["start"]
        y, pre = samples[name]
        if mode == "stutter":
            y, pre = stutter(y[:, int(pre * SR):], bar_s / bpb, bar_s, SR), 0.0
        elif mode == "cut3":
            n3 = int((pre + 3 * bar_s) * SR)
            y = y[:, :n3].copy()
            f = min(int(0.03 * SR), y.shape[1])
            y[:, -f:] *= np.linspace(1, 0, f)
        elif mode == "filtered":
            y = lowpass(y, SR) * 1.4
        elif mode == "fade":
            y = y * np.linspace(1, 0, y.shape[1]) ** 1.5
        a = int((bar["start"] - pre) * SR)
        if a < 0:
            y, a = y[:, -a:], 0
        n = min(y.shape[1], voc.shape[1] - a)
        if n <= 0:
            continue
        voc[:, a:a + n] += y[:, :n]
        placed.append({"sample": name, "bar": bi, "mode": mode, "t": round(bar["start"], 3)})
        print(f"  bar {bi:>3} {bar.get('section', ''):<10} {name:<8} {mode}")
    if not placed:
        raise SystemExit("remix: nothing placed (the backing has no bars?)")
    # level: the vocal (where it sings) about 3 dB over the backing; backing ducked under it
    act = np.abs(voc).max(axis=0) > 1e-3
    if act.any():
        rv = np.sqrt(np.mean(voc[:, act] ** 2))
        rb = np.sqrt(np.mean(back[:, act] ** 2)) + 1e-9
        voc *= (rb * 10 ** (3 / 20)) / (rv + 1e-9)
    env = envelope(voc, SR)
    env = env / (env.max() + 1e-9)
    back *= 1 - 0.35 * np.clip(env * 2, 0, 1)
    out = back + voc
    tmp = R / "mix_raw.wav"
    sf.write(tmp, (out / max(1.0, np.abs(out).max())).T, SR)
    sf.write(R / "vocals_placed.wav", voc.T * 0.5, SR)
    Path("audio").mkdir(exist_ok=True)
    run(["ffmpeg", "-y", "-v", "error", "-i", tmp, "-af", "loudnorm=I=-14:TP=-1:LRA=11", "-ar", SR,
         "audio/song.wav"])
    rep = {"source": {"bpm": info["bpm"], "key": info["key"]},
           "backing": {"bpm": round(bpm_b, 2), "key": key_name(tonic_b, mode_b)},
           "tempo_factor": round(tf, 5), "semitones": semis, "placed": placed}
    (R / "remix.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    print(f"  remix: {len(placed)} placements -> audio/song.wav")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prep")
    p.add_argument("--source", required=True)
    m = sub.add_parser("mix")
    m.add_argument("--backing", default="audio/song.wav")
    m.add_argument("--no-pitch", action="store_true", help="keep the samples' pitch")
    args = ap.parse_args()
    prep(args) if args.cmd == "prep" else mix(args)


if __name__ == "__main__":
    main()
