"""
Put the Haleem translation and its narration onto the real site.

Two jobs, both idempotent, either one alone:

    python3 -m narration_sample.publish --text      # into data/quran_data.json
    python3 -m narration_sample.publish --bundle    # into data/audio/narration
    python3 -m narration_sample.publish             # both

--text makes Haleem the site's English and keeps Itani under its own key.
`ayah_en` is read by app.js, ui-renderer.js, the downloader, the video
exporter and the SEO description, all of which mean "the English text", so
changing what is in it is the whole of making Haleem the default. Itani moves
to `ayah_en_itani` and the renderer reads that key when Itani is chosen --
nothing is mutated at run time and neither translation is stored twice.

Re-running must not lose Itani, so `ayah_en_itani` is written only when it is
absent. Without that guard a second run would file Haleem away as Itani and
the original translation would be gone from the repo.

--bundle writes what the player needs, split by how often it is needed:

    index.json         every surah's sections, durations and audio names, no
                       text and no timings: ~100 KB, loaded once
    timings/SSS.json   one surah's words and ayah spans, loaded when that
                       surah is opened. All 114 together come to 7.8 MB, which
                       is why they are not one file; al-Baqarah alone is 600 KB
    SSS_AAA-BBB.mp3    the audio, hard-linked rather than copied, so a second
                       copy of 18 hours of mp3 does not land on the disk

A section that was split (see split.py) ships as several files, and the
timings carry a part index `p` with a part-LOCAL time `t` for every word. An
unsplit section is the same shape with one file and p=0 throughout, so the
player has one code path and never needs to know which it is holding.

Audio is served from R2 at audio.thematicquran.com, which this script cannot
write to. It reports what has to be uploaded and leaves it to be done.
"""

import argparse
import datetime
import json
import os
import shutil
import sys

from . import config, textsrc, whisperalign

ROOT = config.ROOT
BUNDLE = os.path.join(ROOT, "data", "audio", "narration")
TIMINGS = os.path.join(BUNDLE, "timings")
QURAN = os.path.join(ROOT, "data", "quran_data.json")
AUDIO_BASE = "https://audio.thematicquran.com/narration/"


def _say(*a):
    print(*a)
    sys.stdout.flush()


# ---------------------------------------------------------------------- text

def clean(text):
    """
    Repair the punctuation the footnote markers left behind.

    Quran.com's Haleem carries footnote anchors inside the verse text. Strip
    them and the space that followed goes too, leaving 15 verses across the
    whole Qur'an reading "the Ever Watchful.Neither slumber" or "say ,'God is
    enough'". Both shapes are repaired here rather than in the TTS path,
    because the TTS never saw them as a problem -- a missing space does not
    change how a sentence is spoken, only how it reads.

    A stray space is never closed up before a PERIOD, only before the other
    marks. Haleem writes a trailing-off oath as ". . ." with spaces inside it,
    in three verses, and a rule that tidied a space before a period turned his
    ellipsis into "...". That is his typography, not a defect, and editing it
    is not this function's business.
    """
    import re
    text = re.sub(r"\s+([,;:!?])", r"\1", text)
    text = re.sub(r"([.!?,;:’”])([A-Z‘“])", r"\1 \2", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def missing_speech(body, words, per_word=0.02):
    """
    Which words of the script are absent from the audio? Usually none.

    A word whose time was interpolated is one whisper could not find, but that
    alone is not evidence of a drop, and treating it as one is wrong on this
    corpus. Whisper writes "all-knowing" as a single token where Haleem writes
    "all knowing", so every divine-name formula -- "all knowing, all wise",
    "all hearing, all seeing" -- reads as a three-word run it could not match.
    It also has no idea what to do with the disconnected letters, "Alif Lam
    Mim" and the rest. Together those throw up 27 phantom runs across the
    1110 sections, every one of them with half a second to a second of audio
    per word, which is to say plainly spoken.

    What a real drop looks like is a run with NO TIME AT ALL: the measured
    words either side of it meet, leaving no audio for the script's words to
    occupy. That test finds five runs in the whole corpus. Three are Haleem's
    ". . ." ellipsis, which is punctuation and was never going to be voiced.
    The other two are real, and both are a bracketed interpolation that Gemini
    skipped: the audio says "wipe them off the earth" where the script reads
    "off the [face of the] earth", and "We saved him and Lot to the land"
    where it reads "Lot [and sent them] to the land".

    So the test is: no time, and letters in it. The seventeen-word drop from
    Ar-Rahman that this harness was built to catch registers on it clearly --
    17 words in 0.000 s -- and sits in a section the corrected sectioning no
    longer produces.
    """
    out = []
    for i, j in whisperalign._interp_runs(words, 3):
        s, e = words[i].get("s"), words[j].get("e")
        if s is None or e is None:
            continue
        span = words[j]["t1"] - words[i]["t0"]
        if span / (j - i + 1) > per_word:
            continue                      # there is audio here; it was spoken
        phrase = " ".join(body[s:e].split())
        if not any(c.isalpha() for c in phrase):
            continue                      # punctuation, not words
        out.append(phrase)
    return out


def put_text(force=False):
    """Haleem into ayah_en, Itani preserved under ayah_en_itani."""
    hal = [clean(t) for t in textsrc.haleem_all()]
    if len(hal) != 6236:
        raise RuntimeError("expected 6236 Haleem verses, have %d" % len(hal))

    with open(QURAN, encoding="utf-8") as fh:
        rows = json.load(fh)
    if len(rows) != len(hal):
        raise RuntimeError("quran_data.json has %d rows against %d verses"
                           % (len(rows), len(hal)))

    kept = changed = 0
    for i, row in enumerate(rows):
        # Written once, and only when missing: a second run would otherwise
        # file the Haleem text away as Itani and lose the original.
        if "ayah_en_itani" not in row or force:
            row["ayah_en_itani"] = row["ayah_en"]
            kept += 1
        if row["ayah_en"] != hal[i]:
            row["ayah_en"] = hal[i]
            changed += 1

    tmp = QURAN + ".new"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, QURAN)

    _say("  text: %d verses now Haleem, Itani kept for %d, %.1f MB"
         % (changed, kept, os.path.getsize(QURAN) / 1e6))
    return rows


# -------------------------------------------------------------------- bundle

def section_timings(d, variant="prod"):
    """
    One section's words and ayah spans, on whichever clock will be playing.

    An unsplit section has one file and every word carries p=0 with the time
    it already had. A split section's words keep their char offsets into the
    SECTION's body -- so the page still renders one continuous passage -- but
    carry the part they fall in and that part's own local time, which is the
    only clock its audio answers to.

    The parts partition the section's words in order, which is checked here
    word by word rather than assumed: a mismatch means the split and the
    section have drifted apart and the timings would silently point at the
    wrong syllables.
    """
    with open(os.path.join(d, variant + ".json"), encoding="utf-8") as fh:
        whole = json.load(fh)

    table = os.path.join(d, variant + ".split.json")
    if not os.path.exists(table):
        words = [dict(a=w["a"], s=w["s"], e=w["e"], p=0, t=w["t0"])
                 for w in whole["words"]]
        ayat = [dict(a=a["a"], p=0, t0=a["t0"], t1=a["t1"])
                for a in whole["ayat"]]
        return whole, [dict(dur=whole["duration"])], words, ayat

    with open(table, encoding="utf-8") as fh:
        meta = json.load(fh)

    files, words, ayat, at = [], [], [], 0
    for p in meta["parts"]:
        with open(os.path.join(d, p["file"].replace(".mp3", ".json")),
                  encoding="utf-8") as fh:
            ps = json.load(fh)
        files.append(dict(dur=ps["duration"], part=p["i"]))

        for pw in ps["words"]:
            sw = whole["words"][at]
            if ps["body"][pw["s"]:pw["e"]] != whole["body"][sw["s"]:sw["e"]]:
                raise RuntimeError(
                    "%s part %d: word %d is %r in the part and %r in the "
                    "section" % (meta["key"], p["i"], at,
                                 ps["body"][pw["s"]:pw["e"]],
                                 whole["body"][sw["s"]:sw["e"]]))
            words.append(dict(a=sw["a"], s=sw["s"], e=sw["e"],
                              p=p["i"] - 1, t=pw["t0"]))
            at += 1

        for a in ps["ayat"]:
            ayat.append(dict(a=a["a"], p=p["i"] - 1, t0=a["t0"], t1=a["t1"]))

    if at != len(whole["words"]):
        raise RuntimeError("%s: parts hold %d words, the section has %d"
                           % (meta["key"], at, len(whole["words"])))
    return whole, files, words, ayat


def link(src, dest):
    """
    Hard-link the audio into the bundle, copying only if that is refused.

    18 hours of mp3 is about a gigabyte, and the disk this runs on has twenty
    free. A hard link is the same bytes under a second name, so anything that
    reads the path -- a browser, an upload tool -- sees the file itself.
    """
    if os.path.exists(dest):
        if os.path.samefile(src, dest):
            return "linked"
        os.remove(dest)
    try:
        os.link(src, dest)
        return "linked"
    except OSError:
        shutil.copyfile(src, dest)
        return "copied"


def put_bundle(variant="prod", surahs=None):
    os.makedirs(TIMINGS, exist_ok=True)
    index, stats = {}, dict(sections=0, parts=0, files=0, seconds=0.0,
                            suspect=[], missing=[], copied=0)

    for surah in (surahs or range(1, 115)):
        secs, timed, listed = config.sections_for_surah(surah), [], []
        for sec in secs:
            sid = config.section_id(surah, sec["start"], sec["end"])
            d = os.path.join(config.OUT, sid)
            if not os.path.exists(os.path.join(d, variant + ".json")):
                stats["missing"].append("%d:%d-%d"
                                        % (surah, sec["start"], sec["end"]))
                continue

            whole, files, words, ayat = section_timings(d, variant)

            # Neither the percentage gate nor a run of unmatched words is the
            # right question -- see missing_speech() for what each of them
            # gets wrong and why time is the thing to measure.
            dropped = missing_speech(whole["body"], whole["words"])

            names = []
            for k, f in enumerate(files):
                part = f.get("part")
                src = os.path.join(d, "%s.part%d.mp3" % (variant, part)
                                   if part else variant + ".mp3")
                name = "%s%s.mp3" % (sid, ".part%d" % part if part else "")
                if link(src, os.path.join(BUNDLE, name)) == "copied":
                    stats["copied"] += 1
                names.append(dict(file=name, dur=round(f["dur"], 3)))
                stats["files"] += 1
                stats["seconds"] += f["dur"]

            listed.append(dict(start=sec["start"], end=sec["end"],
                               dur=round(whole["duration"], 2),
                               files=names,
                               match=whole.get("timing_match_pct"),
                               dropped=dropped))
            timed.append(dict(start=sec["start"], end=sec["end"],
                              body=whole["body"], words=words, ayat=ayat))
            stats["sections"] += 1
            stats["parts"] += len(files) - 1
            if dropped:
                stats["suspect"].append("%d:%d-%d"
                                        % (surah, sec["start"], sec["end"]))

        if not listed:
            continue
        index[str(surah)] = listed
        with open(os.path.join(TIMINGS, "%03d.json" % surah), "w",
                  encoding="utf-8") as fh:
            json.dump(dict(surah=surah, sections=timed), fh,
                      ensure_ascii=False, separators=(",", ":"))

    # Anything in the bundle this run did not write is from an older shape of
    # it, and the bundle is what gets uploaded. A whole-section mp3 left over
    # from before that section was cut into parts is the case that actually
    # happened: nothing fetches it, so it would have sat in R2 unnoticed,
    # paid for, and ready to be served by a stale index. Pruning only ever
    # removes a file the index does not name, and only when the run covered
    # every surah -- a --surah run knows nothing about the others.
    if not surahs:
        keep = {"index.json"} | {f["file"] for s in index.values()
                                 for x in s for f in x["files"]}
        for name in sorted(os.listdir(BUNDLE)):
            if name.endswith(".mp3") and name not in keep:
                os.remove(os.path.join(BUNDLE, name))
                stats["pruned"] = stats.get("pruned", 0) + 1

    head = dict(
        translation="M.A.S. Abdel Haleem", voice=config.PROD_VOICE,
        # Where the bundle is meant to live, for the record. The player does
        # not read it: js/narration.js tries R2 and the local copy in order
        # and takes the index, the timings and the audio all from whichever
        # answered, so the three can never come from different builds.
        model=config.PROD_TTS_MODEL, base=AUDIO_BASE,
        built=datetime.datetime.now().isoformat(timespec="seconds"),
        surahs=index)
    with open(os.path.join(BUNDLE, "index.json"), "w", encoding="utf-8") as fh:
        json.dump(head, fh, ensure_ascii=False, separators=(",", ":"))

    idx_kb = os.path.getsize(os.path.join(BUNDLE, "index.json")) / 1000.0
    tim_mb = sum(os.path.getsize(os.path.join(TIMINGS, f))
                 for f in os.listdir(TIMINGS)) / 1e6
    audio_mb = sum(os.path.getsize(os.path.join(BUNDLE, f))
                   for f in os.listdir(BUNDLE)
                   if f.endswith(".mp3")) / 1e6

    _say("  bundle: %d surahs, %d sections (%d of them split into parts), "
         "%d audio files, %.1f h"
         % (len(index), stats["sections"], stats["parts"] and
            sum(1 for s in index.values() for x in s if len(x["files"]) > 1),
            stats["files"], stats["seconds"] / 3600.0))
    _say("  index.json %.0f KB   timings %.1f MB across %d files   audio %.0f MB"
         % (idx_kb, tim_mb, len(os.listdir(TIMINGS)), audio_mb))
    if stats["copied"]:
        _say("  %d audio files had to be copied rather than linked"
             % stats["copied"])
    if stats.get("pruned"):
        _say("  %d stale audio files removed from the bundle (not in the index)"
             % stats["pruned"])
    if stats["missing"]:
        _say("  %d sections have no render: %s"
             % (len(stats["missing"]), ", ".join(stats["missing"][:8])
                + (" ..." if len(stats["missing"]) > 8 else "")))
    _say("  audio incomplete in %d sections%s"
         % (len(stats["suspect"]),
            ": " + ", ".join(stats["suspect"]) if stats["suspect"] else ""))
    # copy, never sync: the bucket root also holds english/, urdu/, intro/
    # and bismillah.mp3, about 2.1 GB that this bundle does not contain, and
    # sync deletes whatever is not in the source.
    _say("\n  upload to R2 -- this script does not, so that it stays offline:")
    _say("    rclone copy data/audio/narration "
         "r2-storage:thematicquran-audio/narration --progress")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--text", action="store_true")
    ap.add_argument("--bundle", action="store_true")
    ap.add_argument("--variant", default="prod")
    ap.add_argument("--surah", type=int, nargs="*")
    ap.add_argument("--force-itani", action="store_true",
                    help="rewrite ayah_en_itani from the current ayah_en")
    a = ap.parse_args(argv)

    both = not (a.text or a.bundle)
    if a.text or both:
        put_text(a.force_itani)
    if a.bundle or both:
        return put_bundle(a.variant, a.surah)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
