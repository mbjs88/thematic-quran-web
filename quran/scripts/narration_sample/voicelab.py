"""
Voice and model comparison on a fixed passage.

Why this exists: choosing a narrator was being done ad hoc, one render at a
time, from the 30 prebuilt voice names. The Extended Voice Library has ~2,150
voices with accent / gender / age / persona metadata, so the shortlist should be
*queried*, not guessed, and then every candidate should be heard on the SAME
passage with the SAME style direction -- otherwise you are comparing passages,
not voices.

The passage must be representative. The five sample sections are deliberate
stress cases at 1.5-3.7x the median section length; judging a narrator on those
exaggerates pacing faults that most of the Qur'an will never show. 9:48-51 is
the median: 4 ayat, ~106 words.

    python3 -m narration_sample.voicelab find --accent british --gender male
    python3 -m narration_sample.voicelab render --voices a,b,c --models flash,lite

`find` costs nothing: GET /voices is not metered against TTS quota.
"""

import argparse
import json
import math
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
import sys

import requests

from . import config, gemini, postfx, prosody, textsrc

OUT = os.path.join(config.OUT, "samples")
VOICES_URL = "https://generativelanguage.googleapis.com/v1beta/voices"

MODELS = {
    "flash": "gemini-3.8-flash-tts",
    "lite": "gemini-3.8-flash-lite-tts",
}

# The median-length section, not one of the stress cases.
REF = dict(surah=9, start=48, end=51)


def _say(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ library ---

def library(force=False):
    """The Extended Voice Library, cached. Not metered against TTS quota."""
    cache = os.path.join(config.OUT, "voices.json")
    if os.path.exists(cache) and not force:
        with open(cache, encoding="utf-8") as fh:
            return json.load(fh)
    out, token, seen = [], None, set()
    while True:
        # The response uses snake_case (`next_page_token`). Reading the
        # camelCase name silently truncated the library at its first 1000
        # voices, which looked exactly like "the library has 1000 voices".
        params = {"page_size": 1000}
        if token:
            params["page_token"] = token
        r = requests.get(VOICES_URL, params=params,
                         headers={"x-goog-api-key": gemini._key()}, timeout=120)
        if r.status_code != 200:
            raise gemini.GeminiError("GET /voices HTTP %d: %s"
                                     % (r.status_code, r.text[:300]))
        j = r.json()
        page = j.get("voices", [])
        fresh = [v for v in page if v.get("id") not in seen]
        seen.update(v.get("id") for v in page)
        out.extend(fresh)
        token = j.get("next_page_token") or j.get("nextPageToken")
        if not token or not fresh:
            break
    os.makedirs(config.OUT, exist_ok=True)
    with open(cache, "w", encoding="utf-8") as fh:
        json.dump(out, fh)
    return out


AGE_RE = re.compile(r"\b(\d{2})\s*[- ]?\s*year[- ]?old\b", re.I)


def age_of(v):
    """
    There is no age field. Ages live in the free-text description, e.g.
    "A 56-year-old man from Bristol". Returns None when absent.
    """
    m = AGE_RE.search(v.get("description") or "")
    return int(m.group(1)) if m else None


def cmd_find(args):
    voices = library(force=args.refresh)
    _say("library: %d voices" % len(voices))
    rows = []
    for v in voices:
        blob = json.dumps(v).lower()
        if args.accent and args.accent.lower() not in blob:
            continue
        if args.gender and args.gender.lower() != (v.get("gender") or "").lower():
            continue
        if args.query and args.query.lower() not in blob:
            continue
        age = age_of(v)
        # An unknown age is not a young age: only exclude when we KNOW it is
        # below the floor, or the filter would drop every undated voice.
        if args.min_age is not None and age is not None and age < args.min_age:
            continue
        if args.dated_only and age is None:
            continue
        rows.append((v.get("id", ""), v.get("gender", ""), age,
                     v.get("accent", ""), v.get("pitch", ""),
                     v.get("persona", ""), v.get("description", "")))
    rows.sort(key=lambda r: (-(r[2] or 0), r[0]))
    _say("matched: %d\n" % len(rows))
    for vid, g, age, acc, pitch, persona, desc in rows[:args.limit]:
        _say("%-22s %-6s %-4s %-22s %-6s %s"
             % (vid, g, age if age is not None else "?", acc[:22], pitch,
                persona[:30]))
        if desc:
            _say("%23s%s" % ("", desc[:150]))
    return 0


# ------------------------------------------------------------------- render ---

def _dur(path):
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path], stderr=subprocess.DEVNULL)
        return float(out.strip())
    except Exception:                                         # noqa: BLE001
        return 0.0


def cmd_render(args):
    ayat = textsrc.section_ayat(REF["surah"], REF["start"], REF["end"])
    body, _spans, _off = textsrc.build_script(ayat)
    nwords = len(body.split())
    _say("passage: %d:%d-%d  %d ayat, %d words  (the median section, not a "
         "stress case)" % (REF["surah"], REF["start"], REF["end"],
                           len(ayat), nwords))
    _say("style  : %s" % ("<none>" if args.no_style else config.GEMINI_STYLE))
    os.makedirs(OUT, exist_ok=True)

    style = None if args.no_style else (STYLES.get(args.style, args.style)
                                        if args.style else config.GEMINI_STYLE)
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    results = []
    for voice in [v.strip() for v in args.voices.split(",") if v.strip()]:
        for mkey in models:
            model = MODELS.get(mkey, mkey)
            tag = "%s__%s%s" % (voice, mkey,
                                ("__" + args.style) if args.style else "")
            dest = os.path.join(OUT, "%d_%d-%d__%s.mp3"
                                % (REF["surah"], REF["start"], REF["end"], tag))
            if os.path.exists(dest) and not args.force:
                _say("  skip (exists) %s" % os.path.basename(dest))
            else:
                _say("  render %-34s %s ..." % (voice, mkey))
                try:
                    wav, _ = gemini.speak(body, voice, style=style, model=model)
                except gemini.QuotaError as exc:
                    _say("    QUOTA: %s" % str(exc).splitlines()[0])
                    return 1
                except gemini.GeminiError as exc:
                    _say("    ERROR: %s" % str(exc)[:240])
                    continue
                gemini.wav_to_mp3(wav, dest)
            d = _dur(dest)
            results.append((voice, mkey, d, nwords / (d / 60.0) if d else 0,
                            os.path.getsize(dest)))

    _say("\n%-24s %-6s %8s %7s %9s" % ("voice", "model", "seconds", "wpm", "bytes"))
    for voice, mkey, d, wpm, size in results:
        _say("%-24s %-6s %8.1f %7.0f %9d" % (voice, mkey, d, wpm, size))
    _say("\nwrote to %s" % OUT)
    return 0


# Named style directions, so "how do we make it less flat" can be ANSWERED
# rather than argued about. Pace and pitch both respond to this field: the
# default reverent direction already lowers F0 by about a semitone and slows
# delivery by ~25 wpm versus no direction at all, so it is a real control
# surface and not decoration.
STYLES = {
    "reverent": config.GEMINI_STYLE,
    "expressive": (
        "read with real variation: let your pitch rise and fall across the "
        "sentence, put weight on the words that carry the meaning and lighten "
        "the ones that do not, and leave a breath before each new thought; "
        "never sing it, never rush it, but never let two sentences land the "
        "same way"),
    "documentary": (
        "a veteran nature-documentary narrator describing something awesome: "
        "low and hushed, slow, with genuine wonder; swell on what matters and "
        "fall away to near-silence after it; generous pauses"),
    "witness": (
        "you are reading words you believe, to someone who needs to hear "
        "them: warm, grave, unhurried; warning where it warns and tender "
        "where it consoles, so each passage is coloured by what it says"),
}


# ------------------------------------------------------------------ screen ---

# Long enough for a stable F0 estimate (~10 s of audio), short enough that
# screening the whole British male roster costs a few cents.
PROBE = ("Say: nothing can happen to us except what God has ordained for us. "
         "He is our Master. It is in God that we believers put our trust.")


def cmd_screen(args):
    """
    Measure the ACTUAL pitch of many voices cheaply, then render in full only
    the ones worth hearing.

    The library's `pitch` field has three values and calls 1150 voices "low",
    so it cannot rank depth. Descriptions say "deep" without saying how deep.
    Nothing short of rendering answers it -- but a 10-second probe per voice
    costs ~0.1 cent, so the whole roster can be measured for the price of one
    full section.
    """
    voices = library()
    if args.voices:
        want = [v.strip() for v in args.voices.split(",") if v.strip()]
    else:
        want = [v["id"] for v in voices
                if v.get("language_code") == (args.lang or "en-GB")
                and (not args.gender or v.get("gender") == args.gender)
                and (not args.pitch or v.get("pitch") == args.pitch)]
    by = {v["id"]: v for v in voices}
    d = os.path.join(config.OUT, "screen")
    os.makedirs(d, exist_ok=True)
    _say("screening %d voices with a %d-word probe (%s)"
         % (len(want), len(PROBE.split()), args.model))
    model = MODELS.get(args.model, args.model)

    def one(vid):
        dest = os.path.join(d, "%s.mp3" % vid)
        if not (os.path.exists(dest) and os.path.getsize(dest) > 2048
                and not args.force):
            try:
                wav, _ = gemini.speak(PROBE, vid, style=None, model=model)
            except gemini.GeminiError as exc:
                return vid, None, str(exc)[:70]
            gemini.wav_to_mp3(wav, dest)
        try:
            return vid, prosody.measure(dest), None
        except Exception as exc:                              # noqa: BLE001
            return vid, None, str(exc)[:70]

    with ThreadPoolExecutor(max_workers=args.jobs) as ex:
        res = list(ex.map(one, want))

    rows = [(m["median_hz"], vid, m) for vid, m, _ in res if m]
    rows.sort()
    _say("\n%-22s %8s %8s %8s %-16s %s"
         % ("voice", "med Hz", "low Hz", "sd semi", "accent", "description"))
    for med, vid, m in rows:
        v = by.get(vid, {})
        _say("%-22s %8.1f %8.1f %8.2f %-16s %s"
             % (vid, med, m["low_hz"], m["sd_semitones"],
                (v.get("accent") or "").replace(" English", "")[:16],
                (v.get("description") or "")[:70]))
    for vid, m, err in res:
        if err:
            _say("  %-22s FAILED %s" % (vid, err))
    _say("\nprobes in %s" % d)
    return 0


# ------------------------------------------------------------------ deepen ---

def cmd_deepen(args):
    from . import prosody
    os.makedirs(OUT, exist_ok=True)
    before = prosody.measure(args.src)
    _say("source: %s  %.1f Hz" % (os.path.basename(args.src), before["median_hz"]))
    if args.target:
        semis = 12.0 * math.log(args.target / before["median_hz"], 2)
        _say("to reach %.1f Hz needs %+.2f semitones" % (args.target, semis))
    else:
        semis = args.semitones
    _say("")
    _say(prosody.HDR)
    _say(prosody.row(before))
    stem = os.path.splitext(os.path.basename(args.src))[0]
    for method in [m.strip() for m in args.methods.split(",")]:
        dest = os.path.join(OUT, "%s__%s%+.1fst.mp3" % (stem, method, semis))
        postfx.shift(args.src, dest, semis, method)
        m = prosody.measure(dest)
        _say(prosody.row(m))
    _say("\nwrote to %s" % OUT)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="narration_sample.voicelab")
    sub = p.add_subparsers(dest="cmd")

    f = sub.add_parser("find")
    f.set_defaults(fn=cmd_find)
    f.add_argument("--accent", default=None)
    f.add_argument("--gender", default=None)
    f.add_argument("--query", default=None, help="substring over all metadata")
    f.add_argument("--min-age", type=int, default=None)
    f.add_argument("--limit", type=int, default=40)
    f.add_argument("--dated-only", action="store_true",
                   help="only voices whose description states an age")
    f.add_argument("--refresh", action="store_true")

    sc = sub.add_parser("screen")
    sc.set_defaults(fn=cmd_screen)
    sc.add_argument("--voices", default=None, help="explicit ids; else filter")
    sc.add_argument("--lang", default="en-GB")
    sc.add_argument("--gender", default="male")
    sc.add_argument("--pitch", default=None, choices=["low", "medium", "high"])
    sc.add_argument("--model", default="flash")
    sc.add_argument("--jobs", type=int, default=8)
    sc.add_argument("--force", action="store_true")

    dp = sub.add_parser("deepen")
    dp.set_defaults(fn=cmd_deepen)
    dp.add_argument("--src", required=True)
    dp.add_argument("--semitones", type=float, default=-2.0)
    dp.add_argument("--target", type=float, default=None,
                    help="target median Hz; overrides --semitones")
    dp.add_argument("--methods", default="rubberband,tape")

    r = sub.add_parser("render")
    r.set_defaults(fn=cmd_render)
    r.add_argument("--voices", required=True, help="comma-separated voice ids")
    r.add_argument("--models", default="flash", help="flash,lite or full model ids")
    r.add_argument("--style", default=None,
                   help="named style (%s) or literal text" % ",".join(STYLES))
    r.add_argument("--no-style", action="store_true")
    r.add_argument("--force", action="store_true")

    args = p.parse_args(argv)
    if not getattr(args, "fn", None):
        p.print_help()
        return 0
    return args.fn(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
