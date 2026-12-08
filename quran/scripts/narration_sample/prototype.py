"""
Build the narration prototype ON the real site, not beside it.

The first version of this was a standalone page that imitated the site's
look. Imitation is the wrong shape for the question being asked: "does the
new translation and narration work in the product" cannot be answered by a
page that only resembles the product. Every divergence becomes a thing to
discount, and anything the real UI does that the copy does not -- fonts,
language toggle, labels, bookmarks, sharing, the player bar -- is untested.

So this emits two things instead:

  prototype.html              a copy of index.html, loading the SAME css, js,
                              assets and data by the same relative paths, plus
                              one override script and a banner saying what it is
  data/audio/narration/       the audio and a manifest of timings and text

and the override (js/prototype-narration.js, written by hand, not generated)
swaps the English text and the audio underneath the real UI. Nothing about
the interface is reimplemented, so nothing about it can quietly differ.

    python3 -m narration_sample.prototype 55 61      # whichever have audio

prototype.html sits at the repo root because the site fetches `data/...` by
relative path; from a subdirectory those fetches would miss.
"""

import argparse
import json
import os
import shutil
import sys

from . import config, textsrc, whisperalign

ROOT = config.ROOT
BUNDLE = os.path.join(ROOT, "data", "audio", "narration")
PAGE = os.path.join(ROOT, "prototype.html")
OVERRIDE = "js/prototype-narration.js"
LABELS = os.path.join(ROOT, "data", "thematic_labels", "assignments.json")


def _say(*a):
    print(*a)
    sys.stdout.flush()


def _labels():
    try:
        with open(LABELS, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _parts(d, sid, variant):
    """
    A long section's audio in pieces, each piece with timings of its own.

    Empty for all but the twenty-eight sections that ran past two minutes, so
    `parts` being falsy is the normal case and means "play the section".

    Each part's times start at zero against its own file. They are NOT
    offsets into the section's clock: an mp3 cut with -c copy keeps the
    original's gapless-trim header, which costs a part about 0.15 s of its
    head, so arithmetic on the section's clock puts every word of a second
    part late by half a word. split.py measures each part against the file
    the browser will play instead.
    """
    table = os.path.join(d, variant + ".split.json")
    if not os.path.exists(table):
        return []
    with open(table, encoding="utf-8") as fh:
        meta = json.load(fh)

    out = []
    for p in meta["parts"]:
        js = os.path.join(d, p["file"].replace(".mp3", ".json"))
        if not (os.path.exists(os.path.join(d, p["file"])) and os.path.exists(js)):
            return []          # a half-cut section plays whole, not in pieces
        with open(js, encoding="utf-8") as fh:
            ps = json.load(fh)
        name = "%s.part%d.mp3" % (sid, p["i"])
        shutil.copyfile(os.path.join(d, p["file"]), os.path.join(BUNDLE, name))
        out.append(dict(
            i=p["i"], audio="data/audio/narration/" + name,
            duration=ps["duration"], start=ps["start"], end=ps["end"],
            partial=ps.get("partial", False),
            body=ps.get("body", ""), ayat=ps.get("ayat", []),
            words=ps.get("words", []),
            match=ps.get("timing_match_pct"),
            # Where this part ends in the section, and why it was cut there.
            cut_at=ps.get("cut_at"), basis=meta.get("basis"),
            why=meta.get("why"),
        ))
    return out


def collect(surah, variant="prod"):
    """
    One surah's narration: audio, word timings, and the Haleem text.

    Returns None if the surah has no rendered audio at all, so a surah that
    has not been rendered yet is skipped rather than shipped empty.
    """
    labels = _labels()
    secs = config.sections_for_surah(surah)
    out_secs, missing = [], []

    for sec in secs:
        sid = config.section_id(surah, sec["start"], sec["end"])
        d = os.path.join(config.OUT, sid)
        mp3 = os.path.join(d, variant + ".mp3")
        js = os.path.join(d, variant + ".json")
        tag = "%d:%d-%d" % (surah, sec["start"], sec["end"])
        if not (os.path.exists(mp3) and os.path.exists(js)):
            missing.append(tag)
            continue
        with open(js, encoding="utf-8") as fh:
            side = json.load(fh)

        name = "%s.mp3" % sid
        os.makedirs(BUNDLE, exist_ok=True)
        shutil.copyfile(mp3, os.path.join(BUNDLE, name))

        pct = side.get("timing_match_pct")
        out_secs.append(dict(
            start=sec["start"], end=sec["end"],
            audio="data/audio/narration/" + name,
            duration=side.get("duration") or 0,
            body=side.get("body", ""),
            ayat=side.get("ayat", []),
            words=side.get("words", []),
            match=pct,
            labels=(labels.get("%d:%d" % (surah, sec["end"])) or {}).get("labels", []),
            # Audio that does not contain its own script is flagged rather
            # than played as if it were sound: Gemini TTS drops text on
            # repetitive passages, and the match rate is what catches it.
            suspect=bool(side.get("content_warning")) or (
                pct is not None and pct < config.MIN_MATCH),
            dropped=whisperalign.dropped_phrases(side.get("body", ""),
                                                 side.get("words") or []),
            # How hard the pitch had to be pushed. Large shifts audibly
            # damaged the audio, so this stays visible rather than implicit.
            shift=side.get("pitch_shift"),
            method=side.get("pitch_method"),
            # A long section's audio also comes in parts, cut where the
            # passage changes subject (narration_sample/split.py). The whole
            # section stays above exactly as it was, so a player that knows
            # nothing about parts is unaffected; one that does plays these
            # instead, each with its own clock starting at zero.
            parts=_parts(d, sid, variant),
        ))

    # The translation the prototype exists to show, keyed by ayah so the
    # override can swap it into the site's own data in place.
    hal = {}
    for sec in secs:
        for num, txt in textsrc.section_ayat(surah, sec["start"], sec["end"]):
            hal[str(num)] = txt

    return dict(surah=surah, sections=out_secs, missing=missing,
                haleem=hal, voice=config.PROD_VOICE,
                translation="M.A.S. Abdel Haleem")


def build_page():
    """
    prototype.html = index.html + the override + a banner.

    Deliberately a copy rather than a template: whatever index.html is on the
    day it is copied is what the prototype shows.
    """
    with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as fh:
        html = fh.read()

    banner = (
        '<div id="prototypeBanner" style="position:fixed;left:0;right:0;top:0;'
        'z-index:9999;background:#56A3A6;color:#10131A;font:600 12px/1.45 '
        'Nunito,system-ui,sans-serif;padding:6px 14px;text-align:center;'
        'letter-spacing:.04em">'
        'PROTOTYPE &middot; Abdel Haleem &middot; '
        '<span id="prototypeNote">loading&hellip;</span>'
        '</div>')

    if "prototype-narration.js" in html:
        raise RuntimeError("index.html already carries the override")

    # The override must load AFTER app.js, so it can wrap functions that only
    # exist once the site's own scripts have run.
    marker = '<script src="js/app.js'
    if marker not in html:
        raise RuntimeError("cannot find app.js script tag in index.html")
    tail = html.rindex("</body>")
    html = (html[:tail]
            + '    <script src="%s?v=1"></script>\n' % OVERRIDE
            + html[tail:])
    html = html.replace("<body", banner + "\n<body", 1) \
        if "<body" in html else html
    # The banner is fixed-position and would sit over the header, so push the
    # whole document down by its height.
    html = html.replace("</head>",
                        "<style>body{padding-top:26px}</style>\n</head>", 1)

    with open(PAGE, "w", encoding="utf-8") as fh:
        fh.write(html)
    return PAGE


def build(surahs, variant="prod"):
    # The prototype is finished: Haleem and its narration are the site's own
    # default now, so there is nothing left for a page beside the product to
    # answer. It is refused rather than deleted because it would write
    # data/audio/narration/index.json in the OLD shape -- surah -> haleem map
    # plus whole-section word lists -- over the one publish.py writes for the
    # real site, and the site would stop finding its narration. Use:
    #
    #     python3 -m narration_sample.publish
    raise SystemExit(
        "narration_sample.prototype is superseded by narration_sample.publish.\n"
        "Running it would overwrite data/audio/narration/index.json with the\n"
        "prototype's own format and break narration on the live site.")


def _build_unused(surahs, variant="prod"):
    os.makedirs(BUNDLE, exist_ok=True)
    manifest = {}
    for s in surahs:
        got = collect(s, variant)
        manifest[str(s)] = got
        if not got["sections"]:
            _say("  surah %-3d translation only -- no audio rendered yet "
                 "(%d sections pending)" % (s, len(config.sections_for_surah(s))))
            continue
        words = sum(len(x["words"]) for x in got["sections"])
        secs = sum(x["duration"] for x in got["sections"])
        bad = [x for x in got["sections"] if x["suspect"]]
        _say("  surah %-3d %2d/%d sections, %d timed words, %.1f min%s%s"
             % (s, len(got["sections"]),
                len(config.sections_for_surah(s)), words, secs / 60.0,
                ", %d flagged" % len(bad) if bad else "",
                ", missing " + ",".join(got["missing"]) if got["missing"] else ""))

    with open(os.path.join(BUNDLE, "index.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, separators=(",", ":"))
    page = build_page()
    _say("\n  %s" % page)
    _say("  %s" % os.path.join(BUNDLE, "index.json"))
    _say("\n  serve the repo root and open /prototype.html")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("surahs", type=int, nargs="+")
    ap.add_argument("--variant", default="prod")
    a = ap.parse_args(argv)
    return build(a.surahs, a.variant)


if __name__ == "__main__":
    raise SystemExit(main())
