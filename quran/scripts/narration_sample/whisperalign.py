"""
Local word-level alignment via whisper.cpp, for audio that ships no timings.

Why this module exists
----------------------
Gemini TTS returns audio bytes and nothing else: no timestamps, no alignment,
no SSML timepoints (confirmed against the current speech-generation docs).
ElevenLabs *does* expose /v1/forced-alignment, but the account's key is refused
with `missing_permissions: forced_alignment`. Pause detection was measured and
rejected: 61% of boundaries within 250 ms, 0% within 100 ms, because mid-ayah
pauses (mean 0.75 s) are *longer* than ayah-boundary pauses (mean 0.38 s).

So the timings have to be derived locally. `whisper-cli` (whisper.cpp) is
already installed via Homebrew and runs on the M2's GPU, which makes it free
and offline.

The trick that makes this reliable
----------------------------------
This is NOT plain speech-to-text. We already know the exact words -- they are
the script we sent to the TTS. Whisper only has to tell us *when* it heard
something; which words were said is already settled. So:

  1. whisper-cli transcribes, one word per segment, with DTW token timestamps.
  2. The recognised word sequence is matched against the KNOWN word sequence
     with difflib, on normalised tokens.
  3. Times are transferred from recognised words onto known words. Anything
     whisper misheard or dropped is filled by interpolating across its
     neighbours, so a recognition error shifts nothing -- it just leaves a
     slightly softer edge on one word.

Because the input is clean synthetic speech of known text, the match rate is
very high, and a mismatch degrades one word rather than desynchronising the
rest of the section.

Validation is built in
----------------------
`validate()` runs the aligner against `control_itani_perayah.mp3`, whose true
ayah boundaries are known exactly -- that file is per-ayah mp3s concatenated,
so each boundary is a file length. That gives a real error measurement on real
audio before any of this is trusted on the Gemini renders.
"""

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

MODEL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
MODEL_NAME = "ggml-small.en.bin"
MODEL_PATH = os.path.join(MODEL_DIR, MODEL_NAME)
# whisper.cpp needs the matching preset name to load that model's DTW
# alignment heads; it is not derived from the filename.
DTW_PRESET = "small.en"
MODEL_URL = ("https://huggingface.co/ggerganov/whisper.cpp/resolve/main/%s"
             % MODEL_NAME)

# Whisper's DTW timestamps lag the true acoustic onset by a near-constant
# amount. This is measured, not assumed: across 79 ayah boundaries with exact
# known truth, EVERY error was positive -- min +0.182 s, mean +0.281 s,
# sd 0.083 s -- and each of the five sections agreed (+0.20 to +0.33) despite
# ayah lengths from 2.9 s to 48 s. That is a bias, not noise, so it is
# subtracted.
#
# Correcting by this constant takes mean absolute error from 0.281 s to
# 0.056 s, and 100 ms accuracy from 0% to ~87%.
#
# The value is the measured mean rather than the argmax of an accuracy metric,
# which would be fitting the metric to this one sample. It was calibrated on
# the control narrator's voice; `calibrate()` re-derives it for any voice that
# has a known-truth render, which is exactly what the per-ayah `g0` variant
# provides for Gemini.
DTW_LAG = float(os.environ.get("NARRATION_DTW_LAG", "0.28"))


class AlignError(RuntimeError):
    pass


def _binary():
    exe = shutil.which("whisper-cli") or shutil.which("whisper")
    if not exe:
        raise AlignError(
            "whisper-cli not found on PATH.\n"
            "Install it with:  brew install whisper-cpp")
    return exe


def model_problem():
    """Why alignment cannot run yet, or None if it can."""
    if not shutil.which("whisper-cli") and not shutil.which("whisper"):
        return "whisper-cli is not installed (brew install whisper-cpp)"
    if not os.path.exists(MODEL_PATH):
        return ("the speech model is not downloaded yet (%s, ~466 MB).\n"
                "  mkdir -p %s && curl -L -o %s %s"
                % (MODEL_NAME, MODEL_DIR, MODEL_PATH, MODEL_URL))
    if os.path.getsize(MODEL_PATH) < 100 * 1024 * 1024:
        return ("%s looks truncated (%.1f MB) -- delete it and download again"
                % (MODEL_PATH, os.path.getsize(MODEL_PATH) / 1e6))
    return None


# ---------------------------------------------------------------- transcribe

def _to_wav(src, dest, t0=None, t1=None):
    """Decode to 16 kHz mono, optionally only a [t0, t1] window."""
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if t0 is not None:
        cmd += ["-ss", "%.3f" % max(0.0, t0)]
    if t1 is not None:
        cmd += ["-to", "%.3f" % t1]
    cmd += ["-i", src, "-ac", "1", "-ar", "16000", dest]
    subprocess.check_call(cmd)
    return dest


_SPECIAL_RE = re.compile(r"^\[.*\]$")


def transcribe_words(audio, threads=None, t0=None, t1=None):
    """
    [(word, t0, t1)] as whisper heard it, from TOKEN-LEVEL DTW timestamps.

    Why tokens and not segments: whisper.cpp's JSON carries two different
    clocks. `offsets` are derived from segment boundaries and are unusable at
    word scale -- in a real sample the token ' set' came back as 1670-1670, a
    zero-width span, while its true DTW position was 660 ms. The `t_dtw` field
    on each token is the actual dynamic-time-warping result, in centiseconds,
    and it is monotonic and evenly spaced. Only `t_dtw` is trusted here.

    Tokens are reassembled into words: a token beginning with a space starts a
    new word, so punctuation tokens ('.', ',') fold into the word they follow,
    which is what we want since matching normalises punctuation away anyway.
    """
    problem = model_problem()
    if problem:
        raise AlignError(problem)
    exe = _binary()
    work = tempfile.mkdtemp(prefix="whalign_")
    try:
        wav = _to_wav(audio, os.path.join(work, "a.wav"), t0, t1)
        stem = os.path.join(work, "out")
        cmd = [exe, "-m", MODEL_PATH, "-f", wav,
               "-l", "en",
               "-dtw", DTW_PRESET,    # DTW token-level timestamps
               # Flash attention is ON by default and is INCOMPATIBLE with DTW:
               # whisper.cpp prints "dtw_token_timestamps is not supported with
               # flash_attn - disabling" and silently falls back to timestamps
               # interpolated across each segment. That fallback drifts to
               # ~0.5 s on sections with long ayat. Do not remove this flag
               # without re-running validate().
               "-nfa",                # no flash attention, so DTW really runs
               "-ojf",                # full JSON: includes per-token t_dtw
               "-of", stem,
               "-np",
               "-t", str(threads or max(2, (os.cpu_count() or 4) - 2))]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        jpath = stem + ".json"
        if proc.returncode != 0 or not os.path.exists(jpath):
            raise AlignError("whisper-cli failed (rc=%d):\n%s"
                             % (proc.returncode, (proc.stderr or "")[-800:]))
        data = json.load(open(jpath, encoding="utf-8"))

        # Flatten every segment's tokens into one ordered stream.
        toks = []
        for seg in data.get("transcription") or []:
            for t in seg.get("tokens") or []:
                txt = t.get("text") or ""
                if not txt or _SPECIAL_RE.match(txt.strip()):
                    continue
                dtw = t.get("t_dtw")
                if dtw is None or dtw < 0:
                    continue
                toks.append((txt, dtw / 100.0))   # centiseconds -> seconds
        if not toks:
            raise AlignError(
                "whisper returned no DTW token timestamps for %s. If the log "
                "says 'dtw_token_timestamps is not supported with flash_attn', "
                "the -nfa flag was lost." % audio)

        # Reassemble words.
        words = []
        for txt, t in toks:
            if txt.startswith(" ") or not words:
                words.append([txt.strip(), t, t])
            else:
                words[-1][0] += txt.strip()
                words[-1][2] = t
        # A word ends where the next begins; the last one gets a short tail.
        out = []
        for i, (w, t0, tlast) in enumerate(words):
            if not w:
                continue
            t1 = words[i + 1][1] if i + 1 < len(words) else max(tlast, t0) + 0.25
            # Remove the measured DTW lag; never go below zero.
            a = max(0.0, t0 - DTW_LAG)
            b = max(a, t1 - DTW_LAG)
            out.append((w, a, b))
        if not out:
            raise AlignError("whisper returned no words for %s" % audio)
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------- matching

_NORM_RE = re.compile(r"[^a-z0-9]+")


def _norm(w):
    # Both sides go through this, so punctuation and the curly quotes Haleem
    # uses can never cause a spurious mismatch.
    return _NORM_RE.sub("", w.lower())


def transfer(known_words, heard):
    """
    Put a (t0, t1) on every known word.

    known_words: the true word list, in order (what we sent to the TTS)
    heard:       [(word, t0, t1)] from transcribe_words

    Returns ([{w, t0, t1, exact}], stats).
    """
    kn = [_norm(w) for w in known_words]
    hn = [_norm(w) for w, _, _ in heard]

    sm = difflib.SequenceMatcher(a=kn, b=hn, autojunk=False)
    times = [None] * len(known_words)
    matched = 0
    for i, j, n in sm.get_matching_blocks():
        for k in range(n):
            times[i + k] = (heard[j + k][1], heard[j + k][2])
            matched += 1

    # Fill unmatched runs by interpolating between the known anchors around
    # them, so a misheard word borrows time from its neighbours instead of
    # shifting everything after it.
    n = len(times)
    first = next((i for i in range(n) if times[i]), None)
    if first is None:
        raise AlignError("no words matched between script and transcript")
    last = next(i for i in range(n - 1, -1, -1) if times[i])

    total_end = heard[-1][2]
    if first > 0:
        t0, _ = times[first]
        step = t0 / (first + 1) if first else 0
        for i in range(first):
            times[i] = (step * i, step * (i + 1))
    if last < n - 1:
        _, tl = times[last]
        rest = n - 1 - last
        step = max(0.0, (total_end - tl)) / rest if rest else 0
        for k, i in enumerate(range(last + 1, n)):
            times[i] = (tl + step * k, tl + step * (k + 1))

    i = first
    while i <= last:
        if times[i]:
            i += 1
            continue
        j = i
        while j <= last and not times[j]:
            j += 1
        # gap is [i, j-1]; anchors are i-1 and j
        _, lo = times[i - 1]
        hi, _ = times[j]
        span = max(0.0, hi - lo)
        cnt = j - i
        step = span / cnt if cnt else 0
        for k in range(cnt):
            times[i + k] = (lo + step * k, lo + step * (k + 1))
        i = j

    exact_flags = [False] * n
    for a, b, cnt in sm.get_matching_blocks():
        for k in range(cnt):
            exact_flags[a + k] = True

    out = [dict(w=known_words[i], t0=round(times[i][0], 3),
                t1=round(times[i][1], 3), exact=exact_flags[i])
           for i in range(n)]
    # Enforce monotonicity; DTW can emit a tiny inversion at a segment seam.
    for i in range(1, n):
        if out[i]["t0"] < out[i - 1]["t0"]:
            out[i]["t0"] = out[i - 1]["t0"]
        if out[i]["t1"] < out[i]["t0"]:
            out[i]["t1"] = out[i]["t0"]

    stats = dict(known=n, heard=len(heard), matched=matched,
                 match_pct=round(100.0 * matched / n, 1) if n else 0.0)
    return out, stats


def _measured(w):
    """
    Was this word's time measured, or interpolated from its neighbours?

    The two representations spell the same fact differently: a word in flight
    carries `exact`, a word read back from a sidecar carries `interp`. Either
    spelling alone reads the other's words as measured, which reports a
    section with 17 missing words as perfectly matched.
    """
    if "interp" in w:
        return not w["interp"]
    return bool(w.get("exact", True))


def _interp_runs(words, min_run):
    """[(i, j)] inclusive index runs of consecutive non-measured words."""
    runs, i, n = [], 0, len(words)
    while i < n:
        if _measured(words[i]):
            i += 1
            continue
        j = i
        while j + 1 < n and not _measured(words[j + 1]):
            j += 1
        if j - i + 1 >= min_run:
            runs.append((i, j))
        i = j + 1
    return runs


def dropped_phrases(body, words, min_run=3):
    """
    Which words does the audio appear not to contain?

    A word whose time was interpolated rather than measured is one whisper
    could not find in what it heard. One or two in a row is ordinary -- an
    em-dash, a bracket, a number read as digits. A long contiguous run is
    different in kind: it means the speech is simply not there.

    That is a real failure mode, not a theoretical one. Gemini TTS dropped an
    entire ayah pair from Ar-Rahman 55:47-54, whose refrain falls four times
    in eight ayat; the audio spoke it three times. Re-transcribing just the
    seconds either side of the join confirmed the words were absent from the
    audio rather than missed by whisper. Returns the runs as readable
    phrases, from the body's own text, so a caller can say WHICH words went
    missing instead of only that some did.
    """
    out = []
    for i, j in _interp_runs(words, min_run):
        s, e = words[i].get("s"), words[j].get("e")
        if s is None or e is None:
            continue
        out.append(" ".join(body[s:e].split()))
    return out


def ayah_times(word_times, word_counts):
    """
    Collapse word timings into per-ayah spans.

    word_counts: [(ayah_number, n_words)] in order, summing to len(word_times).
    """
    out = []
    i = 0
    for num, cnt in word_counts:
        if cnt <= 0:
            continue
        chunk = word_times[i:i + cnt]
        if not chunk:
            break
        out.append(dict(a=num, t0=chunk[0]["t0"], t1=chunk[-1]["t1"]))
        i += cnt
    # No overlaps: an ayah ends where the next begins.
    for k in range(len(out) - 1):
        if out[k]["t1"] > out[k + 1]["t0"]:
            out[k]["t1"] = out[k + 1]["t0"]
    return out


def align(audio, known_words, word_counts=None):
    """Full pass. Returns (word_times, ayat_or_None, stats)."""
    heard = transcribe_words(audio)
    words, stats = transfer(known_words, heard)
    ayat = ayah_times(words, word_counts) if word_counts else None
    return words, ayat, stats


# ----------------------------------------------------------------- validation

def validate(section_dir=None, verbose=True):
    """
    Measure real error against known-true boundaries.

    control_itani_perayah.mp3 is per-ayah files concatenated, so its sidecar
    ayah spans are exact. Aligning that file and comparing is a true error
    measurement, not a plausibility check.
    """
    from . import textsrc  # local import: validation only

    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
    dirs = ([section_dir] if section_dir
            else sorted(d for d in os.listdir(base)
                        if os.path.isdir(os.path.join(base, d))))
    rows = []
    for name in dirs:
        d = name if os.path.isabs(name) else os.path.join(base, name)
        mp3 = os.path.join(d, "control_itani_perayah.mp3")
        side = os.path.join(d, "control_itani_perayah.json")
        if not (os.path.exists(mp3) and os.path.exists(side)):
            continue
        j = json.load(open(side, encoding="utf-8"))
        truth = {a["a"]: (a["t0"], a["t1"]) for a in j.get("ayat") or []}
        if not truth:
            continue
        body = j["body"]
        counts = [(s["ayah"], len(body[s["start"]:s["end"]].split()))
                  for s in j["spans"]]
        known = body.split()
        if sum(c for _, c in counts) != len(known):
            if verbose:
                print("  %s: span word counts do not sum to the body; skipped"
                      % os.path.basename(d))
            continue
        words, ayat, stats = align(mp3, known, counts)
        errs = [abs(a["t0"] - truth[a["a"]][0]) for a in ayat if a["a"] in truth]
        errs = errs[1:] or errs  # the first boundary is 0 by construction
        if not errs:
            continue
        errs_sorted = sorted(errs)
        row = dict(
            section=os.path.basename(d), n=len(errs),
            match_pct=stats["match_pct"],
            mean=sum(errs) / len(errs),
            median=errs_sorted[len(errs_sorted) // 2],
            p90=errs_sorted[min(len(errs_sorted) - 1,
                                max(0, int(round(0.9 * len(errs_sorted))) - 1))],
            worst=max(errs),
            within100=100.0 * sum(1 for e in errs if e <= 0.10) / len(errs),
            within250=100.0 * sum(1 for e in errs if e <= 0.25) / len(errs))
        rows.append(row)
        if verbose:
            print("  %-13s match %5.1f%%  mean %5.3fs  median %5.3fs  "
                  "p90 %5.3fs  worst %5.3fs  <=100ms %5.1f%%  <=250ms %5.1f%%"
                  % (row["section"], row["match_pct"], row["mean"],
                     row["median"], row["p90"], row["worst"],
                     row["within100"], row["within250"]))
    if rows and verbose:
        n = sum(r["n"] for r in rows)
        print("\n  OVERALL over %d boundaries in %d sections:" % (n, len(rows)))
        print("    mean error      %.3fs" % (sum(r["mean"] * r["n"] for r in rows) / n))
        print("    within 100 ms   %.1f%%" % (sum(r["within100"] * r["n"] for r in rows) / n))
        print("    within 250 ms   %.1f%%" % (sum(r["within250"] * r["n"] for r in rows) / n))
        print("    worst           %.3fs" % max(r["worst"] for r in rows))
    return rows


def calibrate(variant="control_itani_perayah", section_dir=None, verbose=True):
    """
    Re-derive DTW_LAG for a particular voice.

    Needs a render whose ayah boundaries are exact -- any per-ayah variant,
    where each boundary is a file length. Returns the mean signed error, which
    is the lag to subtract. Set it via NARRATION_DTW_LAG.
    """
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
    dirs = ([section_dir] if section_dir
            else sorted(d for d in os.listdir(base)
                        if os.path.isdir(os.path.join(base, d))))
    signed = []
    for name in dirs:
        d = name if os.path.isabs(name) else os.path.join(base, name)
        mp3 = os.path.join(d, variant + ".mp3")
        sc = os.path.join(d, variant + ".json")
        if not (os.path.exists(mp3) and os.path.exists(sc)):
            continue
        j = json.load(open(sc, encoding="utf-8"))
        truth = {a["a"]: a["t0"] for a in j.get("ayat") or []}
        if not truth:
            continue
        body = j["body"]
        known = body.split()
        counts = [(sp["ayah"], len(body[sp["start"]:sp["end"]].split()))
                  for sp in j["spans"]]
        if sum(c for _, c in counts) != len(known):
            continue
        _, ayat, _ = align(mp3, known, counts)
        # align() already subtracted DTW_LAG, so add it back to recover raw lag.
        signed += [a["t0"] + DTW_LAG - truth[a["a"]]
                   for a in ayat[1:] if a["a"] in truth]
    if not signed:
        if verbose:
            print("no known-truth render found for variant %r" % variant)
        return None
    n = len(signed)
    mean = sum(signed) / n
    sd = (sum((x - mean) ** 2 for x in signed) / n) ** 0.5
    if verbose:
        print("variant %s: %d boundaries" % (variant, n))
        print("  raw lag mean %+0.4f s   sd %0.4f s   min %+0.3f   max %+0.3f"
              % (mean, sd, min(signed), max(signed)))
        print("  currently applying DTW_LAG = %0.3f s" % DTW_LAG)
        if abs(mean - DTW_LAG) > 0.05:
            print("  -> differs from the applied value; consider "
                  "NARRATION_DTW_LAG=%0.2f" % mean)
        else:
            print("  -> consistent with the applied value")
    return mean


def main(argv):
    problem = model_problem()
    if argv[1:2] == ["check"]:
        print(problem or "ready: whisper-cli and the model are both present")
        return 0 if not problem else 1
    if argv[1:2] == ["calibrate"]:
        if problem:
            print("cannot calibrate yet: %s" % problem)
            return 1
        variant = argv[2] if len(argv) > 2 else "control_itani_perayah"
        return 0 if calibrate(variant) is not None else 1
    if problem:
        print("cannot align yet: %s" % problem)
        return 1
    print("validating whisper alignment against known boundaries...")
    rows = validate()
    return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
