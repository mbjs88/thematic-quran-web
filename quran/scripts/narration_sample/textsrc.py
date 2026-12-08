"""
Text sources for the sampling harness.

Two jobs:
  1. Fetch the Abdel Haleem translation (QF id 85) and cache it locally.
  2. Turn a section's ayat into a single TTS script while recording, for every
     ayah, the exact character span it occupies in that script.

That span map is what makes the timing sidecar possible: ElevenLabs returns
timings per character of the text we sent, so to know when ayah 47 is being
spoken we need to know which characters belong to ayah 47.
"""

import json
import os
import re
import time

import requests

from . import config

_HTML_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")

_token_cache = {"value": None, "exp": 0.0}


def _strip(s):
    """Remove the <sup foot_note=...>N</sup> markers (2 verses) and tidy space."""
    return _WS.sub(" ", _HTML_TAG.sub("", s or "")).strip()


def _qf_token():
    now = time.time()
    if _token_cache["value"] and now < _token_cache["exp"] - 30:
        return _token_cache["value"]
    if not config.QF_CLIENT_ID or not config.QF_CLIENT_SECRET:
        raise RuntimeError("QF_CLIENT_ID / QF_CLIENT_SECRET missing (expected in .dev.vars)")
    r = requests.post(
        config.QF_AUTH_URL,
        data={"grant_type": "client_credentials", "scope": "content"},
        auth=(config.QF_CLIENT_ID, config.QF_CLIENT_SECRET),
        timeout=30,
    )
    r.raise_for_status()
    j = r.json()
    _token_cache["value"] = j["access_token"]
    _token_cache["exp"] = now + int(j.get("expires_in", 3600))
    return _token_cache["value"]


def _qf_headers():
    # RAW token, no "Bearer " prefix -- see config.py note.
    return {
        "x-auth-token": _qf_token(),
        "x-client-id": config.QF_CLIENT_ID,
        "Accept": "application/json",
    }


def haleem_all(force=False):
    """All 6236 Haleem verses in canonical order, cached on disk."""
    cache = os.path.join(config.OUT, "haleem.json")
    if os.path.exists(cache) and not force:
        with open(cache, "r", encoding="utf-8") as fh:
            return json.load(fh)
    url = "%s/quran/translations/%d" % (config.QF_API_BASE, config.HALEEM_TRANSLATION_ID)
    r = requests.get(url, headers=_qf_headers(), timeout=120)
    r.raise_for_status()
    rows = r.json().get("translations") or []
    if len(rows) != 6236:
        raise RuntimeError("expected 6236 verses from QF, got %d" % len(rows))
    texts = [_strip(x.get("text", "")) for x in rows]
    os.makedirs(config.OUT, exist_ok=True)
    with open(cache, "w", encoding="utf-8") as fh:
        json.dump(texts, fh, ensure_ascii=False)
    return texts


_quran_cache = {"rows": None}


def _quran_rows():
    if _quran_cache["rows"] is None:
        with open(os.path.join(config.ROOT, "data", "quran_data.json"), "r", encoding="utf-8") as fh:
            _quran_cache["rows"] = json.load(fh)
    return _quran_cache["rows"]


def _canonical_index():
    """(surah, ayah) -> 0-based canonical position, for indexing the Haleem list."""
    idx = {}
    for i, r in enumerate(_quran_rows()):
        idx[(r["surah_no"], r["ayah_no_surah"])] = i
    return idx


def section_ayat(surah, start, end, text="haleem"):
    """[(ayah_no, text)] for a section, from the requested translation."""
    rows = _quran_rows()
    idx = _canonical_index()
    out = []
    if text == "haleem":
        hal = haleem_all()
        for a in range(start, end + 1):
            pos = idx.get((surah, a))
            if pos is None:
                raise KeyError("no such ayah %d:%d" % (surah, a))
            out.append((a, hal[pos]))
    elif text == "itani":
        for a in range(start, end + 1):
            pos = idx.get((surah, a))
            out.append((a, _strip(rows[pos]["ayah_en"])))
    else:
        raise ValueError("unknown text source %r" % text)
    return out


def surah_name(surah):
    for r in _quran_rows():
        if r["surah_no"] == surah:
            return r["surah_name_roman"]
    return "Surah %d" % surah


def build_script(ayat, direction=None):
    """
    Join a section's ayat into one TTS script.

    Returns (script, spans, body_offset) where:
      script      -- the exact string to send to the TTS API
      spans       -- [{"ayah": n, "start": i, "end": j}] char offsets into the
                     BODY (i.e. excluding any leading direction tag), end-exclusive
      body_offset -- how many characters of `script` precede the body

    Ayat are joined with a single space and nothing else. No artificial pauses:
    letting the model see the whole passage, with its own punctuation, is the
    entire point of section-atomic rendering. Each ayah already ends in
    terminal punctuation, so the model places its own breaths.
    """
    prefix = ""
    if direction:
        prefix = direction.rstrip() + " "
    body_parts = []
    spans = []
    pos = 0
    for i, (num, txt) in enumerate(ayat):
        if i:
            body_parts.append(" ")
            pos += 1
        spans.append({"ayah": num, "start": pos, "end": pos + len(txt)})
        body_parts.append(txt)
        pos += len(txt)
    body = "".join(body_parts)
    return prefix + body, spans, len(prefix)


def word_spans(body):
    """[(start, end)] char spans of every whitespace-delimited token in body."""
    return [(m.start(), m.end()) for m in re.finditer(r"\S+", body)]
