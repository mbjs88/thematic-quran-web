"""
Configuration for the narration sampling harness.

Goal: decide, on evidence, whether section-atomic narration (one TTS render per
thematic section, with character-level timings) beats the per-ayah narration the
site ships today -- and whether the timing sidecar is accurate enough to drive
word-level highlighting.

Secrets are read from the repo root .env / .dev.vars, same as the other
pipelines. Nothing here is committed.
"""

import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(os.path.dirname(__file__), "out")


def _load_env_file(path):
    """
    Minimal KEY=VALUE reader; ignores comments and blank lines.

    Last occurrence wins, which is what every other .env reader does and what
    you want when a key has been appended a second time. A real environment
    variable still beats the file.
    """
    if not os.path.exists(path):
        return
    found = {}
    seen_twice = set()
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if not k:
                continue
            if k in found:
                seen_twice.add(k)
            found[k] = v
    for k in sorted(seen_twice):
        sys.stderr.write(
            "[narration_sample] %s is set more than once in %s; using the last one.\n"
            % (k, os.path.basename(path))
        )
    for k, v in found.items():
        if k not in os.environ:
            os.environ[k] = v


# ROOT is the site directory (quran/), but the site was moved there after
# these untracked secrets files already existed, and an untracked file does
# not move with a commit -- so on a checkout made before the reorganisation
# they sit one level up, in the repo root. Both places are read, nearest
# first, and the first value for a key wins, so a site-level .env still
# overrides a repo-level one.
for _dir in (ROOT, os.path.dirname(ROOT)):
    for _f in (".env", ".dev.vars"):
        _load_env_file(os.path.join(_dir, _f))

# ---- Quran Foundation content API ------------------------------------------
# NB: the content API wants the RAW bearer value in x-auth-token. Sending
# "Bearer <token>" returns a misleading "access token is expired or inactive".
QF_AUTH_URL = os.environ.get("QF_AUTH_URL", "https://oauth2.quran.foundation/oauth2/token")
QF_API_BASE = os.environ.get("QF_API_BASE", "https://apis.quran.foundation/content/api/v4")
QF_CLIENT_ID = os.environ.get("QF_CLIENT_ID", "")
QF_CLIENT_SECRET = os.environ.get("QF_CLIENT_SECRET", "")

HALEEM_TRANSLATION_ID = 85  # "M.A.S. Abdel Haleem", slug en-haleem

# ---- ElevenLabs -------------------------------------------------------------
ELEVEN_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
ELEVEN_BASE = "https://api.elevenlabs.io/v1"

# eleven_v4 is the most emotive model and is the one ElevenLabs recommends for
# long-form narration (100k char limit -- our longest section is ~2.2k chars).
# The docs do not state which models return alignment, so `build.py probe`
# checks empirically and this can be switched without touching code.
DEFAULT_MODEL = os.environ.get("NARRATION_MODEL", "eleven_v4")
FALLBACK_MODEL = "eleven_multilingual_v2"  # documented default for /with-timestamps

# Voices are resolved by NAME against the account's own voice list, so no voice
# ids are hardcoded. Haleem's register is British literary English, so the
# defaults lean measured and British.
PRIMARY_VOICE = os.environ.get("NARRATION_VOICE", "George")
SECONDARY_VOICE = os.environ.get("NARRATION_VOICE_2", "Daniel")

OUTPUT_FORMAT = "mp3_44100_128"  # matches the 128 kbps the site already serves

# ---- The sample set ---------------------------------------------------------
# Five sections, each chosen to stress a different failure mode. Keep this list
# short: the whole point is a cheap decisive test, not coverage.
SAMPLE_SECTIONS = [
    dict(surah=9,  start=43,  end=55, why="worst full session (8.1 min); stern rebuke, dense prose"),
    dict(surah=2,  start=282, end=284, why="legal/contract prose - the hardest monotone case"),
    dict(surah=18, start=71,  end=82, why="narrative with direct dialogue (Musa & Khidr)"),
    dict(surah=55, start=1,   end=30, why="refrain-based; does repetition stay alive?"),
    dict(surah=56, start=1,   end=26, why="26 short ayat - pacing stress; also a split candidate"),
]

# ---- Providers --------------------------------------------------------------
# Gemini is the default: it renders the whole Qur'an for ~$7 on the batch tier
# against ElevenLabs' $299/mo Scale plan, and its free tier covers this sample.
# The trade is that Gemini returns no timings at all, so the sidecar has to come
# from a separate forced-alignment pass (see timing.py).
PROVIDER = os.environ.get("NARRATION_PROVIDER", "gemini")

GEMINI_VOICE = os.environ.get("GEMINI_VOICE", "Charon")        # Informative
GEMINI_VOICE_2 = os.environ.get("GEMINI_VOICE_2", "Rasalgethi")  # Informative

# Sustained delivery direction. Sent as a speech_metadata annotation, NEVER
# inside the text: Gemini treats the text field as a strict verbatim
# transcript, so unlike ElevenLabs' inline bracket tags this can never be
# spoken aloud.
GEMINI_STYLE = ("measured and reverent, unhurried but never flat; "
                "the weight of scripture read aloud, not performed")

# ---- Locked production narration (chosen by ear, 2026-12-07) ---------------
# en-gb-podcaster-1: 31-year-old Radio Host, Winchester English (Google's label
# for RP). Picked by listening, from a four-way comparison on 9:48-51.
#
# It was found by MEASURING all 47 en-GB male voices, not by reading metadata.
# Nothing in its description suggests it: the brief was "an older man, an
# intellectual, think Attenborough", and every age or persona filter built from
# that brief discards a 31-year-old radio host. It is simply the deepest
# British male voice in the library.
#
# Pitch: 93.2 Hz bare, 87.5 Hz with the reverent direction below (that direction
# is a pitch control as well as a pace control, worth -1.1 st). Shifted a
# further -0.8 st to 83.6 Hz, matching the 83.7 Hz of the narration that ships
# today -- the depth was the one thing about the old narration that was right.
# No library voice reaches 83.7 Hz unaided; the floor is 93.2 Hz.
PROD_VOICE = os.environ.get("NARRATION_VOICE", "en-gb-podcaster-1")
# A TARGET, not an offset. The same voice renders 83.0-92.2 Hz depending on the
# passage, so a fixed offset leaves neighbouring sections at audibly different
# depths. 83.6 Hz is where the approved sample landed, which is also the 83.7 Hz
# of the narration that ships today.
# No pitch processing. The 83.6 Hz target here was measured off the CONTROL
# track -- a different voice from a different source -- while this library's
# floor is 93.2 Hz, so it forced every render 1-3 semitones below its natural
# range. Reviewed side by side against the untouched renders on 2026-12-07,
# the raw was chosen: pitch-down reads as a tape running slow, and holding
# formants while dropping F0 is what made it sound synthetic. Depth, if it is
# wanted, comes from choosing a lower voice -- not from a filter.
# Set NARRATION_PITCH_TARGET to a number to re-enable shifting.
_t = os.environ.get("NARRATION_PITCH_TARGET", "").strip()
PROD_PITCH_TARGET = float(_t) if _t else None
# "tape" moves formants with the pitch and sounds more convincingly deep, but
# it is asetrate + atempo, and atempo is a WSOLA time-stretch proportional to
# the shift. On Ar-Rahman that was audible: 55:30-35 needed only -0.28 st
# (1.6% stretch) and was picked out by ear as the best of the surah, while
# 55:36-41 at -1.64 st (9.9%) was described as stretched -- which it was.
# "rubberband" holds duration without time-stretching, so the artifact scales
# with nothing. Depth costs a little formant movement; that trade was made
# deliberately after an A/B on one section at matched pitch and length.
PROD_PITCH_METHOD = os.environ.get("NARRATION_PITCH_METHOD", "rubberband")

# Past this, the render landed too far from target to be worth forcing: the
# raw renders of one surah ranged 84.9-112.1 Hz, ~4.8 st of swing from the
# same voice. Re-rolling a render costs one request; processing it this hard
# costs audible quality on every listen.
MAX_SHIFT_ST = float(os.environ.get("NARRATION_MAX_SHIFT", "2.5"))
# Flash-Lite, not Flash. Lite runs 8-10% faster on every voice, which looked
# like a drawback until Flash came back at 93-104 wpm on Ar-Rahman and was
# called stretched and ponderous. Lite rendered As-Saff at 124 wpm against a
# 125 wpm reference. This is the model behind the audio that was approved.
PROD_TTS_MODEL = os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")

# A section whose script and audio disagree by more than this is not an
# alignment problem, it is missing words: Gemini TTS drops text on repetitive
# passages. Sections that render correctly score 96-100%; the one that had
# silently dropped an ayah pair of Ar-Rahman scored 76.4%. Below the
# threshold the render is retried, and the best attempt kept.
MIN_MATCH = float(os.environ.get("NARRATION_MIN_MATCH", "90"))
TTS_ATTEMPTS = max(1, int(os.environ.get("NARRATION_TTS_ATTEMPTS", "2")))

# The production direction. Measured against the plain reverent direction on
# 9:43-55 (13 ayat, the worst case), same voice and text:
#
#                F0        intonation   loud range   wpm    shift needed
#   reverent     90.8 Hz   2.67 st      21.47 dB     145    -0.80 st
#   this one     84.4 Hz   3.01 st      24.15 dB     131    none
#
# It wins on every axis, and the pace result is the opposite of what short
# clips suggested: a direction that asks for variation made a 55 s clip 31 wpm
# FASTER, but makes a 184 s section 14 wpm slower. Long-form delivery does not
# behave like short-form, so direction changes must be judged on a full-length
# section or the conclusion inverts.
#
# It also lands on the pitch target unaided, so no tape processing is applied
# at all -- strictly better than reaching the same depth by shifting.
PROD_STYLE = os.environ.get("NARRATION_STYLE", (
    "slow and grave, never hurried, with the weight of scripture read "
    "aloud -- but never let two sentences land the same way: let the "
    "pitch rise and fall across each sentence, lean on the words that "
    "carry the meaning and lift away from the ones that do not, and "
    "leave a clear breath between thoughts"))

# ---- The variants under test ------------------------------------------------
# `packaging`: "section" = one render for the whole section (option C)
#              "ayah"    = one render per ayah (today's architecture)
#              "local"   = no API call; concatenate the mp3s already on disk
#
# control_itani_perayah is the honest baseline: exactly what ships today.
# The *_perayah paid variant holds the TEXT constant and varies only the
# packaging, so comparing it to the section-atomic variants isolates the effect
# of section-atomic rendering from the change of translation.
VARIANTS = [
    dict(
        key="prod",
        label="PRODUCTION - podcaster-1 (RP), varied direction, 83.6 Hz target",
        provider="gemini", packaging="section", text="haleem",
        voice=PROD_VOICE, style=PROD_STYLE,
        pitch_target=PROD_PITCH_TARGET, pitch_method=PROD_PITCH_METHOD,
    ),
    dict(
        # Kept so the comparison that chose PROD_STYLE stays reproducible.
        key="prod_reverent",
        label="PROD comparison - same voice, the plain reverent direction",
        provider="gemini", packaging="section", text="haleem",
        voice=PROD_VOICE, style=GEMINI_STYLE,
        pitch_target=PROD_PITCH_TARGET, pitch_method=PROD_PITCH_METHOD,
    ),
    dict(
        key="control_itani_perayah",
        label="Control - what ships today (Itani, per-ayah, local files)",
        provider="local", packaging="local", text="itani",
    ),
    # ---- Gemini (default) ----
    dict(
        key="g0_perayah",
        label="G0 - Gemini, per-ayah (isolates packaging from translation)",
        provider="gemini", packaging="ayah", text="haleem",
        voice=GEMINI_VOICE, style=GEMINI_STYLE,
    ),
    dict(
        key="g1_plain",
        label="G1 - Gemini section-atomic, no style direction",
        provider="gemini", packaging="section", text="haleem",
        voice=GEMINI_VOICE,
    ),
    dict(
        key="g2_styled",
        label="G2 - Gemini section-atomic + style direction",
        provider="gemini", packaging="section", text="haleem",
        voice=GEMINI_VOICE, style=GEMINI_STYLE,
    ),
    dict(
        key="g3_voice2",
        label="G3 - Gemini section-atomic, second voice",
        provider="gemini", packaging="section", text="haleem",
        voice=GEMINI_VOICE_2, style=GEMINI_STYLE,
    ),
    # ---- ElevenLabs (kept for comparison; needs a paid plan, so off by
    # default). Render with: build render --provider elevenlabs
    dict(
        key="e1_plain",
        label="E1 - ElevenLabs section-atomic (needs Creator plan)",
        provider="elevenlabs", packaging="section", text="haleem",
        voice=PRIMARY_VOICE,
        settings=dict(stability=0.35, similarity_boost=0.75, style=0.35, speed=1.08),
    ),
    dict(
        key="e2_tagged",
        label="E2 - ElevenLabs section-atomic + inline direction",
        provider="elevenlabs", packaging="section", text="haleem",
        voice=PRIMARY_VOICE,
        direction="[measured, reverent narration; unhurried but never flat]",
        settings=dict(stability=0.30, similarity_boost=0.75, style=0.45, speed=1.05),
    ),
]


def variants_for(provider=None):
    """Variants to render for a provider, always including the local control."""
    provider = provider or PROVIDER
    return [v for v in VARIANTS
            if v["provider"] == "local" or v["provider"] == provider]


TAG_RE = re.compile(r"\[[^\]]*\]")


def variant(key):
    for v in VARIANTS:
        if v["key"] == key:
            return v
    raise KeyError(key)


def section_id(surah, start, end):
    return "%03d_%03d-%03d" % (surah, start, end)


THEME_BREAKS = os.path.join(ROOT, "data", "theme_breaks.json")


def sections_for_surah(surah):
    """
    The site's REAL thematic sections, exactly as the site derives them.

    theme_breaks.json maps surah -> the FIRST ayah of each section. This was
    read as the LAST ayah for most of this harness's life, which silently
    produced a different sectioning from the product: Ar-Rahman came out as
    14 sections (1-1, 2-5, 6-10, ...) where the site renders 13 (1-4, 5-9,
    10-13, ...). Every render made under that reading is cut in the wrong
    places -- the audio is fine, the boundaries are not.

    The authority is js/ui-renderer.js renderThematicSurah(), which does
    `end = breaks[i + 1] - 1`, plus the preparation in app.js loadSurah():
    breaks at or past the ayah count are dropped, 1 is prepended if absent,
    and duplicates are removed. All three are reproduced here, because a
    boundary that differs from the product by one ayah makes the narration
    line up with nothing.

    SAMPLE_SECTIONS above are hand-picked stress cases and are NOT the site's
    sections.
    """
    import json as _json
    with open(THEME_BREAKS, encoding="utf-8") as fh:
        raw = _json.load(fh).get(str(surah), [])
    with open(os.path.join(ROOT, "data", "quran_data.json"), encoding="utf-8") as fh:
        n_ayat = sum(1 for a in _json.load(fh) if a["surah_no"] == surah)

    starts = sorted({int(b) for b in raw if int(b) < n_ayat})
    if not starts or starts[0] != 1:
        starts.insert(0, 1)

    out = []
    for i, s in enumerate(starts):
        e = (starts[i + 1] - 1) if i + 1 < len(starts) else n_ayat
        if e >= s:
            out.append(dict(surah=surah, start=s, end=e,
                            why="thematic section"))
    return out
