"""
Cut the over-long sections into parts, each part with timings of its own.

A section over about two minutes is too long to sit still for and too long to
serve as one file. The obvious fix -- make it two sections -- is the wrong one
here, for a reason that only shows up in the data: thematic labels are keyed
by a section's LAST ayah (prototype.py reads labels["%d:%d" % (surah, end)]),
so splitting 2:142-148 into 142-143 and 144-148 leaves the first piece with
no label at all. Twenty-eight sections would need twenty-eight new labels
written before the split could ship, every section id in out/ would change,
and 2:282 -- the longest verse in the Qur'an, 109 s of audio on its own --
cannot be split at an ayah boundary at any price.

So the section stays one section and the AUDIO arrives in parts.

Each part carries its own sidecar, measured against its own audio. The
tempting alternative -- keep one clock for the whole section and have the
player add an offset per part -- was tried first and abandoned, because the
offset cannot be trusted. An mp3 cut with -c copy carries the original's
Xing/LAME header, so the decoder applies the original's gapless trim to a
file that does not need it; measured here, the parts of 2:142-148 decode to
0.147 s less than the section they came from, and cutting on an exact frame
boundary read from the packet table does not change that. Container
metadata, encoder delay and the browser's own mp3 handling all get a vote,
and a tenth of a second is half a word of highlighting.

Aligning each part against the file the browser will actually play settles it
by measurement instead. Whatever the decoder does to the head of a part, the
timings were taken from the same decode, so they agree with it. The pass pays
for itself twice over: it also re-reads the audio against the text it is
supposed to contain, so a cut that clipped a word shows up as a fall in the
match rate rather than as a silent defect.

Where a cut may fall is not a matter of opinion. prod.json's word times are
not evidence of silence: the last word of an ayah has its t1 padded out
through the pause that follows it -- measured across these 31 cuts, by 0.38 s
to 1.47 s -- so every one of them looks like it lands mid-word when tested
against a word's own span. That test is wrong. The real one is the pause
ffmpeg's silencedetect MEASURED, recorded as p0/p1 when the candidates were
built, and the cut sits at its midpoint so both parts keep room at the seam.

    python3 -m narration_sample.split --lock     # freeze the decisions
    python3 -m narration_sample.split            # what would happen
    python3 -m narration_sample.split --apply    # cut and align
    python3 -m narration_sample.split --verify   # re-read what is on disk

The table of parts is prod.split.json, not prod.parts.json: the latter is
caught by a glob for prod.part*.json, which is how anything looking for the
parts will look for them.
"""

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile

from . import config, whisperalign

SPLITS = os.path.join(config.OUT, "_splits")
MANIFEST = os.path.join(SPLITS, "manifest.json")
DECISIONS = os.path.join(SPLITS, "decisions.json")


def _say(*a):
    print(*a)
    sys.stdout.flush()


def probe(path):
    """Duration of an audio file in seconds, measured rather than computed."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path],
        capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


# ------------------------------------------------------------------ decisions

def pieces_of(ayat, cuts, duration):
    """
    Which ayat each piece covers, taken from the cut's `after_ayah`.

    Never from comparing times. A cut sits at the midpoint of a pause, which
    is up to a couple of seconds short of the aligned boundary it belongs to,
    so time comparison marks a clean ayah-boundary cut as straddling when it
    is not. This is the derivation the picker page uses, kept in step with it.
    """
    out, t0, i, open_part = [], 0.0, 0, False
    for c in cuts:
        j = next(k for k, a in enumerate(ayat) if a["a"] == c["after_ayah"])
        out.append(dict(from_ayah=ayat[i]["a"], to_ayah=ayat[j]["a"],
                        partial=open_part or bool(c["mid_ayah"]),
                        t0=round(t0, 2), t1=round(c["cut"], 2),
                        dur=round(c["cut"] - t0, 2)))
        t0 = c["cut"]
        # A cut inside an ayah leaves that same ayah open into the next piece.
        i = j if c["mid_ayah"] else min(j + 1, len(ayat) - 1)
        open_part = bool(c["mid_ayah"])
    out.append(dict(from_ayah=ayat[i]["a"], to_ayah=ayat[-1]["a"],
                    partial=open_part, t0=round(t0, 2),
                    t1=round(duration, 2), dur=round(duration - t0, 2)))
    return out


def lock(path=DECISIONS):
    """
    Freeze the recommended cuts into the decisions file.

    Written in the shape the picker page posts, so a file saved from the page
    and a file written here are the same kind of thing and the splitter cannot
    tell them apart.
    """
    with open(MANIFEST, encoding="utf-8") as fh:
        man = json.load(fh)

    secs = []
    for s in man["sections"]:
        cuts = []
        for c in s["rec"]["cuts"]:
            b = next((x for x in s["bounds"] if abs(x["cut"] - c) < 1e-9), None)
            if b is None:
                raise RuntimeError("%s: cut %.2f is not a candidate"
                                   % (s["key"], c))
            cuts.append(dict(after_ayah=b["after"], mid_ayah=bool(b.get("mid")),
                             cut=b["cut"], pause=b["pause"], aligned=b["t"],
                             silence=[b["p0"], b["p1"]]))
        secs.append(dict(
            key=s["key"], duration=s["duration"],
            recommended=list(s["rec"]["cuts"]), basis=s["rec"]["by"],
            why=s["rec"]["why"], kept=True, cuts=cuts,
            pieces=pieces_of(s["ayat"], cuts, s["duration"])))

    payload = dict(limit=man["limit"],
                   decided_at=datetime.datetime.now().isoformat(timespec="seconds"),
                   source="recommended cuts, approved in conversation",
                   sections=secs)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=1, ensure_ascii=False)
    return payload


def decisions(path=DECISIONS):
    if not os.path.exists(path):
        raise SystemExit("no decisions yet -- run with --lock, or save from "
                         "the picker page:\n  %s" % path)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def check(side, cuts):
    """
    Refuse a cut that is not inside a pause somebody measured.

    The silence window travels with the decision rather than being recomputed,
    so a cut hand-moved on the picker page carries the pause it was placed in
    and is held to the same test as a recommended one.
    """
    bad = []
    for c in cuts:
        lo, hi = (c.get("silence") or [None, None])[:2]
        if lo is None:
            bad.append("cut %.2f carries no measured silence" % c["cut"])
        elif not lo < c["cut"] < hi:
            bad.append("cut %.2f is outside its measured silence %.2f-%.2f"
                       % (c["cut"], lo, hi))
    if cuts and cuts[0]["cut"] <= 0:
        bad.append("a cut at or before the start")
    if cuts and cuts[-1]["cut"] >= side["duration"]:
        bad.append("a cut at or past the end")
    return bad


# ----------------------------------------------------------------- the pieces

def slice_words(side, lo, hi):
    """
    The section's words belonging to one part, by where each word STARTS.

    t0 and not t1: a word's t1 is padded through the pause that follows it, so
    the last word before a cut has a t1 on the far side of that cut. Its start
    is unambiguous.
    """
    return [w for w in side["words"] if lo <= w["t0"] < hi]


def part_text(side, words):
    """
    One part's body, word records and ayah word counts.

    Char offsets are re-based onto the part's own body, so the part's sidecar
    stands alone and the player needs no knowledge of the section it came from.
    A part that begins inside an ayah simply begins inside that ayah's text --
    nothing about the slice is a special case.
    """
    base = words[0]["s"]
    body = side["body"][base:words[-1]["e"]]
    recs = [dict(a=w["a"], s=w["s"] - base, e=w["e"] - base) for w in words]

    counts = []
    for w in words:
        if counts and counts[-1][0] == w["a"]:
            counts[-1][1] += 1
        else:
            counts.append([w["a"], 1])

    spans = []
    for a, _ in counts:
        mine = [r for r in recs if r["a"] == a]
        spans.append(dict(ayah=a, start=mine[0]["s"], end=mine[-1]["e"]))

    return body, recs, [tuple(c) for c in counts], spans


def edge_silence(path, duration, noise="-35dB", hold=0.10):
    """
    Where the speech in a part actually starts and stops: (first, last).

    Both ends need this, for opposite reasons. A part cut at the midpoint of a
    pause opens with silence -- 0.14 s to 0.62 s of it here -- and whisper puts
    the first word of a file at 0 regardless, so the opening word would light
    up before it is spoken, once per part. At the other end, a part aligned on
    a padded copy can put its last word's end inside the padding, 0.66 s past
    where the speaking stops.

    Silence in the middle is a pause between words and none of this function's
    business, so a region counts only if it touches an edge. Returns (0.0,
    duration) when neither does, which leaves the timings as measured.
    """
    out = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", path,
         "-af", "silencedetect=noise=%s:d=%.2f" % (noise, hold),
         "-f", "null", "-"],
        capture_output=True, text=True).stderr

    runs, start = [], None
    for line in out.splitlines():
        if "silence_start:" in line:
            start = float(line.rsplit("silence_start:", 1)[1].split()[0])
        elif "silence_end:" in line and start is not None:
            runs.append((start, float(line.rsplit("silence_end:", 1)[1].split()[0])))
            start = None
    if start is not None:                       # silence running to the end
        runs.append((start, duration))

    first = runs[0][1] if runs and runs[0][0] <= 0.01 else 0.0
    last = (runs[-1][0] if runs and runs[-1][1] >= duration - 0.02
            else duration)
    return max(0.0, first), min(duration, last)


def align_part(path, known, counts, pad=1.0):
    """
    Align one part; if whisper aborts, give it a second of silence to land in.

    whisper.cpp with DTW can abort without a message AFTER transcribing the
    audio correctly. 37:11-39 part 1 does it here: every segment printed, one
    of them twice and out of order, then rc=-6 on the way out. It is the file
    and not the machine -- three different thread counts all aborted on it,
    while the same audio with a second of silence appended aligned first time.

    Appending is the fallback rather than the default because it is a change
    to the input, but it is the one change that cannot move a timestamp: every
    word is over before the padding begins. Returns (words, ayat, stats,
    padded) so the sidecar can say that this part needed it.
    """
    try:
        heard = whisperalign.transcribe_words(path)
        words, stats = whisperalign.transfer(known, heard)
        return words, whisperalign.ayah_times(words, counts), stats, False
    except whisperalign.AlignError:
        pass

    work = tempfile.mkdtemp(prefix="splitpad_")
    try:
        tmp = os.path.join(work, "padded.wav")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", path,
                        "-af", "apad=pad_dur=%g" % pad,
                        "-ac", "1", "-ar", "16000", tmp], check=True)
        heard = whisperalign.transcribe_words(tmp)
        words, stats = whisperalign.transfer(known, heard)
        return words, whisperalign.ayah_times(words, counts), stats, True
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cut_audio(src, dest, t0, t1):
    """
    Lossless cut: the part is the original's own bytes, not a re-encode.

    -ss before -i so ffmpeg seeks rather than decoding up to the start point;
    no -to on the last part, which runs to the end of the file.
    """
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", "%.3f" % t0]
    if t1 is not None:
        cmd += ["-to", "%.3f" % t1]
    cmd += ["-i", src, "-c", "copy", dest]
    subprocess.run(cmd, check=True)
    return probe(dest)


def split(sec, variant="prod", apply=False):
    """
    Cut one section into parts, align each part, write a sidecar per part.

    Returns the part table. The whole-section mp3 and sidecar are left alone:
    the parts are an addition, so nothing that reads the section today breaks,
    and the split can be thrown away by deleting files.
    """
    key = sec["key"]
    d = os.path.join(config.OUT, key)
    src = os.path.join(d, variant + ".mp3")
    with open(os.path.join(d, variant + ".json"), encoding="utf-8") as fh:
        side = json.load(fh)

    cuts = sorted(sec["cuts"], key=lambda c: c["cut"])
    problems = check(side, cuts)
    if problems:
        raise RuntimeError("%s: %s" % (key, "; ".join(problems)))

    edges = [0.0] + [c["cut"] for c in cuts] + [side["duration"] + 1.0]
    covers = pieces_of(side["ayat"], cuts, side["duration"])
    table = []

    for i in range(len(edges) - 1):
        words = slice_words(side, edges[i], edges[i + 1])
        if not words:
            raise RuntimeError("%s: part %d has no words" % (key, i + 1))
        body, recs, counts, spans = part_text(side, words)
        c = covers[i]
        name = "%s.part%d.mp3" % (variant, i + 1)
        row = dict(
            i=i + 1, file=name,
            from_ayah=c["from_ayah"], to_ayah=c["to_ayah"],
            partial=c["partial"], words=len(words),
            section_t0=round(c["t0"], 2), section_t1=round(c["t1"], 2),
            planned=round(c["dur"], 2),
            cut_at=(None if i + 2 >= len(edges) else round(edges[i + 1], 2)))

        if not apply:
            row["duration"] = round(c["dur"], 2)
            table.append(row)
            continue

        dest = os.path.join(d, name)
        dur = cut_audio(src, dest, edges[i],
                        None if i + 2 >= len(edges) else edges[i + 1])

        known = [body[r["s"]:r["e"]] for r in recs]
        heard, ayat, stats, padded = align_part(dest, known, counts)

        # Pin the outer two words to where the speaking really begins and ends.
        # Each clamp may only move a word inwards, and never past its own other
        # edge, so a word keeps a span whatever the measurements say.
        speech_in, speech_out = edge_silence(dest, dur)
        if speech_in > heard[0]["t0"]:
            heard[0]["t0"] = ayat[0]["t0"] = min(
                speech_in, max(heard[0]["t0"], heard[0]["t1"] - 0.05))
        if heard[-1]["t1"] > speech_out:
            heard[-1]["t1"] = ayat[-1]["t1"] = max(
                speech_out, heard[-1]["t0"] + 0.05)

        for r, h in zip(recs, heard):
            r["t0"], r["t1"] = h["t0"], h["t1"]

        part_side = dict(
            label=side.get("label"), surah=side["surah"],
            start=c["from_ayah"], end=c["to_ayah"],
            section=key, part=i + 1, parts=len(edges) - 1,
            partial=c["partial"], duration=round(dur, 3),
            variant=variant, model=side.get("model"),
            provider=side.get("provider"), voice=side.get("voice"),
            style=side.get("style"), body=body, words=recs,
            ayat=ayat, spans=spans,
            char_count=len(body),
            timing_provider="whisper",
            timing_match_pct=stats["match_pct"],
            timing_quality="word-level, local (%.1f%% of words matched exactly)"
                           % stats["match_pct"],
            exact_alignment=stats["match_pct"] >= 99.0,
            aligned_padded=padded,
            cut_from=key, cut_at=(None if i + 2 >= len(edges)
                                  else round(edges[i + 1], 2)),
            cut_basis=sec.get("basis"), cut_why=sec.get("why"))

        dropped = whisperalign.dropped_phrases(body, recs)
        if dropped:
            part_side["content_warning"] = (
                "%d phrase(s) of the script are not in the audio" % len(dropped))
            part_side["dropped"] = dropped

        with open(os.path.join(d, "%s.part%d.json" % (variant, i + 1)), "w",
                  encoding="utf-8") as fh:
            json.dump(part_side, fh, ensure_ascii=False, separators=(",", ":"))

        row.update(duration=round(dur, 3), match=stats["match_pct"],
                   dropped=len(dropped),
                   first_word=round(recs[0]["t0"], 2),
                   last_word=round(recs[-1]["t1"], 2))
        table.append(row)

    meta = dict(key=key, surah=side["surah"], start=side["start"],
                end=side["end"], variant=variant, duration=side["duration"],
                basis=sec.get("basis"), why=sec.get("why"),
                decided_at=sec.get("decided_at"), parts=table)
    if apply:
        with open(os.path.join(d, variant + ".split.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(meta, fh, indent=1, ensure_ascii=False)
    return meta


def run(variant="prod", apply=False, path=DECISIONS):
    dec = decisions(path)
    limit = dec.get("limit") or 120.0
    rows, over, poor = [], [], []

    for sec in dec["sections"]:
        if not sec.get("cuts"):
            continue
        meta = split(dict(sec, decided_at=dec.get("decided_at")), variant, apply)
        rows.append(meta)
        for p in meta["parts"]:
            if p["duration"] > limit:
                over.append((meta["key"], p["i"], p["duration"]))
            if apply and (p.get("match", 100) < config.MIN_MATCH
                          or p.get("dropped")):
                poor.append((meta["key"], p["i"], p.get("match"),
                             p.get("dropped")))
        _say("  %-14s %6.1fs -> %s%s" % (
            meta["key"], meta["duration"],
            " + ".join("%.0fs" % p["duration"] for p in meta["parts"]),
            ("   match " + " ".join("%.1f%%" % p["match"]
                                    for p in meta["parts"])) if apply else ""))

    parts = sum(len(r["parts"]) for r in rows)
    _say("\n  %d sections, %d cuts, %d parts, %.1f min"
         % (len(rows), parts - len(rows), parts,
            sum(p["duration"] for r in rows for p in r["parts"]) / 60.0))
    _say("  longest part %.1fs (limit %.0fs)"
         % (max((p["duration"] for r in rows for p in r["parts"]), default=0),
            limit))
    if apply:
        ms = [p["match"] for r in rows for p in r["parts"]]
        _say("  alignment: worst %.1f%%, median %.1f%%, %d of %d at 100%%"
             % (min(ms), sorted(ms)[len(ms) // 2],
                sum(1 for m in ms if m >= 99.95), len(ms)))
    if over:
        _say("  STILL OVER: %s" % ", ".join("%s part %d %.1fs" % o for o in over))
    if poor:
        _say("  CONTENT: %s" % ", ".join("%s part %d %.1f%% %s dropped" % p
                                         for p in poor))
    if not apply:
        _say("\n  nothing written -- pass --apply to cut")
    return 0 if not (over or poor) else 1


def verify(variant="prod"):
    """
    Re-read what is on disk rather than trusting the table written beside it.

    Three questions: is every part there, does the file's own length agree with
    its sidecar, and do the parts together still carry the whole section's text
    once. The last is what catches a cut that lost or duplicated a word.
    """
    dec = decisions()
    bad, n = [], 0

    for sec in dec["sections"]:
        d = os.path.join(config.OUT, sec["key"])
        tbl = os.path.join(d, variant + ".split.json")
        if not os.path.exists(tbl):
            bad.append("%s: no part table" % sec["key"])
            continue
        with open(tbl, encoding="utf-8") as fh:
            meta = json.load(fh)
        with open(os.path.join(d, variant + ".json"), encoding="utf-8") as fh:
            whole = json.load(fh)

        joined, total = "", 0.0
        for p in meta["parts"]:
            f = os.path.join(d, p["file"])
            js = os.path.join(d, p["file"].replace(".mp3", ".json"))
            if not (os.path.exists(f) and os.path.exists(js)):
                bad.append("%s: %s incomplete" % (sec["key"], p["file"]))
                continue
            with open(js, encoding="utf-8") as fh:
                ps = json.load(fh)
            got = probe(f)
            n += 1
            if abs(got - ps["duration"]) > 0.05:
                bad.append("%s %s: sidecar says %.3fs, file is %.3fs"
                           % (sec["key"], p["file"], ps["duration"], got))
            if ps["words"] and ps["words"][-1]["t1"] > got + 0.05:
                bad.append("%s %s: last word ends %.2fs past the audio"
                           % (sec["key"], p["file"],
                              ps["words"][-1]["t1"] - got))
            joined += ps["body"]
            total += got

        # The parts' text, run together, must be the section's text exactly.
        # A dropped or duplicated word at a seam shows up here and nowhere else.
        if joined.replace(" ", "") != whole["body"].replace(" ", ""):
            bad.append("%s: the parts' text is not the section's text"
                       % sec["key"])
        if total < meta["duration"] - 1.0:
            bad.append("%s: parts total %.1fs against a %.1fs section"
                       % (sec["key"], total, meta["duration"]))

    _say("  %d parts measured across %d sections" % (n, len(dec["sections"])))
    for b in bad:
        _say("  %s" % b)
    _say("  %s" % ("every part matches its sidecar, and the parts carry the "
                   "whole text" if not bad else "%d problems" % len(bad)))
    return 0 if not bad else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--lock", action="store_true",
                    help="freeze the recommended cuts into decisions.json")
    ap.add_argument("--apply", action="store_true", help="cut and align")
    ap.add_argument("--verify", action="store_true",
                    help="re-measure what is on disk")
    ap.add_argument("--variant", default="prod")
    ap.add_argument("--decisions", default=DECISIONS)
    a = ap.parse_args(argv)

    if a.lock:
        p = lock(a.decisions)
        _say("  locked %d sections, %d cuts -> %s"
             % (len(p["sections"]),
                sum(len(s["cuts"]) for s in p["sections"]), a.decisions))
    if a.verify:
        return verify(a.variant)
    return run(a.variant, a.apply, a.decisions)


if __name__ == "__main__":
    raise SystemExit(main())
