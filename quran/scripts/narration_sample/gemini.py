"""
Gemini 3.8 Flash TTS backend.

Why this exists: ElevenLabs gates the sample behind a $22 plan and the full run
behind $299/mo Scale. Gemini renders the whole Qur'an for roughly $7 on the
batch tier, and its free tier covers the sample outright.

Two things about it suit scripture better than ElevenLabs:

  * Delivery direction is OUT OF BAND. `speech_metadata.style` is an annotation
    beside the text, and the docs state the text field is treated as a strictly
    verbatim transcript. A direction can therefore never be spoken aloud --
    the failure mode ElevenLabs warns about (a bracketed tag rendered as a
    literal sound effect) is removed structurally rather than by prompting.
  * Headroom. 16,384 output tokens is ~10.9 min of audio at 25 tokens/sec,
    against a longest section of 3.3 min.

The cost: it returns audio bytes and NOTHING else. No timestamps, no alignment,
no timepoints. Timings must come from a separate forced-alignment pass -- see
timing.py.
"""

import base64
import json
import os
import re
import subprocess
import tempfile
import time

import requests

from . import config

API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
DEFAULT_MODEL = "gemini-3.8-flash-tts"


class GeminiError(RuntimeError):
    pass


def _key():
    k = (os.environ.get("GEMINI_API_KEY")
         or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not k or "..." in k or len(k) < 20:
        raise GeminiError(
            "GEMINI_API_KEY is not set (or is a placeholder).\n"
            "Create a free key at https://aistudio.google.com/apikey and add it to\n"
            "  %s\nas:  GEMINI_API_KEY=<your key>" % os.path.join(config.ROOT, ".env")
        )
    return k


def _find_audio(obj):
    """
    Walk the response for the first audio block.

    The docs give the paths (`steps[]` with type model_output, then `content[]`
    with type audio, base64 in `.data`) but show no raw JSON example, so the
    wrapper keys are undocumented. Walking is more durable than indexing.
    """
    if isinstance(obj, dict):
        if obj.get("type") == "audio" and isinstance(obj.get("data"), str):
            return obj["data"]
        for v in obj.values():
            got = _find_audio(v)
            if got:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _find_audio(v)
            if got:
                return got
    return None


class QuotaError(GeminiError):
    """A cap that waiting out the retry loop cannot clear (per-day quota)."""


_DAILY_RE = re.compile(r"per day|requests per day|PerDay", re.I)
_RETRY_RE = re.compile(r"retry in ([0-9hms ]+)", re.I)


def _err_message(resp):
    try:
        return ((resp.json() or {}).get("error") or {}).get("message") or resp.text[:300]
    except ValueError:
        return resp.text[:300]


def _is_daily_cap(resp):
    return bool(_DAILY_RE.search(_err_message(resp) or ""))


def _quota_message(resp):
    msg = _err_message(resp)
    m = _RETRY_RE.search(msg or "")
    when = (" Resets in %s." % m.group(1).strip()) if m else ""
    return ("Gemini daily quota reached: %s%s\n"
            "The limit and tier above are the API's own. TTS caps are far "
            "lower than text: 10 a day on the free tier, 100 on Tier 1. "
            "Raise it at https://ai.dev/rate-limit." % (msg, when))


def speak(text, voice, style=None, model=None, sample_rate=24000, retries=3):
    """
    One render. Returns (wav_bytes, info).

    `style` is the sustained delivery direction and is sent as an annotation,
    never inside `text`.
    """
    model = model or os.environ.get("GEMINI_TTS_MODEL") or DEFAULT_MODEL
    item = {"type": "text", "text": text}
    if style:
        item["annotations"] = [{"type": "speech_metadata", "style": style}]
    body = {
        "model": model,
        "input": [{"type": "user_input", "content": [item]}],
        "response_format": {"type": "audio", "mime_type": "audio/wav",
                            "sample_rate": sample_rate},
        "generation_config": {"speech_config": [{"voice": voice}]},
    }
    headers = {"x-goog-api-key": _key(), "Content-Type": "application/json"}

    last = None
    for attempt in range(retries):
        try:
            r = requests.post(API_URL, headers=headers, json=body, timeout=600)
        except requests.RequestException as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 429:
            # A per-day cap will not clear by waiting a few seconds; retrying
            # only burns the clock and hides the reset time from the caller.
            if _is_daily_cap(r):
                raise QuotaError(_quota_message(r))
            last = GeminiError("HTTP %d: %s" % (r.status_code, r.text[:300]))
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code >= 500:
            last = GeminiError("HTTP %d: %s" % (r.status_code, r.text[:300]))
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code != 200:
            raise GeminiError("HTTP %d from Gemini: %s" % (r.status_code, r.text[:600]))
        try:
            j = r.json()
        except ValueError:
            raise GeminiError("non-JSON response: %s" % r.text[:300])
        b64 = _find_audio(j)
        if not b64:
            raise GeminiError("no audio block in response; top-level keys: %s"
                              % list(j.keys())[:10])
        return base64.b64decode(b64), dict(model=model, voice=voice, style=style,
                                           sent_chars=len(text),
                                           provider="gemini")
    raise GeminiError("gave up after %d attempts: %s" % (retries, last))


def wav_to_mp3(wav_bytes, dest, bitrate="128k"):
    """Normalise to the 128 kbps mp3 the site already serves."""
    fd, tmp = tempfile.mkstemp(suffix=".wav")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(wav_bytes)
        subprocess.check_call(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", tmp,
             "-codec:a", "libmp3lame", "-b:a", bitrate, dest])
    finally:
        os.unlink(tmp)
    return dest


def list_voices():
    """The Extended Voice Library. Needs only the API key."""
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/voices",
                     headers={"x-goog-api-key": _key()}, timeout=60)
    if r.status_code != 200:
        raise GeminiError("HTTP %d: %s" % (r.status_code, r.text[:300]))
    return r.json()


# The 30 prebuilt studio voices, with the descriptor the docs give each one.
# Narration candidates for this project are the measured, informative ones.
STUDIO_VOICES = {
    "Zephyr": "Bright", "Puck": "Upbeat", "Charon": "Informative", "Kore": "Firm",
    "Fenrir": "Excitable", "Leda": "Youthful", "Orus": "Firm", "Aoede": "Breezy",
    "Callirrhoe": "Easy-going", "Autonoe": "Bright", "Enceladus": "Breathy",
    "Iapetus": "Clear", "Umbriel": "Easy-going", "Algieba": "Smooth",
    "Despina": "Smooth", "Erinome": "Clear", "Algenib": "Gravelly",
    "Rasalgethi": "Informative", "Laomedeia": "Upbeat", "Achernar": "Soft",
    "Alnilam": "Firm", "Schedar": "Even", "Gacrux": "Mature",
    "Pulcherrima": "Forward", "Achird": "Friendly", "Zubenelgenubi": "Casual",
    "Vindemiatrix": "Gentle", "Sadachbia": "Lively", "Sadaltager": "Knowledgeable",
    "Sulafat": "Warm",
}

# Shortlist for Qur'an translation narration: measured, clear, unhurried.
NARRATION_SHORTLIST = ["Charon", "Rasalgethi", "Sadaltager", "Schedar",
                       "Iapetus", "Gacrux", "Erinome"]
