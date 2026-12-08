"""
Measure the two things "deep" and "monotone" actually mean, so voice choice
stops being a matter of opinion.

  depth       -> median fundamental frequency (F0) in Hz. Lower = deeper.
  monotone-ness -> how much F0 moves, measured in SEMITONES, not Hz.

Semitones matter. Pitch perception is logarithmic: a 20 Hz wobble on an 80 Hz
voice is a wide, sonorous swell, while the same 20 Hz on a 200 Hz voice is
barely a third of the movement. Reporting Hz spread would make deep voices look
flat purely for being deep, which is exactly the wrong answer to the question
being asked.

Rules of thumb for read prose, F0 sd in semitones:
    < 1.5  flat; reads as robotic
  1.5-2.5  plain, serviceable narration
  2.5-4.0  engaged, expressive narration
    > 4.5  theatrical; too much for scripture

No third-party dependencies: ffmpeg decodes, and the autocorrelation inner loop
is `sum(map(mul, ...))`, which runs in C and makes pure Python fast enough
(~1s per minute of audio).
"""

import array
import json
import math
import operator
import os
import statistics
import subprocess
import sys

SR = 4000            # F0 of a male voice sits in 60-200 Hz; 4 kHz is ample
FRAME = 0.050        # 50 ms: >= 3 periods even at 60 Hz
HOP = 0.020
FMIN, FMAX = 55.0, 320.0
VOICED_R = 0.30      # normalised autocorrelation peak needed to call it voiced


def pcm(path, sr=SR):
    """Decode anything ffmpeg reads to mono 16-bit PCM at sr."""
    raw = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(sr),
         "-f", "s16le", "-"], stderr=subprocess.DEVNULL)
    a = array.array("h")
    a.frombytes(raw)
    return a


def _track_range(s, sr, lo_hz, hi_hz):
    """One autocorrelation pass over a fixed F0 search band."""
    n, hop = int(FRAME * sr), int(HOP * sr)
    lo, hi = max(2, int(sr / hi_hz)), int(sr / lo_hz)
    if len(s) < n or hi <= lo:
        return []
    rms_all = math.sqrt(sum(x * x for x in s) / float(len(s))) or 1.0
    floor = (0.1 * rms_all) ** 2 * n

    out = []
    for start in range(0, len(s) - n, hop):
        fr = s[start:start + n]
        m = sum(fr) / float(n)
        fr = [x - m for x in fr]
        e0 = sum(map(operator.mul, fr, fr))
        if e0 < floor:
            out.append(None)
            continue
        best, bestv, corr = 0, 0.0, {}
        for lag in range(lo, hi + 1):
            v = sum(map(operator.mul, fr[:n - lag], fr[lag:]))
            corr[lag] = v
            if v > bestv:
                bestv, best = v, lag
        if not best or bestv / e0 < VOICED_R:
            out.append(None)
            continue
        half = best // 2
        if half >= lo and corr.get(half, 0.0) > 0.80 * bestv:
            best, bestv = half, corr[half]
        y0, y2 = corr.get(best - 1, bestv), corr.get(best + 1, bestv)
        denom = y0 - 2 * bestv + y2
        delta = max(-0.5, min(0.5, 0.5 * (y0 - y2) / denom)) if denom else 0.0
        out.append(sr / (best + delta))
    return out


def _median_filter(track, k=5):
    """
    Smooth isolated octave jumps out of the track.

    An octave error is a single frame 12 semitones off its neighbours. Left in,
    each one contributes ~12 st of deviation and wrecks any spread statistic --
    which is exactly how a first attempt reported 6.9 st of sd on ordinary read
    prose. A short median window removes them while leaving real contours,
    because real F0 movement is continuous across 20 ms frames.
    """
    out = list(track)
    half = k // 2
    for i in range(len(track)):
        if track[i] is None:
            continue
        win = [t for t in track[max(0, i - half):i + half + 1] if t]
        if win:
            out[i] = statistics.median(win)
    return out


def f0_track(s, sr=SR):
    """
    F0 per frame, octave-robust.

    Two passes. The first uses the full 55-320 Hz band only to locate the
    speaker. The second re-tracks inside +/- an octave of that estimate, which
    makes a halving or doubling error *unrepresentable* rather than merely
    unlikely -- a far stronger guarantee than inspecting each peak for its
    subharmonic, which is what the first version did and which let octave
    errors through whenever the subharmonic peak was weak.
    """
    rough = [f for f in _track_range(s, sr, FMIN, FMAX) if f]
    if len(rough) < 20:
        return []
    centre = statistics.median(rough)
    lo_hz = max(FMIN, centre / 1.7)
    hi_hz = min(FMAX, centre * 1.7)
    return _median_filter(_track_range(s, sr, lo_hz, hi_hz))


def loudness(path, win=0.20, sr=16000):
    """
    Dynamic range: does the voice change VOLUME?

    This is in here because it turned out to be the metric that explained the
    monotone complaint, after three pitch-based explanations failed. The
    narration that shipped moved through 15.4 dB where every fresh render moved
    through 21.7-25.8 dB: its pitch moved, its volume did not. A listener calls
    that flat. Pitch statistics alone will not catch it, so they are not enough
    on their own.

    Frames more than 35 dB below peak are dropped as silence rather than
    counted as quiet speech, which would otherwise inflate the range for any
    render that simply has longer pauses.
    """
    raw = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(sr),
         "-f", "s16le", "-"], stderr=subprocess.DEVNULL)
    a = array.array("h")
    a.frombytes(raw)
    n = int(win * sr)
    db = []
    for i in range(0, len(a) - n, n):
        fr = a[i:i + n]
        r = math.sqrt(sum(x * x for x in fr) / float(n))
        if r > 1:
            db.append(20 * math.log10(r / 32768.0))
    if len(db) < 10:
        return None
    speech = sorted(d for d in db if d > max(db) - 35)
    def pct(q):
        return speech[min(len(speech) - 1, max(0, int(q * len(speech)) - 1))]
    return dict(loud_sd=statistics.pstdev(speech),
                loud_range=pct(0.95) - pct(0.05))


def measure(path):
    """depth + expressiveness + dynamic range for one audio file."""
    track = f0_track(pcm(path))
    vals = [f for f in track if f]
    if len(vals) < 20:
        return None
    med = statistics.median(vals)

    # Separate INTONATION from CREAK. A single sd over the raw track conflates
    # two things that sound nothing alike: slow, phrase-scale F0 movement, which
    # is what a listener hears as expressive, and fast frame-to-frame
    # perturbation, which is vocal fry and reads as gravel. Deep voices creak
    # near the bottom of their range, so the raw sd flatters them -- a voice can
    # post a high sd and still sound utterly flat. Smoothing over 240 ms (12
    # frames) keeps intonation and discards jitter; the residual IS the jitter.
    sm = _median_filter(track, k=13)
    pairs = [(a, b) for a, b in zip(track, sm) if a and b]
    slow = [12.0 * math.log(b / med, 2) for _a, b in pairs]
    resid = [12.0 * math.log(a / b, 2) for a, b in pairs]

    semis = sorted(12.0 * math.log(f / med, 2) for f in vals)
    def pct(p):
        return semis[min(len(semis) - 1, max(0, int(round(p * len(semis))) - 1))]
    ld = loudness(path) or dict(loud_sd=0.0, loud_range=0.0)
    return dict(
        file=os.path.basename(path),
        loud_sd=ld["loud_sd"], loud_range=ld["loud_range"],
        median_hz=med,
        low_hz=statistics.median(sorted(vals)[:max(1, len(vals) // 10)]),
        sd_semitones=statistics.pstdev(semis),
        sd_slow=statistics.pstdev(slow) if len(slow) > 1 else 0.0,
        jitter=statistics.pstdev(resid) if len(resid) > 1 else 0.0,
        range_10_90=pct(0.90) - pct(0.10),
        voiced_pct=100.0 * len(vals) / len(track),
        frames=len(track),
    )


def selftest():
    """
    Validate the tracker against signals of known frequency AND known spread
    before trusting it on speech. A pitch number nobody checked is just a
    number -- and the first version of this module passed a median-only check
    while reporting spreads that were physically impossible.
    """
    import tempfile
    ok = True
    for hz in (80, 110, 150, 220):
        fd, wav = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        subprocess.check_call(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
             "-i", "sine=frequency=%d:duration=3" % hz, wav],
            stderr=subprocess.DEVNULL)
        got = measure(wav)
        os.unlink(wav)
        err = abs(got["median_hz"] - hz) / hz * 100
        flag = "ok" if err < 2.0 else "FAIL"
        if err >= 2.0:
            ok = False
        print("  %3d Hz tone -> %7.2f Hz  (%.2f%% error, sd %.3f st)  %s"
              % (hz, got["median_hz"], err, got["sd_semitones"], flag))
    # Known spread: three equal thirds at 90 / 100 / 110 Hz.
    # median = 100 Hz; semitones = -1.82, 0, +1.65 -> sd 1.42, p10-90 3.47
    import tempfile
    d = tempfile.mkdtemp()
    parts = []
    for hz in (90, 100, 110):
        f = os.path.join(d, "%d.wav" % hz)
        subprocess.check_call(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
             "-i", "sine=frequency=%d:duration=2" % hz, f],
            stderr=subprocess.DEVNULL)
        parts.append(f)
    lst = os.path.join(d, "list.txt")
    with open(lst, "w") as fh:
        for f in parts:
            fh.write("file '%s'\n" % f)
    joined = os.path.join(d, "joined.wav")
    subprocess.check_call(["ffmpeg", "-v", "error", "-y", "-f", "concat",
                           "-safe", "0", "-i", lst, "-c", "copy", joined],
                          stderr=subprocess.DEVNULL)
    g = measure(joined)
    for f in parts + [lst, joined]:
        os.unlink(f)
    os.rmdir(d)
    print("  90/100/110 Hz steps -> median %.1f Hz (want 100), sd %.2f st "
          "(want 1.42), p10-90 %.2f st (want 3.47)"
          % (g["median_hz"], g["sd_semitones"], g["range_10_90"]))
    if abs(g["median_hz"] - 100) > 2 or abs(g["sd_semitones"] - 1.42) > 0.35:
        ok = False
        print("    FAIL: spread measurement is not trustworthy")
    print("  selftest %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


# --------------------------------------------------------------- contours ----

def _resample(vals, n=10):
    """Time-normalise a contour to n points so ayat of different length compare."""
    if len(vals) < 2:
        return None
    out = []
    for i in range(n):
        x = i * (len(vals) - 1) / float(n - 1)
        lo = int(x)
        hi = min(len(vals) - 1, lo + 1)
        out.append(vals[lo] + (vals[hi] - vals[lo]) * (x - lo))
    return out


def _pearson(a, b):
    ma, mb = statistics.mean(a), statistics.mean(b)
    da = [x - ma for x in a]
    db = [x - mb for x in b]
    na = math.sqrt(sum(x * x for x in da))
    nb = math.sqrt(sum(x * x for x in db))
    if not na or not nb:
        return 0.0
    return sum(x * y for x, y in zip(da, db)) / (na * nb)


def contours(audio, sidecar):
    """
    Is every ayah delivered the SAME WAY?

    This is the metric that matters for the monotone complaint, and it is not
    F0 spread. A voice can swing widely inside each sentence and still feel
    mechanical if every sentence swings identically -- same onset pitch, same
    arc, same terminal fall. Perceptual monotony is PREDICTABILITY, not narrow
    range, and per-ayah rendering manufactures predictability by construction:
    each file is generated with no knowledge of its neighbours, so each one
    starts from the model's default register and closes with a full stop.

      onset sd / final sd  (semitones) -- how much ayah starts and ends vary.
                           Near zero means the voice resets every time.
      contour r            -- mean pairwise correlation of time-normalised
                           contours. Near 1.0 means one shape, repeated.
    """
    j = json.load(open(sidecar, encoding="utf-8"))
    spans = [(a["a"], a["t0"], a["t1"]) for a in j.get("ayat", [])
             if a.get("t0") is not None and a.get("t1") is not None]
    if len(spans) < 3:
        return None
    track = f0_track(pcm(audio))
    allv = [f for f in track if f]
    if not allv:
        return None
    gmed = statistics.median(allv)

    onsets, finals, shapes = [], [], []
    for _num, t0, t1 in spans:
        i0 = int(t0 / HOP)
        i1 = min(len(track), int(t1 / HOP))
        seg = [f for f in track[i0:i1] if f]
        if len(seg) < 8:
            continue
        edge = max(3, len(seg) // 8)
        onsets.append(12.0 * math.log(statistics.median(seg[:edge]) / gmed, 2))
        finals.append(12.0 * math.log(statistics.median(seg[-edge:]) / gmed, 2))
        smed = statistics.median(seg)
        rs = _resample([12.0 * math.log(f / smed, 2) for f in seg])
        if rs:
            shapes.append(rs)

    rs_pairs = [_pearson(shapes[i], shapes[k])
                for i in range(len(shapes)) for k in range(i + 1, len(shapes))]
    return dict(
        file=os.path.basename(audio),
        n_ayat=len(onsets),
        onset_sd=statistics.pstdev(onsets) if len(onsets) > 1 else 0.0,
        final_sd=statistics.pstdev(finals) if len(finals) > 1 else 0.0,
        contour_r=statistics.mean(rs_pairs) if rs_pairs else 0.0,
    )


CHDR = ("%-30s %6s %10s %10s %10s"
        % ("file", "ayat", "onset sd", "final sd", "contour r"))


def crow(c):
    return ("%-30s %6d %9.2f %10.2f %10.2f"
            % (c["file"][:30], c["n_ayat"], c["onset_sd"], c["final_sd"],
               c["contour_r"]))


HDR = ("%-40s %7s %8s %7s %9s %9s"
       % ("file", "med Hz", "INTONE", "jitter", "loud sd", "loud rng"))


def row(m):
    return ("%-40s %7.1f %8.2f %7.2f %9.2f %9.2f"
            % (m["file"][:40], m["median_hz"], m["sd_slow"], m["jitter"],
               m["loud_sd"], m["loud_range"]))


def main(argv):
    if not argv or argv[0] == "selftest":
        return selftest()
    if argv[0] == "contours":
        print(CHDR)
        for pair in argv[1:]:
            audio, sidecar = pair.split("=", 1)
            c = contours(audio, sidecar)
            print(crow(c) if c else "%-30s (not enough ayat)" % audio)
        return 0
    print(HDR)
    for p in argv:
        m = measure(p)
        print(row(m) if m else "%-46s  (too little voiced audio)" % os.path.basename(p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
