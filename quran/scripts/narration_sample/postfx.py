"""
Audio post-processing applied to a render before anything measures or aligns it.

Order matters. The pitch shift runs BEFORE forced alignment, never after. The
`tape` method restores duration with atempo, which lands within 0.008% (13 ms
over 163 s) -- comfortably inside the aligner's own 0.060 s mean error, so
aligning first and shifting afterwards would very probably be fine. "Very
probably fine" is not a property worth building on when the alternative is
exact by construction and costs nothing: align whatever audio actually ships.
"""

import os
import subprocess


def shift(src, dest, semitones, method="tape", sr=24000):
    """
    Lower (or raise) pitch by `semitones` without changing duration.

    "tape"       resamples, so formants move WITH the pitch -- the speaker
                 sounds like a physically larger person. Perceived depth is as
                 much formants as F0, so this is usually the more convincing
                 way to sound deeper, despite being the cruder operation.
    "rubberband" shifts F0 but holds formants: the same speaker pitching down.
                 Exact on duration, but at large shifts reads as someone
                 straining for the bottom of their range.

    Both undershoot large requested shifts by 0.5-1.5 semitones, so verify with
    prosody.measure() rather than trusting the arithmetic.
    """
    r = 2.0 ** (semitones / 12.0)          # < 1 lowers
    if method == "rubberband":
        af = "rubberband=pitch=%.6f" % r
    elif method == "tape":
        af = "asetrate=%d,aresample=%d,atempo=%.6f" % (int(sr * r), sr, 1.0 / r)
    else:
        raise ValueError("method must be 'tape' or 'rubberband', got %r" % method)
    subprocess.check_call(
        ["ffmpeg", "-v", "error", "-y", "-i", src, "-af", af,
         "-ar", str(sr), "-b:a", "128k", dest], stderr=subprocess.DEVNULL)
    return dest


def shift_to(src, dest, target_hz, method="tape", tol=0.25, max_iter=3):
    """
    Shift pitch until the render's median F0 lands on `target_hz`.

    A FIXED offset does not give consistent depth, which is the mistake this
    replaces. The same voice reading different passages comes back at
    different pitches -- measured across five sections it ranged 83.0 to
    92.2 Hz, 1.8 semitones, so one -0.8 st offset landed some sections 7 Hz
    above target. Over 1,222 sections that is audible drift between
    neighbouring sections of the same surah.

    `tol` is deliberately tight. At 0.5 st, two Ar-Rahman sections were left
    unshifted at 86.0 and 82.3 Hz against an 83.6 Hz target -- each inside
    tolerance on its own, but 0.76 st apart from each other, which is the drift
    this function exists to remove. The tolerance has to be smaller than the
    difference anyone would notice BETWEEN sections, not merely small.

    Iterates because both shift methods undershoot large requested shifts by
    0.5-1.5 semitones, so the arithmetic alone does not land it. Returns
    (path, measured_hz, total_semitones).

    Each attempt re-shifts the ORIGINAL by a corrected total, rather than
    shifting the previous attempt again. The difference is audible, not
    theoretical. "tape" is asetrate + aresample + `atempo`, and atempo is a
    WSOLA time-stretch; stacking passes stacks a time-stretch, a resample and
    a lossy re-encode each time. Because the number of passes depends on how
    far a section started from the target, the damage varied section to
    section: of Ar-Rahman's fourteen, 55:30-35 needed only -0.28 st and got
    one near-trivial pass, while its neighbours needed -1.6 to -1.8 st and got
    several. 30-35 was audibly the cleanest of the surah and 36-41 sounded
    time-stretched -- which it was, repeatedly. Correcting the total and
    re-shifting the source keeps convergence while leaving exactly one
    generation of processing on whatever ships.
    """
    from . import prosody
    import math

    m = prosody.measure(src)
    if not m:
        raise RuntimeError("cannot measure pitch of %s" % src)
    total = 12.0 * math.log(target_hz / m["median_hz"], 2)
    if abs(total) < tol:
        total = 0.0

    cur = src
    tmp = dest + ".work.mp3"
    for _ in range(max_iter):
        if not total:
            break
        shift(src, tmp, total, method)       # always from the ORIGINAL
        cur = tmp
        m = prosody.measure(cur)
        if not m:
            raise RuntimeError("cannot measure pitch of %s" % cur)
        need = 12.0 * math.log(target_hz / m["median_hz"], 2)
        if abs(need) < tol:
            break
        total += need
    if cur == src:
        import shutil
        shutil.copyfile(src, dest)
    else:
        os.replace(cur, dest)
    m = prosody.measure(dest)
    return dest, (m["median_hz"] if m else 0.0), total
