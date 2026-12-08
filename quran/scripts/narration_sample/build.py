"""
Narration sampling harness -- orchestrator.

    python3 -m narration_sample.build cost      # what the sample will cost
    python3 -m narration_sample.build probe     # which models return alignment
    python3 -m narration_sample.build control   # free: concat existing mp3s
    python3 -m narration_sample.build render    # the paid renders
    python3 -m narration_sample.build harness   # write out/index.html
    python3 -m narration_sample.build all       # control + render + harness

Run from the scripts/ directory. Everything lands in
scripts/narration_sample/out/ (gitignored).
"""

import argparse
import glob
import json
import os
import sys

import shutil
import subprocess

from . import align, config, control, gemini, prosody, render, textsrc, timing
from . import postfx, whisperalign


def _say(*a):
    print(*a)
    sys.stdout.flush()


def _section_dir(sec):
    d = os.path.join(config.OUT, config.section_id(sec["surah"], sec["start"], sec["end"]))
    os.makedirs(d, exist_ok=True)
    return d


def _scripts_for(sec, var):
    """(script, spans, body_offset, ayat) for one section under one variant."""
    ayat = textsrc.section_ayat(sec["surah"], sec["start"], sec["end"],
                                text=var.get("text", "haleem"))
    script, spans, off = textsrc.build_script(ayat, direction=var.get("direction"))
    return script, spans, off, ayat


# ---------------------------------------------------------------- cost --------

def cmd_cost(args):
    provider = getattr(args, "provider", None) or config.PROVIDER
    total_chars = 0
    total_words = 0
    _say("%-34s %6s %7s  %s" % ("section", "ayat", "chars", "why"))
    for sec in config.SAMPLE_SECTIONS:
        ayat = textsrc.section_ayat(sec["surah"], sec["start"], sec["end"])
        body = " ".join(t for _, t in ayat)
        total_chars += len(body)
        total_words += len(body.split())
        _say("%-34s %6d %7d  %s" % (
            "%s %d:%d-%d" % (textsrc.surah_name(sec["surah"]), sec["surah"],
                             sec["start"], sec["end"]),
            len(ayat), len(body), sec["why"]))
    paid = [v for v in config.variants_for(provider) if v["provider"] != "local"]
    _say("")
    _say("provider: %s   paid variants: %d" % (provider, len(paid)))

    if provider == "gemini":
        # Gemini bills audio output at 25 tokens per second, plus text input.
        # The rate MATTERS: a slower voice bills more for identical text. These
        # are MEASURED over 9:48-51 with the style direction on, across four
        # en-GB low-pitch voices -- not an assumption. A flat 150 wpm (the old
        # value here) understated flash by 31%.
        itok = total_chars * len(paid) / 4.0
        for name, wpm, aud, txt in [
                ("Flash TTS standard", 114.25, 9.00, 0.50),
                ("Flash TTS batch   ", 114.25, 4.50, 0.25),
                ("Flash-Lite standard", 124.75, 6.00, 0.50),
                ("Flash-Lite batch   ", 124.75, 3.00, 0.25)]:
            secs = total_words / wpm * 60 * len(paid)
            atok = secs * 25
            _say("    %-20s $%.3f   (%.1f min audio @ %.0f wpm measured)"
                 % (name, atok / 1e6 * aud + itok / 1e6 * txt, secs / 60, wpm))
        _say("  Prices double on 2027-01-01.")
    else:
        billed = 0
        for var in paid:
            extra = len(var.get("direction") or "")
            billed += total_chars + (extra + 1) * len(config.SAMPLE_SECTIONS)
        _say("  %d billable characters (1 credit each)" % billed)
        _say("    $%.2f of credits at the Scale rate ($299 / 1.8M)"
             % (billed / 1_800_000 * 299))
        _say("    = %.0f%% of a Creator month (121k credits)" % (billed / 121_000 * 100))


# --------------------------------------------------------------- probe --------

def cmd_probe(args):
    problem = render._key_problem(config.ELEVEN_API_KEY)
    if problem:
        _say("%s\n  Edit %s and retry." % (problem, render.ENV_PATH))
        return 1
    _say("probing which models return character alignment...")
    for r in render.probe():
        if r.get("ok"):
            _say("  %-24s alignment=%-5s chars=%-5s audio=%d B"
                 % (r["model"], r["alignment"], r["chars"], r["audio_bytes"]))
        else:
            _say("  %-24s FAILED  %s" % (r["model"], r.get("error")))
    _say("\nSet NARRATION_MODEL in .env to whichever you want to use.")


# ------------------------------------------------------------- control --------

def cmd_control(args):
    var = config.variant("control_itani_perayah")
    for sec in config.SAMPLE_SECTIONS:
        d = _section_dir(sec)
        dest = os.path.join(d, var["key"] + ".mp3")
        side = control.concat(sec["surah"], sec["start"], sec["end"], dest)
        _, spans, off, ayat = _scripts_for(sec, var)
        side.update(dict(
            surah=sec["surah"], start=sec["start"], end=sec["end"],
            variant=var["key"], label=var["label"],
            text_source=var["text"], packaging=var["packaging"],
            duration=side["ayat"][-1]["t1"] if side["ayat"] else 0,
        ))
        body = " ".join(t for _, t in ayat)
        side["body"] = body
        side["spans"] = spans
        with open(os.path.join(d, var["key"] + ".json"), "w", encoding="utf-8") as fh:
            json.dump(side, fh, ensure_ascii=False)
        _say("  control %d:%d-%d -> %.1fs" % (sec["surah"], sec["start"], sec["end"], side["duration"]))


# -------------------------------------------------------------- render --------

def _write_sidecar(d, key, side):
    with open(os.path.join(d, key + ".json"), "w", encoding="utf-8") as fh:
        json.dump(side, fh, ensure_ascii=False)


def _base_meta(sec, var, body, spans):
    return dict(surah=sec["surah"], start=sec["start"], end=sec["end"],
                variant=var["key"], label=var["label"],
                provider=var["provider"], packaging=var["packaging"],
                text_source=var.get("text"), body=body, spans=spans)


# ---- ElevenLabs paths (timings come free with the audio) --------------------

def _el_section(sec, var, d, model, seed):
    script, spans, off, ayat = _scripts_for(sec, var)
    audio, alignment, info = render.speak(
        script, var["voice"], model=model, settings=var.get("settings"), seed=seed)
    if not info["has_alignment"]:
        raise render.RenderError(
            "model %s returned no alignment; run `probe` and set NARRATION_MODEL" % model)
    body = script[off:]
    side = align.build_sidecar(
        alignment, script, off, spans, textsrc.word_spans(body),
        meta=dict(_base_meta(sec, var, body, spans),
                  direction=var.get("direction"),
                  timing_provider="elevenlabs-inline",
                  timing_quality="character alignment from the same generation",
                  **info))
    with open(os.path.join(d, var["key"] + ".mp3"), "wb") as fh:
        fh.write(audio)
    side["duration"] = side["ayat"][-1]["t1"] if side["ayat"] else 0
    _write_sidecar(d, var["key"], side)
    return side


def _el_per_ayah(sec, var, d, model, seed):
    ayat = textsrc.section_ayat(sec["surah"], sec["start"], sec["end"],
                                text=var.get("text", "haleem"))
    chunks, pairs = [], []
    for i, (num, txt) in enumerate(ayat):
        audio, alignment, _ = render.speak(
            txt, var["voice"], model=model, settings=var.get("settings"), seed=seed,
            previous_text=(ayat[i - 1][1] if i else None),
            next_text=(ayat[i + 1][1] if i + 1 < len(ayat) else None))
        chunks.append(audio)
        ends = alignment.get("character_end_times_seconds") or [0]
        pairs.append((num, float(ends[-1]) if ends else 0.0))
    dest = os.path.join(d, var["key"] + ".mp3")
    with open(dest, "wb") as fh:
        for c in chunks:
            fh.write(c)
    side = align.ayah_sidecar_from_durations(pairs)
    _, spans, _, _ = _scripts_for(sec, var)
    side.update(_base_meta(sec, var, " ".join(t for _, t in ayat), spans))
    side.update(timing_provider="file-boundaries", timing_quality="exact (one file per ayah)")
    side["duration"] = side["ayat"][-1]["t1"] if side["ayat"] else 0
    _write_sidecar(d, var["key"], side)
    return side


# ---- Gemini paths (audio only; timings come from timing.py) -----------------

def _content_fault(side):
    """
    (pct, [missing phrases]) if the audio does not contain its script, else None.
    """
    pct = side.get("timing_match_pct")
    if pct is None or pct >= config.MIN_MATCH:
        return None
    return pct, whisperalign.dropped_phrases(side.get("body", ""),
                                             side.get("words") or [])


def _gem_section(sec, var, d, model, seed):
    """
    Render one section, and refuse to accept audio that is missing words.

    Gemini TTS silently drops text on repetitive passages. Ar-Rahman 55:47-54,
    whose refrain falls four times in eight ayat, came back having spoken it
    three times -- 17 words absent. The audio was fluent, the sidecar was
    internally consistent, every structural check passed, and the omission was
    inaudible unless you were following the text. The only thing that gave it
    away was whisper's match rate: 76.4%, where every other section of the
    surah scored 96-100%. An earlier render of the same script had come back
    complete, so the fault is non-deterministic and a retry is the fix.

    So the match rate is not a quality metric here, it is a content check, and
    it is worth spending quota on: for scripture, audio that omits a verse is
    a far worse failure than audio that is merely aligned imprecisely. The
    best attempt is kept, never the newest, so a retry can only improve the
    section.
    """
    dest = os.path.join(d, var["key"] + ".mp3")
    stash = os.path.join(d, var["key"] + ".best.mp3")
    best = None
    try:
        for n in range(1, config.TTS_ATTEMPTS + 1):
            try:
                side = _gem_section_once(sec, var, d, model, seed)
            except (gemini.GeminiError, render.RenderError):
                # Out of quota, or the API refused. If an earlier attempt is
                # banked, ship it flagged rather than lose the section.
                if best is None:
                    raise
                break
            fault = _content_fault(side)
            if fault is None:
                return side
            pct, missing = fault
            _say("    %s%% matched -- audio is missing: %s"
                 % (pct, " / ".join(missing) or "(no contiguous run)"))
            if best is None or pct > best[0]:
                shutil.copyfile(dest, stash)
                best = (pct, side)
            if n < config.TTS_ATTEMPTS:
                _say("    re-rendering (attempt %d of %d)" % (n + 1, config.TTS_ATTEMPTS))
        # Every attempt fell short. Ship the least-bad one, flagged in the
        # sidecar so nothing downstream treats it as sound.
        pct, side = best
        shutil.copyfile(stash, dest)
        side = dict(side, content_warning=(
            "%s%% of words matched the audio after %d attempt(s); the audio "
            "appears not to contain the whole script" % (pct, config.TTS_ATTEMPTS)))
        _write_sidecar(d, var["key"], side)
        _say("    WARNING: kept best of %d attempts at %s%% matched"
             % (config.TTS_ATTEMPTS, pct))
        return side
    finally:
        if os.path.exists(stash):
            os.remove(stash)


def _gem_section_once(sec, var, d, model, seed):
    ayat = textsrc.section_ayat(sec["surah"], sec["start"], sec["end"],
                                text=var.get("text", "haleem"))
    # No direction tag in the text: Gemini takes style out of band, so the
    # transcript stays verbatim and body_offset is always zero.
    body, spans, _ = textsrc.build_script(ayat, direction=None)
    wav, info = gemini.speak(body, var["voice"], style=var.get("style"), model=model)
    dest = os.path.join(d, var["key"] + ".mp3")
    gemini.wav_to_mp3(wav, dest)
    # Keep the unprocessed render. Pitch processing used to happen in place,
    # which destroyed the only copy that had never been through a filter --
    # so when the shift turned out to be damaging the audio, every section
    # had to be re-rendered at the cost of quota to try anything else. With
    # the raw kept, changing pitch target or method is free (`build repitch`).
    raw = os.path.join(d, var["key"] + ".raw.mp3")
    shutil.copyfile(dest, raw)
    # Pitch shift BEFORE alignment, so the timings describe the audio that
    # actually ships rather than an unshifted intermediate nobody hears.
    method = var.get("pitch_method", "tape")
    if var.get("pitch_target"):
        tmp = dest + ".shift.mp3"
        _, got, total = postfx.shift_to(dest, tmp, var["pitch_target"], method)
        os.replace(tmp, dest)
        _say("    pitch -> %.1f Hz (target %.1f, %+.2f st applied, %s)"
             % (got, var["pitch_target"], total, method))
        if abs(total) > config.MAX_SHIFT_ST:
            _say("    NOTE: %+.2f st is past the %.1f st cap -- this render "
                 "landed far from target; re-rolling it would cost one "
                 "request and sound better" % (total, config.MAX_SHIFT_ST))
        info = dict(info, pitch_target=var["pitch_target"],
                    pitch_measured_hz=round(got, 1),
                    pitch_shift=round(total, 2), pitch_method=method)
    elif var.get("pitch_shift"):
        tmp = dest + ".shift.mp3"
        postfx.shift(dest, tmp, var["pitch_shift"], method)
        os.replace(tmp, dest)
        info = dict(info, pitch_shift=var["pitch_shift"], pitch_method=method)
    ayat_t, words, tinfo = timing.build(dest, body, spans, textsrc.word_spans(body))
    side = dict(_base_meta(sec, var, body, spans))
    side.update(info); side.update(tinfo)
    side.update(ayat=ayat_t, words=words,
                unplaced_characters=0, char_count=len(body),
                duration=control.probe_duration(dest),
                style=var.get("style"))
    _write_sidecar(d, var["key"], side)
    return side


def _gem_per_ayah(sec, var, d, model, seed):
    ayat = textsrc.section_ayat(sec["surah"], sec["start"], sec["end"],
                                text=var.get("text", "haleem"))
    # Resume: a per-ayah variant costs one API request per ayah, and the free
    # tier allows only 10 a day, so a 13-ayah section can never finish in one
    # run. Parts already on disk are reused and kept, so each run only spends
    # quota on what is still missing.
    parts = []
    missing = 0
    for num, txt in ayat:
        part = os.path.join(d, "_tmp_%s_%03d.mp3" % (var["key"], num))
        if os.path.exists(part) and os.path.getsize(part) > 1024:
            parts.append((num, part))
            continue
        missing += 1
        wav, _ = gemini.speak(txt, var["voice"], style=var.get("style"), model=model)
        gemini.wav_to_mp3(wav, part)
        # Shift each part, not the concatenation: per-ayah timings come from
        # the parts' own durations, so shifting after they were measured would
        # leave every boundary describing audio that no longer exists.
        if var.get("pitch_shift"):
            tmp = part + ".shift.mp3"
            postfx.shift(part, tmp, var["pitch_shift"],
                         var.get("pitch_method", "tape"))
            os.replace(tmp, part)
        parts.append((num, part))
    if missing:
        _say("    rendered %d new ayah part(s), reused %d"
             % (missing, len(parts) - missing))
    dest = os.path.join(d, var["key"] + ".mp3")
    pairs = [(n, control.probe_duration(f)) for n, f in parts]
    listfile = os.path.join(d, "_concat_%s.txt" % var["key"])
    with open(listfile, "w", encoding="utf-8") as fh:
        for _, f in parts:
            fh.write("file '%s'\n" % f.replace("'", "'\\''"))
    subprocess.check_call(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat",
                           "-safe", "0", "-i", listfile, "-c", "copy", dest])
    os.unlink(listfile)
    # The parts are deliberately kept: they are what makes a resume possible,
    # and they live in out/, which is scratch.
    body, spans, _ = textsrc.build_script(ayat, direction=None)
    side = align.ayah_sidecar_from_durations(pairs)
    side.update(_base_meta(sec, var, body, spans))
    side.update(provider="gemini", timing_provider="file-boundaries",
                timing_quality="exact (one render per ayah)",
                duration=side["ayat"][-1]["t1"] if side["ayat"] else 0,
                style=var.get("style"))
    _write_sidecar(d, var["key"], side)
    return side


_DISPATCH = {
    ("elevenlabs", "section"): _el_section,
    ("elevenlabs", "ayah"): _el_per_ayah,
    ("gemini", "section"): _gem_section,
    ("gemini", "ayah"): _gem_per_ayah,
}


def cmd_render(args):
    provider = getattr(args, "provider", None) or config.PROVIDER
    model = args.model or (gemini.DEFAULT_MODEL if provider == "gemini"
                           else config.DEFAULT_MODEL)
    wanted = args.variants.split(",") if args.variants else None
    _say("provider: %s   model: %s" % (provider, model))
    rc = 0
    only = set(getattr(args, "sections", None).split(",")) if getattr(
        args, "sections", None) else None
    for sec in config.SAMPLE_SECTIONS:
        if only and ("%d:%d-%d" % (sec["surah"], sec["start"], sec["end"])
                     not in only):
            continue
        d = _section_dir(sec)
        for var in config.variants_for(provider):
            if var["packaging"] == "local":
                continue
            if wanted and var["key"] not in wanted:
                continue
            if os.path.exists(os.path.join(d, var["key"] + ".mp3")) and not args.force:
                _say("  skip (exists) %s %d:%d-%d"
                     % (var["key"], sec["surah"], sec["start"], sec["end"]))
                continue
            fn = _DISPATCH.get((var["provider"], var["packaging"]))
            if not fn:
                _say("  no renderer for %s/%s" % (var["provider"], var["packaging"]))
                continue
            _say("  render %s %d:%d-%d ..."
                 % (var["key"], sec["surah"], sec["start"], sec["end"]))
            try:
                side = fn(sec, var, d, model, args.seed)
            except (render.RenderError, gemini.GeminiError, timing.TimingError) as exc:
                _say("    ERROR: %s" % exc)
                return 1
            _say("    %.1fs  timings=%s (%s)"
                 % (side.get("duration") or 0, side.get("timing_provider"),
                    side.get("timing_quality")))
    return rc


# --------------------------------------------------------------- surah --------

def cmd_surah(args):
    """
    Render every thematic section of one surah, as the site actually divides it.

    Resumable: a section whose audio already exists is skipped, so an
    interrupted run costs nothing to restart. This is the shape the full
    1,222-section run will take.
    """
    var = config.variant(args.variant)
    secs = config.sections_for_surah(args.surah)
    _say("surah %d: %d thematic sections, variant %s"
         % (args.surah, len(secs), var["key"]))
    fn = _DISPATCH[(var["provider"], var["packaging"])]
    # Re-render named sections only. At 1,222 sections a single failure must be
    # repairable without re-spending quota on everything around it.
    only = set(args.sections.split(",")) if getattr(args, "sections", None) else None
    done = skipped = 0
    for sec in secs:
        if only and ("%d:%d-%d" % (sec["surah"], sec["start"], sec["end"])) not in only:
            continue
        d = _section_dir(sec)
        dest = os.path.join(d, var["key"] + ".mp3")
        tag = "%d:%d-%d" % (sec["surah"], sec["start"], sec["end"])
        if os.path.exists(dest) and not args.force:
            _say("  skip %-12s (exists)" % tag)
            skipped += 1
            continue
        _say("  render %-12s ..." % tag)
        try:
            side = fn(sec, var, d, args.model or config.PROD_TTS_MODEL, None)
        except (render.RenderError, gemini.GeminiError, timing.TimingError) as exc:
            _say("    ERROR: %s" % exc)
            return 1
        _say("    %.1fs  %s  %s%% matched"
             % (side.get("duration") or 0, side.get("timing_provider"),
                side.get("timing_match_pct")))
        done += 1
    _say("\n  rendered %d, skipped %d" % (done, skipped))
    return 0


# -------------------------------------------------------------- verify --------

def cmd_verify(args):
    """
    Does each sidecar actually describe its audio?

    A sidecar can be wrong in ways nothing else notices: times that run
    backwards, a word count that drifted from the body, spans pointing at
    whitespace, a word placed outside the ayah it is attributed to. Every one
    of those shows up as highlighting that silently lies, and none of them
    raises an error at render time. At 1,222 sections these cannot be checked
    by hand, so they are checked here.
    """
    wanted = args.variants.split(",") if args.variants else None
    bad_total = 0
    # Without --surah this checks the hand-picked stress cases, which are not
    # the sections the site actually serves.
    secs = (config.sections_for_surah(args.surah) if getattr(args, "surah", None)
            else config.SAMPLE_SECTIONS)
    for sec in secs:
        d = _section_dir(sec)
        for var in config.variants_for(getattr(args, "provider", None) or config.PROVIDER):
            if wanted and var["key"] not in wanted:
                continue
            mp3 = os.path.join(d, var["key"] + ".mp3")
            js = os.path.join(d, var["key"] + ".json")
            if not (os.path.exists(mp3) and os.path.exists(js)):
                continue
            with open(js, encoding="utf-8") as fh:
                j = json.load(fh)
            dur = control.probe_duration(mp3)
            body, ayat, words = j.get("body", ""), j.get("ayat", []), j.get("words", [])
            fails = []
            if abs((j.get("duration") or 0) - dur) > 0.5:
                fails.append("duration %.2f != audio %.2f" % (j.get("duration") or 0, dur))
            if any(ayat[i]["t1"] > ayat[i + 1]["t0"] + 1e-6 for i in range(len(ayat) - 1)):
                fails.append("ayah spans overlap or run backwards")
            if any((a.get("t1") or 0) > dur + 0.5 for a in ayat):
                fails.append("an ayah span runs past the end of the audio")
            if words:
                if len(words) != len(body.split()):
                    fails.append("%d words vs %d in body" % (len(words), len(body.split())))
                if any(words[i]["t0"] > words[i + 1]["t0"] + 1e-6
                       for i in range(len(words) - 1)):
                    fails.append("word times run backwards")
                if any(not (0 <= w["t0"] <= w["t1"] <= dur + 0.5) for w in words):
                    fails.append("a word time lies outside the audio")
                if any(not body[w["s"]:w["e"]].strip() for w in words):
                    fails.append("a word span points at whitespace")
                byn = {a["a"]: a for a in ayat}
                stray = sum(1 for w in words
                            if w.get("a") in byn
                            and not (byn[w["a"]]["t0"] - 0.35 <= w["t0"]
                                     <= byn[w["a"]]["t1"] + 0.35))
                if stray:
                    fails.append("%d words outside their own ayah" % stray)
            # Every structural check above passed on a section that was
            # missing 17 words: they ask whether the sidecar is
            # self-consistent, not whether the audio says what it claims.
            pct = j.get("timing_match_pct")
            if j.get("content_warning"):
                fails.append("content: %s" % j["content_warning"])
            elif pct is not None and pct < config.MIN_MATCH:
                missing = whisperalign.dropped_phrases(body, words)
                fails.append("only %s%% of words matched the audio%s"
                             % (pct, "; missing: " + " / ".join(missing)
                                if missing else ""))
            tag = "%s %d:%d-%d" % (var["key"], sec["surah"], sec["start"], sec["end"])
            if fails:
                bad_total += 1
                _say("  FAIL %-34s %s" % (tag, "; ".join(fails)))
            else:
                _say("  ok   %-34s %d ayat, %d words, %.1fs, %s %s%%"
                     % (tag, len(ayat), len(words), dur,
                        j.get("timing_provider") or "no timings",
                        pct if pct is not None else "-"))
    _say("\n  %s" % ("all sidecars consistent with their audio" if not bad_total
                     else "%d sidecar(s) FAILED" % bad_total))
    return 1 if bad_total else 0


# ------------------------------------------------------------- harness --------

def cmd_repitch(args):
    """
    Re-derive the shipped audio from the kept raw render. Spends no TTS quota.

    Pitch target and method stopped being one-way decisions once the raw
    render is kept: this re-applies them from the untouched original, so the
    output always carries exactly one generation of processing no matter how
    many times the settings change. Timings are rebuilt afterwards because
    they describe the audio that ships.

    A section with no `.raw.mp3` predates that change and cannot be repitched
    -- its only copy was already processed in place. Those need re-rendering.
    """
    var = config.variant(args.variant)
    secs = (config.sections_for_surah(args.surah) if getattr(args, "surah", None)
            else config.SAMPLE_SECTIONS)
    target = args.target if args.target is not None else var.get("pitch_target")
    method = args.method or var.get("pitch_method") or config.PROD_PITCH_METHOD
    _say("repitch: %s" % ("target %s Hz, method %s" % (target, method)
                          if target else "no pitch target -- shipping the raw render"))
    done = noraw = 0
    for sec in secs:
        d = _section_dir(sec)
        key = var["key"]
        raw = os.path.join(d, key + ".raw.mp3")
        dest = os.path.join(d, key + ".mp3")
        js = os.path.join(d, key + ".json")
        tag = "%d:%d-%d" % (sec["surah"], sec["start"], sec["end"])
        if not os.path.exists(raw):
            if os.path.exists(dest):
                _say("  %-12s no raw render kept -- needs a re-render" % tag)
                noraw += 1
            continue
        tmp = dest + ".repitch.mp3"
        if target:
            _, got, total = postfx.shift_to(raw, tmp, target, method)
        else:
            # No target means ship the render untouched. It still HAS a pitch,
            # so measure it: recording 0.0 would put a number in the sidecar
            # that is not merely unset but false.
            shutil.copyfile(raw, tmp)
            m = prosody.measure(tmp)
            got, total = (m["median_hz"] if m else 0.0), 0.0
        os.replace(tmp, dest)
        side = json.load(open(js, encoding="utf-8")) if os.path.exists(js) else {}
        body, spans = side.get("body") or "", side.get("spans") or []
        if body and spans:
            ayat, words, info = timing.build(dest, body, spans,
                                             textsrc.word_spans(body))
            side.update(info); side.update(ayat=ayat, words=words)
        side.update(pitch_target=(target or None),
                    pitch_measured_hz=round(got, 1),
                    pitch_shift=round(total, 2),
                    pitch_method=(method if target else None),
                    duration=control.probe_duration(dest))
        _write_sidecar(d, key, side)
        flag = "  <-- past the %.1f st cap" % config.MAX_SHIFT_ST \
            if abs(total) > config.MAX_SHIFT_ST else ""
        _say("  %-12s %.1f Hz (%s)%s" % (
            tag, got, ("%+.2f st, %s" % (total, method)) if target else "unprocessed",
            flag))
        done += 1
    _say("\n  repitched %d%s" % (done, ", %d need re-rendering" % noraw if noraw else ""))
    return 0


def cmd_retime(args):
    """
    Recompute timings for audio already on disk. Spends no TTS quota.

    The audio and the timings are independent artifacts: the sidecar's text,
    spans and duration stay as they were, and only the timing fields are
    replaced. That means a better aligner can be rolled over every existing
    render without paying to generate any of it again.
    """
    only = set(args.variants.split(",")) if args.variants else None
    skip_exact = not args.force
    touched = failed = skipped = 0
    for sec in config.SAMPLE_SECTIONS:
        d = _section_dir(sec)
        if not os.path.isdir(d):
            continue
        for sidecar in sorted(glob.glob(os.path.join(d, "*.json"))):
            key = os.path.basename(sidecar)[:-5]
            if only and key not in only:
                continue
            mp3 = sidecar[:-5] + ".mp3"
            if not os.path.exists(mp3):
                continue
            side = json.load(open(sidecar, encoding="utf-8"))
            # A per-ayah variant's boundaries are exact file lengths already;
            # re-deriving them from audio would only make them worse.
            if side.get("timing_provider") == "file-boundaries":
                skipped += 1
                continue
            if skip_exact and side.get("exact_alignment"):
                skipped += 1
                continue
            body = side.get("body") or ""
            spans = side.get("spans") or []
            if not body or not spans:
                continue
            try:
                ayat, words, info = timing.build(
                    mp3, body, spans, textsrc.word_spans(body))
            except Exception as exc:  # noqa: BLE001 - report, keep going
                _say("  %s/%s FAILED: %s" % (os.path.basename(d), key, str(exc)[:120]))
                failed += 1
                continue
            side["ayat"] = ayat
            side["words"] = words
            for k in ("timing_provider", "timing_quality", "exact_alignment",
                      "timing_match_pct", "notes"):
                if k in info:
                    side[k] = info[k]
                elif k in side and k == "notes":
                    side.pop(k, None)
            _write_sidecar(d, key, side)
            _say("  %s/%-22s %s (%d ayat, %d words)"
                 % (os.path.basename(d), key, info["timing_provider"],
                    len(ayat), len(words)))
            touched += 1
    _say("retimed %d, skipped %d, failed %d" % (touched, skipped, failed))
    return 1 if failed and not touched else 0


def cmd_harness(args):
    from . import harness
    path = harness.write()
    _say("wrote %s" % path)


def cmd_all(args):
    cmd_control(args)
    rc = cmd_render(args)
    # Write the harness even if the paid renders failed, so the control is
    # still listenable and the page shows what is missing.
    cmd_harness(args)
    return rc


def main(argv=None):
    p = argparse.ArgumentParser(prog="narration_sample.build")
    sub = p.add_subparsers(dest="cmd")
    for name, fn in [("cost", cmd_cost), ("probe", cmd_probe), ("control", cmd_control),
                     ("render", cmd_render), ("retime", cmd_retime),
                     ("verify", cmd_verify), ("surah", cmd_surah),
                     ("repitch", cmd_repitch),
                     ("harness", cmd_harness), ("all", cmd_all)]:
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        if name in ("cost",):
            s.add_argument("--provider", default=None,
                           choices=["gemini", "elevenlabs"])
        if name in ("surah",):
            s.add_argument("surah", type=int)
            s.add_argument("--sections", default=None,
                           help="comma-separated s:a-b to render only those")
            s.add_argument("--variant", default="prod")
            s.add_argument("--model", default=None)
            s.add_argument("--force", action="store_true")
        if name == "repitch":
            s.add_argument("--surah", type=int, default=None)
            s.add_argument("--variant", default="prod")
            s.add_argument("--target", type=float, default=None,
                           help="pitch target Hz (default: the variant's)")
            s.add_argument("--method", default=None,
                           help="tape | rubberband")
        if name in ("verify",):
            s.add_argument("--surah", type=int, default=None,
                           help="verify this surah's real thematic sections")
            s.add_argument("--variants", default=None,
                           help="comma-separated variant keys")
            s.add_argument("--provider", default=None,
                           choices=["gemini", "elevenlabs"])
        if name in ("retime",):
            s.add_argument("--variants", default=None,
                           help="comma-separated variant keys")
            s.add_argument("--force", action="store_true",
                           help="also redo variants that already have exact timings")
        if name in ("render", "all"):
            s.add_argument("--model", default=None)
            s.add_argument("--provider", default=None,
                           choices=["gemini", "elevenlabs"])
            s.add_argument("--seed", type=int, default=20261206)
            s.add_argument("--variants", default=None, help="comma-separated variant keys")
            s.add_argument("--sections", default=None,
                           help="comma-separated 'surah:start-end' to limit to")
            s.add_argument("--force", action="store_true")
    args = p.parse_args(argv)
    if not getattr(args, "fn", None):
        p.print_help()
        return 0
    os.makedirs(config.OUT, exist_ok=True)
    return args.fn(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
