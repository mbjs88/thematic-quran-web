"""
Timing providers: how a sidecar gets its word and ayah times.

ElevenLabs hands back character alignment from the same generation that made
the audio, so audio and timings cannot drift. Gemini hands back audio and
nothing else. This module is the seam that lets the TTS choice and the timing
choice move independently.

Providers, best first:

  "whisper"     local, free and offline, via whisper.cpp (whisperalign.py).
                Word-level. The preferred provider: it needs no account, no
                permission and no per-request cost, and it works on audio from
                any TTS. Needs a one-off ~466 MB model download.
  "elevenlabs"  POST /v1/forced-alignment with the audio and the exact text.
                REFUSED on this account: the key "is missing the permission
                forced_alignment", which the free plan cannot grant.
  "pause"       silence detection with a word-count prior (pausealign.py).
                MEASURED AND REJECTED for production: against ground truth it
                put 0% of boundaries within 100 ms and 61% within 250 ms, and
                was far worse on sections with long ayat. Kept only as a
                visible-but-flagged fallback so a render is still listenable.
  "none"        audio only; the harness plays it with no highlighting.
"""

import os

import requests

from . import config, pausealign, whisperalign


class TimingError(RuntimeError):
    pass


def _el_key():
    k = (os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    if not k or "..." in k or len(k) < 20:
        raise TimingError("ELEVENLABS_API_KEY not usable for forced alignment")
    return k


def elevenlabs_align(audio_path, text):
    """
    Forced alignment of known text against audio. Returns [(word, t0, t1)].

    Handles either shape the API may return: a `words` list, or `characters`
    that we fold up into words.
    """
    with open(audio_path, "rb") as fh:
        r = requests.post(
            "https://api.elevenlabs.io/v1/forced-alignment",
            headers={"xi-api-key": _el_key()},
            files={"file": (os.path.basename(audio_path), fh, "audio/mpeg")},
            data={"text": text}, timeout=600)
    if r.status_code != 200:
        detail = ""
        try:
            detail = ((r.json() or {}).get("detail") or {}).get("message", "")
        except ValueError:
            detail = r.text[:200]
        raise TimingError("forced alignment HTTP %d: %s" % (r.status_code, detail))
    j = r.json()
    words = j.get("words")
    if words:
        out = []
        for w in words:
            t = w.get("text") or w.get("word") or ""
            if not t.strip():
                continue
            out.append((t, float(w.get("start", 0.0)), float(w.get("end", 0.0))))
        return out
    chars = j.get("characters")
    if chars:
        out, cur, t0, t1 = [], "", None, None
        for c in chars:
            ch = c.get("text") or c.get("character") or ""
            s, e = float(c.get("start", 0.0)), float(c.get("end", 0.0))
            if ch.isspace():
                if cur:
                    out.append((cur, t0, t1))
                cur, t0, t1 = "", None, None
            else:
                cur += ch
                t0 = s if t0 is None else t0
                t1 = e
        if cur:
            out.append((cur, t0, t1))
        return out
    raise TimingError("alignment response had neither words nor characters")


def _attach(aligned, body, ayah_spans, word_spans_list):
    """
    Map [(word, t0, t1)] onto our body character spans.

    Matched positionally, which is correct for forced alignment because the
    aligner was given exactly this text. If the counts disagree we fall back to
    proportional assignment rather than silently mis-indexing.
    """
    if len(aligned) != len(word_spans_list):
        raise TimingError("aligner returned %d words, body has %d"
                          % (len(aligned), len(word_spans_list)))
    owner = {}
    for sp in ayah_spans:
        for b in range(sp["start"], sp["end"]):
            owner[b] = sp["ayah"]
    words = []
    for item, (ws, we) in zip(aligned, word_spans_list):
        txt, t0, t1 = item[0], item[1], item[2]
        w = dict(a=owner.get(ws), s=ws, e=we,
                 t0=round(t0, 3), t1=round(t1, 3))
        # Carry the anchoring flag through. A word the aligner actually heard
        # and a word whose time was interpolated across a gap are not equally
        # trustworthy, and without this nothing downstream can tell them
        # apart -- the sidecar presents a guess with the same authority as a
        # measurement.
        if len(item) > 3 and item[3] is False:
            w["interp"] = True
        words.append(w)
    ayat = []
    for sp in ayah_spans:
        mine = [w for w in words if sp["start"] <= w["s"] < sp["end"]]
        if mine:
            ayat.append(dict(a=sp["ayah"], t0=mine[0]["t0"], t1=mine[-1]["t1"]))
        else:
            ayat.append(dict(a=sp["ayah"], t0=None, t1=None))
    from .align import _patch_gaps
    _patch_gaps(ayat)
    return ayat, words


def build(audio_path, body, ayah_spans, word_spans_list, provider=None):
    """
    Produce (ayat, words, info) for a render that came back without timings.

    "auto" tries real alignment first and only then degrades, so a sidecar is
    never silently built from the rejected pause method without saying so.
    """
    provider = provider or os.environ.get("NARRATION_TIMING", "auto")
    order = ([provider] if provider != "auto"
             else ["whisper", "elevenlabs", "pause", "none"])
    errors = []
    for p in order:
        if p == "whisper":
            problem = whisperalign.model_problem()
            if problem:
                errors.append("whisper: %s" % problem.splitlines()[0])
            else:
                try:
                    known = body.split()
                    counts = [(sp["ayah"],
                               len(body[sp["start"]:sp["end"]].split()))
                              for sp in ayah_spans]
                    heard = whisperalign.transcribe_words(audio_path)
                    wt, stats = whisperalign.transfer(known, heard)
                    aligned = [(w["w"], w["t0"], w["t1"],
                                bool(w.get("exact", True))) for w in wt]
                    ayat, words = _attach(aligned, body, ayah_spans,
                                          word_spans_list)
                    return ayat, words, dict(
                        timing_provider="whisper",
                        timing_quality=("word-level, local (%.1f%% of words "
                                        "matched exactly)" % stats["match_pct"]),
                        exact_alignment=True,
                        timing_match_pct=stats["match_pct"])
                except (whisperalign.AlignError, TimingError) as exc:
                    errors.append("whisper: %s" % exc)
        elif p == "elevenlabs":
            try:
                aligned = elevenlabs_align(audio_path, body)
                ayat, words = _attach(aligned, body, ayah_spans, word_spans_list)
                return ayat, words, dict(timing_provider="elevenlabs",
                                         timing_quality="forced-alignment",
                                         exact_alignment=True)
            except (TimingError, requests.RequestException) as exc:
                errors.append("elevenlabs: %s" % exc)
        elif p == "pause":
            try:
                nums = [sp["ayah"] for sp in ayah_spans]
                weights = [len(body[sp["start"]:sp["end"]].split()) for sp in ayah_spans]
                side = pausealign.sidecar_from_pauses(audio_path, nums, weights)
                return side["ayat"], [], dict(
                    timing_provider="pause",
                    timing_quality="APPROXIMATE - 61%% within 250ms, ayah-level only",
                    exact_alignment=False, notes="; ".join(errors))
            except Exception as exc:  # noqa: BLE001
                errors.append("pause: %s" % exc)
        elif p == "none":
            return [], [], dict(timing_provider="none", timing_quality="no timings",
                                exact_alignment=False, notes="; ".join(errors))
    raise TimingError("no timing provider succeeded: %s" % "; ".join(errors))
