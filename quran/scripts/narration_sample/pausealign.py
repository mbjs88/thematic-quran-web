"""
Ayah timings from pause detection -- no ML, no extra dependencies.

Gemini TTS returns audio bytes and nothing else: no timestamps, no alignment.
But we control the script, so we can put a deliberate marker between ayat
(`<long pause>`) and then find those pauses in the rendered audio with ffmpeg.
That recovers ayah-level timings for free.

This is deliberately NOT word-level. It exists so the narration work can ship
without first solving forced alignment: it reproduces exactly the granularity
the site highlights at today, while the section is still rendered as one
prosodic arc.

The honest limit: it depends on the model actually honouring the pause marker,
and on no natural pause inside an ayah being longer than the inter-ayah one.
`validate()` measures both against audio whose true boundaries are known.
"""

import json
import re
import subprocess


def detect_silences(path, noise_db=-35.0, min_dur=0.25):
    """[(start, end)] of every silence ffmpeg can find, in seconds."""
    proc = subprocess.run(
        ["ffmpeg", "-nostats", "-hide_banner", "-i", path,
         "-af", "silencedetect=noise=%ddB:d=%s" % (int(noise_db), min_dur),
         "-f", "null", "-"],
        stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
    )
    text = proc.stderr.decode("utf-8", "replace")
    starts = [float(m) for m in re.findall(r"silence_start:\s*([0-9.]+)", text)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*([0-9.]+)", text)]
    out = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else None
        out.append((s, e if e is not None else s))
    return out


def duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path])
    return float(out.strip())


def boundaries_from_pauses(path, weights, noise_db=-35.0, min_dur=0.20,
                           length_bonus=0.6):
    """
    Choose ayah boundaries by matching silences against EXPECTED positions.

    The naive heuristic -- take the N longest silences -- does not work. Measured
    on the shipped audio, mid-ayah pauses average 0.75 s while ayah-boundary gaps
    average 0.38 s, so "longest" reliably picks the wrong gaps.

    What does work: we know each ayah's word count, so we know roughly what
    fraction of the section each ayah should occupy. Position is then the strong
    signal and silence length is only a tiebreaker. This is a dynamic program
    over (boundary, candidate silence) that keeps the assignment monotonic.

    `weights` is a per-ayah weight (word counts); len(weights) == number of ayat.
    """
    total = duration(path)
    sil = [(s0, e0) for (s0, e0) in detect_silences(path, noise_db, min_dur) if e0 > s0]
    inner = [(s0, e0) for (s0, e0) in sil if s0 > 0.15 and e0 < total - 0.15]

    n = len(weights)
    need = n - 1
    if need <= 0:
        return [0.0, total], dict(total=total, silences_found=len(sil),
                                  inner=len(inner), chosen=0, needed=0)

    # Expected boundary times from cumulative word share.
    tw = float(sum(weights)) or 1.0
    expected, acc = [], 0.0
    for w in weights[:-1]:
        acc += w
        expected.append(acc / tw * total)

    cands = [((s0 + e0) / 2.0, e0 - s0) for (s0, e0) in inner]
    if len(cands) < need:
        # Not enough silences: fall back to proportional split.
        return [0.0] + expected + [total], dict(
            total=total, silences_found=len(sil), inner=len(inner),
            chosen=0, needed=need, fallback="proportional")

    m = len(cands)
    INF = float("inf")
    # dp[i][j] = best cost assigning boundary i to candidate j
    dp = [[INF] * m for _ in range(need)]
    back = [[-1] * m for _ in range(need)]
    for j, (t, ln) in enumerate(cands):
        dp[0][j] = abs(t - expected[0]) - length_bonus * ln
    for i in range(1, need):
        best_prev, best_j = INF, -1
        for j, (t, ln) in enumerate(cands):
            if j > 0 and dp[i - 1][j - 1] < best_prev:
                best_prev, best_j = dp[i - 1][j - 1], j - 1
            if best_j < 0:
                continue
            dp[i][j] = best_prev + abs(t - expected[i]) - length_bonus * ln
            back[i][j] = best_j
    endj = min(range(m), key=lambda j: dp[need - 1][j])
    picks, j = [], endj
    for i in range(need - 1, -1, -1):
        picks.append(cands[j][0])
        j = back[i][j]
        if j < 0 and i > 0:
            break
    picks.reverse()
    if len(picks) != need:
        return [0.0] + expected + [total], dict(
            total=total, silences_found=len(sil), inner=len(inner),
            chosen=len(picks), needed=need, fallback="proportional")
    return [0.0] + picks + [total], dict(
        total=total, silences_found=len(sil), inner=len(inner),
        chosen=len(picks), needed=need)


def sidecar_from_pauses(path, ayah_numbers, weights, **kw):
    edges, info = boundaries_from_pauses(path, weights, **kw)
    if len(edges) != len(ayah_numbers) + 1:
        raise RuntimeError("pause detection found %d boundaries, need %d"
                           % (len(edges) - 1, len(ayah_numbers) - 1))
    ayat = [dict(a=n, t0=round(edges[i], 3), t1=round(edges[i + 1], 3))
            for i, n in enumerate(ayah_numbers)]
    return dict(exact_alignment=False, unplaced_characters=0, char_count=0,
                ayat=ayat, words=[], pause_detection=info)


def validate(path, true_edges, weights, noise_db=-35.0, min_dur=0.20, **kw):
    """
    Error against boundaries we already know.

    The per-ayah control tracks are concatenations, so their true ayah
    boundaries are exactly the cumulative file durations -- free ground truth
    for measuring whether this approach is good enough.
    """
    got, info = boundaries_from_pauses(path, weights, noise_db, min_dur, **kw)
    errs = [abs(g - t) for g, t in zip(got[1:-1], true_edges[1:-1])]
    errs_sorted = sorted(errs)
    return dict(
        n_boundaries=len(errs),
        mean_ms=round(sum(errs) / len(errs) * 1000, 1) if errs else None,
        median_ms=round(errs_sorted[len(errs_sorted) // 2] * 1000, 1) if errs else None,
        p90_ms=round(errs_sorted[int(0.9 * (len(errs_sorted) - 1))] * 1000, 1) if errs else None,
        max_ms=round(max(errs) * 1000, 1) if errs else None,
        within_100ms=sum(1 for e in errs if e <= 0.100),
        within_250ms=sum(1 for e in errs if e <= 0.250),
        info=info,
    )
