"""
The whole-Qur'an run, over the Batch API.

Why this exists: the interactive endpoint is capped at 100 TTS requests a day,
which puts 1,110 sections eleven days out. Batch does not touch that cap (a
120-request job is accepted) and is half price, so the run becomes a question
of hours rather than days.

The one thing that had to be proved first was the delivery direction. The
approved voice comes from a sustained style direction, and batch speaks only
`generateContent`, which has no `annotations` field. Four routes fail -- and
fail in a way that is easy to mistake for success, because three of them are
accepted at submit time and only break when the job executes:

    annotations on the part          HTTP 400, unknown name
    style inside speechConfig        HTTP 400, unknown name
    systemInstruction                accepted, then "invalid argument"
    direction in the text            accepted, and READ ALOUD verbatim

The route that works is `speechMetadata` as a sibling of `text` INSIDE the
part. Measured on 61:7-9 against the approved interactive render:

    interactive + annotation  (approved)    35.4s   127.3 wpm
    batch + speechMetadata                  35.1s   128.0 wpm
    batch, no direction                     25.1s   179.1 wpm

So the direction is what holds the pace, and in batch it must live in the part.
Anything that silently drops it yields a render 41% faster than the one that
was approved -- audible immediately, but only if someone listens, which is why
`harvest` checks pace against the section's own word count and flags outliers.

Two phases, deliberately decoupled, because a job may take up to 24 hours:

    submit    build JSONL -> Files API -> batchGenerateContent, and record the
              job on disk so nothing has to be remembered between runs
    harvest   poll, download, write audio, align locally, write sidecars

Alignment is local and costs no quota, so a harvest can be re-run freely.
"""

import base64
import glob
import json
import os
import shutil
import sys
import time
import zlib

import requests

from . import config, control, gemini, postfx, textsrc, timing

B = "https://generativelanguage.googleapis.com/v1beta"
UPLOAD = "https://generativelanguage.googleapis.com/upload/v1beta/files"
JOBS = os.path.join(config.OUT, "_batch_jobs")

# The cap is on tokens enqueued across all ACTIVE jobs for a model, so waves
# run one after another rather than all at once. Tier 1 publishes 100,000 for
# Flash TTS; the 3.8 models are not in the table, so this stays conservative
# and the submit path reports what the API actually says.
TOKEN_BUDGET = int(os.environ.get("NARRATION_BATCH_BUDGET", "90000"))

# Interactive renders are rationed at 100/day, so the interactive path can only
# afford TTS_ATTEMPTS=2. Batch costs no quota, so a drop-prone section can be
# re-rolled several times for pennies -- the only reason not to is turnaround.
MAX_ATTEMPTS = int(os.environ.get("NARRATION_BATCH_ATTEMPTS", "4"))


def _say(*a):
    print(*a)
    sys.stdout.flush()


def _h(json_body=True):
    h = {"x-goog-api-key": gemini._key()}
    if json_body:
        h["Content-Type"] = "application/json"
    return h


# ---- requests ---------------------------------------------------------------

def _seed_for(key, attempt):
    """
    A stable seed per (section, attempt).

    TTS is deterministic: re-sending a section that dropped text returns byte
    for byte the same drop, so a plain retry is wasted. Measured on 55:54-61,
    which loses its refrain at the default settings:

        default / temperature 1.0 / temperature 1.5   80.7%  (all identical)
        seed 7                                        79.5%
        seed 99                                       98.8%

    Temperature is accepted but changes nothing that matters; the seed is what
    moves the result. Deriving it from the key keeps each attempt reproducible,
    so a section that finally came out right can be rebuilt exactly.
    """
    h = zlib.crc32(("%s#%d" % (key, attempt)).encode("utf-8"))
    return (h % 2147483646) + 1


def section_request(sec, var, model, attempt=1):
    """
    One section -> (key, jsonl line dict, body, spans).

    The direction goes in `speechMetadata` on the part. It is NEVER put in the
    text: batch reads an in-text direction out loud.
    """
    ayat = textsrc.section_ayat(sec["surah"], sec["start"], sec["end"],
                                text=var.get("text", "haleem"))
    body, spans, off = textsrc.build_script(ayat, direction=None)
    assert off == 0, "batch must send a verbatim transcript"
    part = {"text": body}
    if var.get("style"):
        part["speechMetadata"] = {"style": var["style"]}
    key = config.section_id(sec["surah"], sec["start"], sec["end"])
    gc = {"responseModalities": ["AUDIO"],
          "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig":
                                           {"voiceName": var["voice"]}}}}
    # First attempt unseeded, so it reproduces the renders already approved;
    # every retry carries a seed, because without one it would be identical.
    if attempt > 1:
        gc["seed"] = _seed_for(key, attempt)
    line = {"key": key, "request": {
        "contents": [{"role": "user", "parts": [part]}],
        "generationConfig": gc}}
    return key, line, body, spans


def _enqueued_keys():
    """
    Keys that are already paid for but not yet on disk.

    A wave can SUCCEED long before its 465 sections finish aligning locally,
    because alignment is the slow half. During that window the sections have no
    files yet, so a disk-based `pending()` would happily enqueue them a second
    time -- paying twice and, worse, overlapping two jobs that write the same
    paths. A job's keys therefore count as taken until its record is marked
    `.done`, whatever the job's own state says.
    """
    taken = set()
    for p in job_records():                     # *.json only; *.done excluded
        try:
            with open(p, encoding="utf-8") as fh:
                for k in json.load(fh).get("keys") or []:
                    taken.add(k.split("~")[0])
        except (OSError, ValueError):
            continue
    return taken


def _attempts_so_far(key, var):
    js = os.path.join(config.OUT, key, var["key"] + ".json")
    try:
        with open(js, encoding="utf-8") as fh:
            return int(json.load(fh).get("attempts") or 1)
    except (OSError, ValueError, TypeError):
        return 0


def _est_tokens(body):
    """1.212 tokens/word, measured over 25 sections with countTokens."""
    return int(len(body.split()) * 1.212) + 8


def pending(surahs, var, model, retry_bad=True):
    """
    Sections that still need a render.

    A section counts as unfinished when it has no audio -- and also when the
    audio it has does not contain its own script. Gemini silently drops text on
    repetitive passages (55:54-61 came back missing the refrain and 16 of its
    83 words), so a file on disk is not evidence of a usable render. Because
    batch costs no quota, a flagged section is simply re-enqueued until it
    passes or the attempt budget runs out, and `_finish` keeps whichever
    attempt matched best.
    """
    out = []
    taken = _enqueued_keys()
    for s in surahs:
        for sec in config.sections_for_surah(s):
            key = config.section_id(sec["surah"], sec["start"], sec["end"])
            if key in taken:
                continue
            mp3 = os.path.join(config.OUT, key, var["key"] + ".mp3")
            js = os.path.join(config.OUT, key, var["key"] + ".json")
            if not (os.path.exists(mp3) and os.path.exists(js)):
                out.append(sec)
                continue
            if not retry_bad:
                continue
            try:
                with open(js, encoding="utf-8") as fh:
                    side = json.load(fh)
            except (OSError, ValueError):
                out.append(sec)
                continue
            pct = side.get("timing_match_pct")
            tries = int(side.get("attempts") or 1)
            if pct is not None and pct < config.MIN_MATCH \
                    and tries < MAX_ATTEMPTS:
                out.append(sec)
    return out


# ---- files api --------------------------------------------------------------

def upload_jsonl(path, display_name):
    size = os.path.getsize(path)
    start = requests.post(
        UPLOAD,
        headers=dict(_h(), **{"X-Goog-Upload-Protocol": "resumable",
                              "X-Goog-Upload-Command": "start",
                              "X-Goog-Upload-Header-Content-Length": str(size),
                              "X-Goog-Upload-Header-Content-Type": "application/jsonl"}),
        json={"file": {"display_name": display_name}}, timeout=120)
    if start.status_code != 200:
        raise gemini.GeminiError("upload start %d: %s" % (start.status_code,
                                                          start.text[:300]))
    url = start.headers.get("X-Goog-Upload-URL") or start.headers.get("x-goog-upload-url")
    if not url:
        raise gemini.GeminiError("no upload URL in headers: %s" % dict(start.headers))
    with open(path, "rb") as fh:
        fin = requests.post(url, headers={
            "Content-Length": str(size),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize"}, data=fh, timeout=1200)
    if fin.status_code != 200:
        raise gemini.GeminiError("upload finalize %d: %s" % (fin.status_code,
                                                             fin.text[:300]))
    return fin.json()["file"]["name"]


def download_file(name, dest):
    r = requests.get("%s/%s:download?alt=media" % (B, name), headers=_h(False),
                     timeout=1800, stream=True)
    if r.status_code != 200:
        raise gemini.GeminiError("download %d: %s" % (r.status_code, r.text[:300]))
    with open(dest, "wb") as fh:
        for chunk in r.iter_content(1 << 20):
            fh.write(chunk)
    return dest


# ---- job records ------------------------------------------------------------

def _record(job, keys, variant, model):
    os.makedirs(JOBS, exist_ok=True)
    p = os.path.join(JOBS, job.replace("/", "_") + ".json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(dict(job=job, keys=keys, variant=variant, model=model,
                       submitted=time.time()), fh)
    return p


def job_records():
    return sorted(glob.glob(os.path.join(JOBS, "*.json")))


# ---- submit -----------------------------------------------------------------

def submit(surahs, variant="prod", model=None, budget=TOKEN_BUDGET,
           waves=1, dry_run=False, retry_bad=True, fanout=3):
    var = config.variant(variant) if hasattr(config, "variant") else \
        next(v for v in config.VARIANTS if v["key"] == variant)
    model = model or config.PROD_TTS_MODEL
    secs = pending(surahs, var, model, retry_bad=retry_bad)
    if not secs:
        _say("  nothing pending -- every section already has audio")
        return []

    # A section that has already dropped text gets several seeds in the SAME
    # wave rather than one retry per wave. The model drops the same span every
    # time unless the seed changes (55:54-61 returned 80.7% on three separate
    # attempts, then 98.8% on one particular seed), so what is needed is
    # breadth of seeds, not patience. Each costs a few pennies and no quota,
    # while a serial retry costs a whole round of turnaround.
    lines = []
    for sec in secs:
        key = config.section_id(sec["surah"], sec["start"], sec["end"])
        done = _attempts_so_far(key, var)
        if done == 0:
            _, line, body, _ = section_request(sec, var, model, attempt=1)
            lines.append((key, line, _est_tokens(body)))
            continue
        for n in range(done + 1, min(done + 1 + fanout, MAX_ATTEMPTS + 1)):
            _, line, body, _ = section_request(sec, var, model, attempt=n)
            # The suffix keeps the attempts apart in one job; harvest strips it.
            lines.append(("%s~%d" % (key, n), dict(line, key="%s~%d" % (key, n)),
                          _est_tokens(body)))

    total = sum(t for _, _, t in lines)
    _say("  %d sections pending, ~%d input tokens, budget %d/wave"
         % (len(lines), total, budget))

    # Chunk into waves that each fit the enqueued-token budget.
    chunks, cur, cur_t = [], [], 0
    for item in lines:
        if cur and cur_t + item[2] > budget:
            chunks.append(cur); cur, cur_t = [], 0
        cur.append(item); cur_t += item[2]
    if cur:
        chunks.append(cur)
    _say("  -> %d wave(s)" % len(chunks))
    if dry_run:
        for i, c in enumerate(chunks):
            _say("     wave %d: %d sections, ~%d tokens"
                 % (i + 1, len(c), sum(x[2] for x in c)))
        return []

    jobs = []
    for i, c in enumerate(chunks[:waves]):
        tmp = os.path.join(config.OUT, "_batch_wave_%d.jsonl" % (i + 1))
        with open(tmp, "w", encoding="utf-8") as fh:
            for key, line, _ in c:
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        fname = upload_jsonl(tmp, "narration-wave-%d" % (i + 1))
        r = requests.post("%s/models/%s:batchGenerateContent" % (B, model),
                          headers=_h(),
                          json={"batch": {"display_name": "narration-wave-%d" % (i + 1),
                                          "input_config": {"file_name": fname}}},
                          timeout=300)
        if r.status_code != 200:
            _say("  wave %d REJECTED (HTTP %d): %s"
                 % (i + 1, r.status_code, r.text[:400]))
            break
        job = r.json()["name"]
        _record(job, [k for k, _, _ in c], variant, model)
        jobs.append(job)
        _say("  wave %d submitted: %d sections, ~%d tokens -> %s"
             % (i + 1, len(c), sum(x[2] for x in c), job))
    return jobs


# ---- harvest ----------------------------------------------------------------

def _state(job):
    j = requests.get("%s/%s" % (B, job), headers=_h(False), timeout=120).json()
    return j, ((j.get("metadata") or {}).get("state") or "")


def _result_lines(j, scratch):
    """Yield (key, response) whether results came back inline or as a file."""
    resp = j.get("response") or (j.get("metadata") or {}).get("output") or {}
    inline = (resp.get("inlinedResponses") or {}).get("inlinedResponses") or []
    if inline:
        for it in inline:
            yield ((it.get("metadata") or {}).get("key"), it)
        return
    fname = (resp.get("responsesFile") or resp.get("file_name")
             or resp.get("fileName") or (resp.get("dest") or {}).get("fileName"))
    if not fname:
        return
    path = os.path.join(scratch, "results.jsonl")
    download_file(fname, path)
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            row = json.loads(raw)
            yield (row.get("key"), row)


def _audio_of(row):
    r = row.get("response") or {}
    try:
        part = r["candidates"][0]["content"]["parts"][0]
    except (KeyError, IndexError, TypeError):
        return None, r
    blob = part.get("inlineData") or part.get("inline_data")
    if not blob or not blob.get("data"):
        return None, r
    return base64.b64decode(blob["data"]), r


def _finish(key, wav_bytes, var, model):
    """Write audio + sidecar for one section, identical to the interactive path."""
    surah, rng = key.split("_")
    start, end = (int(x) for x in rng.split("-"))
    sec = dict(surah=int(surah), start=start, end=end, why="thematic section")
    d = os.path.join(config.OUT, key)
    os.makedirs(d, exist_ok=True)
    dest = os.path.join(d, var["key"] + ".mp3")
    gemini.wav_to_mp3(wav_bytes, dest)
    shutil.copyfile(dest, os.path.join(d, var["key"] + ".raw.mp3"))

    ayat = textsrc.section_ayat(sec["surah"], start, end,
                               text=var.get("text", "haleem"))
    body, spans, _ = textsrc.build_script(ayat, direction=None)

    info = dict(model=model, voice=var["voice"], style=var.get("style"),
                sent_chars=len(body), provider="gemini-batch")
    if var.get("pitch_target"):
        tmp = dest + ".shift.mp3"
        _, got, tot = postfx.shift_to(dest, tmp, var["pitch_target"],
                                      var.get("pitch_method", "rubberband"))
        os.replace(tmp, dest)
        info.update(pitch_target=var["pitch_target"],
                    pitch_measured_hz=round(got, 1), pitch_shift=round(tot, 2),
                    pitch_method=var.get("pitch_method"))

    ayat_t, words, tinfo = timing.build(dest, body, spans,
                                        textsrc.word_spans(body))
    side = dict(surah=sec["surah"], start=start, end=end, body=body,
                spans=spans, variant=var["key"], label=var.get("label"))
    side.update(info); side.update(tinfo)
    dur = control.probe_duration(dest)
    side.update(ayat=ayat_t, words=words, unplaced_characters=0,
                char_count=len(body), duration=dur, style=var.get("style"))

    # Best-of-N. A retry can come back WORSE than the attempt it replaces, so
    # the previous render is restored unless this one matched better. Without
    # this, retrying a flagged section can quietly make it worse.
    jpath = os.path.join(d, var["key"] + ".json")
    prev = None
    if os.path.exists(jpath):
        try:
            with open(jpath, encoding="utf-8") as fh:
                prev = json.load(fh)
        except (OSError, ValueError):
            prev = None
    tries = int((prev or {}).get("attempts") or 0) + 1
    side["attempts"] = tries
    keep_prev = (prev is not None
                 and (prev.get("timing_match_pct") or 0)
                 > (side.get("timing_match_pct") or 0))
    stash = os.path.join(d, var["key"] + ".best.mp3")
    if keep_prev and os.path.exists(stash):
        shutil.copyfile(stash, dest)
        side = dict(prev, attempts=tries)
    else:
        shutil.copyfile(dest, stash)
    if (side.get("timing_match_pct") or 100) < config.MIN_MATCH:
        side["content_warning"] = (
            "whisper matched only %.1f%% of the script; the render is missing "
            "text" % (side.get("timing_match_pct") or 0))
    else:
        side.pop("content_warning", None)
    with open(jpath, "w", encoding="utf-8") as fh:
        json.dump(side, fh, ensure_ascii=False, indent=1)
    dur = side.get("duration") or dur
    return side, (len(body.split()) / (dur / 60.0) if dur else 0.0)


def harvest(wait=False, every=120, scratch=None):
    scratch = scratch or os.path.join(config.OUT, "_batch_tmp")
    os.makedirs(scratch, exist_ok=True)
    done_any = False
    for rec_path in job_records():
        with open(rec_path, encoding="utf-8") as fh:
            rec = json.load(fh)
        var = next(v for v in config.VARIANTS if v["key"] == rec["variant"])
        while True:
            j, st = _state(rec["job"])
            if j.get("done") or st.endswith(("SUCCEEDED", "FAILED",
                                             "CANCELLED", "EXPIRED")):
                break
            if not wait:
                _say("  %s  %s -- not finished" % (rec["job"].split("/")[-1], st))
                break
            _say("  %s  %s -- waiting" % (rec["job"].split("/")[-1], st))
            time.sleep(every)
        if not (j.get("done") or st.endswith(("SUCCEEDED", "FAILED",
                                              "CANCELLED", "EXPIRED"))):
            continue
        stats = (j.get("metadata") or {}).get("batchStats", {})
        _say("  %s  %s  %s" % (rec["job"].split("/")[-1], st, json.dumps(stats)))
        ok = bad = skipped = 0
        for key, row in _result_lines(j, scratch):
            if not key:
                continue
            fan = "~" in key
            key = key.split("~")[0]
            # Alignment is the slow half of a wave -- 465 sections take hours.
            # If the machine sleeps or the driver dies partway, a restart would
            # otherwise re-align everything it had already finished, so a
            # section that is already on disk and already passes the content
            # gate is left alone. Fan-out retries are exempt: their whole
            # purpose is to beat a render that is on disk and failing.
            if not fan:
                have = os.path.join(config.OUT, key, var["key"] + ".json")
                if os.path.exists(have):
                    try:
                        with open(have, encoding="utf-8") as fh:
                            old_side = json.load(fh)
                        if (old_side.get("timing_match_pct") or 0) >= config.MIN_MATCH:
                            skipped += 1
                            continue
                    except (OSError, ValueError):
                        pass
            if "error" in row and "response" not in row:
                _say("    %-12s ERROR %s" % (key, json.dumps(row["error"])[:200]))
                bad += 1
                continue
            wav, raw_resp = _audio_of(row)
            if not wav:
                _say("    %-12s NO AUDIO %s" % (key, json.dumps(raw_resp)[:200]))
                bad += 1
                continue
            side, wpm = _finish(key, wav, var, rec["model"])
            pct = side.get("timing_match_pct")
            # 179 wpm is what a dropped direction sounds like; the approved
            # reference is ~127. Flag anything that drifts far from it.
            flag = "  <-- PACE OUTLIER" if wpm and not (105 <= wpm <= 150) else ""
            _say("    %-12s %5.1fs  %5.1f wpm  match %s%%%s"
                 % (key, side.get("duration") or 0, wpm,
                    ("%.1f" % pct) if pct is not None else "?", flag))
            ok += 1
            done_any = True
        _say("    wrote %d, failed %d%s"
             % (ok, bad, ", already done %d" % skipped if skipped else ""))
        if (ok or skipped) and not bad:
            os.rename(rec_path, rec_path + ".done")
    if not done_any:
        _say("  nothing harvested")
    return done_any


# ---- cli --------------------------------------------------------------------

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="narration_sample.batch")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("submit", help="upload and enqueue pending sections")
    s.add_argument("--surah", type=int, nargs="*", help="default: all 114")
    s.add_argument("--variant", default="prod")
    s.add_argument("--budget", type=int, default=TOKEN_BUDGET)
    s.add_argument("--waves", type=int, default=1,
                   help="how many waves to enqueue now (cap is per active job)")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--fanout", type=int, default=3,
                   help="seeds to try at once for a section that dropped text")
    s.add_argument("--no-retry", action="store_true",
                   help="skip sections already rendered even if flagged")

    h = sub.add_parser("harvest", help="poll, download, align, write sidecars")
    h.add_argument("--wait", action="store_true")
    h.add_argument("--every", type=int, default=120)

    d = sub.add_parser("drive", help="harvest + enqueue waves until done")
    d.add_argument("--surah", type=int, nargs="*")
    d.add_argument("--variant", default="prod")
    d.add_argument("--budget", type=int, default=TOKEN_BUDGET)
    d.add_argument("--every", type=int, default=300)
    d.add_argument("--max-hours", type=int, default=72)

    sub.add_parser("jobs", help="list recorded jobs")

    a = ap.parse_args(argv)
    if a.cmd == "submit":
        surahs = a.surah or list(range(1, 115))
        submit(surahs, a.variant, budget=a.budget, waves=a.waves,
               dry_run=a.dry_run, retry_bad=not a.no_retry,
               fanout=a.fanout)
    elif a.cmd == "harvest":
        harvest(wait=a.wait, every=a.every)
    elif a.cmd == "drive":
        drive(a.surah, a.variant, budget=a.budget, every=a.every,
              max_hours=a.max_hours)
    else:
        for p in job_records():
            with open(p, encoding="utf-8") as fh:
                r = json.load(fh)
            j, st = _state(r["job"])
            _say("  %-44s %-24s %d sections"
                 % (r["job"].split("/")[-1], st, len(r["keys"])))
    return 0



# ---- drive ------------------------------------------------------------------

def active_jobs():
    out = []
    for p in job_records():
        with open(p, encoding="utf-8") as fh:
            rec = json.load(fh)
        _, st = _state(rec["job"])
        # SUCCEEDED-but-unharvested still counts: its audio is not on disk, so
        # releasing capacity here is what would let the next pass re-enqueue it.
        if not st.endswith(("FAILED", "CANCELLED", "EXPIRED")):
            out.append((rec["job"], st))
    return out


def drive(surahs=None, variant="prod", budget=TOKEN_BUDGET, every=300,
          max_hours=72):
    """
    Run the whole thing unattended: harvest what has finished, enqueue the next
    wave as soon as the token cap frees, repeat until nothing is pending.

    Two hard constraints shape this loop:

      * The cap is on tokens enqueued across ACTIVE jobs, so waves cannot
        overlap -- a second 90k wave is refused with
        `generate_content_batch_active_concurrent_tokens_paid` while the first
        is running. Something therefore has to submit wave N+1 when wave N
        lands, which is the whole reason this loop exists.
      * Batch results are delivered through the Files API, and uploaded files
        expire. Audio that is never harvested is audio that has to be paid for
        twice, so harvesting runs on every pass rather than at the end.

    Alignment is local, so a harvest costs nothing and is safe to repeat.
    """
    surahs = surahs or list(range(1, 115))
    var = next(v for v in config.VARIANTS if v["key"] == variant)
    deadline = time.time() + max_hours * 3600
    while time.time() < deadline:
        harvest(wait=False)
        left = pending(surahs, var, config.PROD_TTS_MODEL)
        act = active_jobs()
        if not left and not act:
            _say("  ALL DONE -- nothing pending, no active jobs")
            return True
        _say("  %d sections pending, %d job(s) active" % (len(left), len(act)))
        if left and not act:
            try:
                submit(surahs, variant, budget=budget, waves=1)
            except Exception as exc:                      # keep the loop alive
                _say("  submit failed (%s) -- retrying next pass" % str(exc)[:160])
        time.sleep(every)
    _say("  stopped: hit the %d-hour limit" % max_hours)
    return False


if __name__ == "__main__":
    raise SystemExit(main())
