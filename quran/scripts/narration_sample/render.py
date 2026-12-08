"""
ElevenLabs client for the sampling harness.

Uses /text-to-speech/{voice_id}/with-timestamps, which returns the audio plus
character-level alignment in one call -- the audio and its timings can never
drift out of step because they come from the same generation.

Voice ids are never hardcoded: voices are resolved by name against the
account's own list, so this works whatever the workspace contains.
"""

import base64
import json
import os
import re
import time

import requests

from . import config


class RenderError(RuntimeError):
    pass


ENV_PATH = os.path.join(config.ROOT, ".env")


def _key_problem(key):
    """Describe why a key is obviously unusable, or None if it looks real."""
    if not key:
        return "ELEVENLABS_API_KEY is not set."
    if "..." in key or key.strip() in ("sk_", "sk_..."):
        return ("ELEVENLABS_API_KEY is still the placeholder (%r) - the example "
                "line was pasted literally." % key)
    if len(key) < 20:
        return "ELEVENLABS_API_KEY looks too short to be a real key (%d chars)." % len(key)
    return None


def _headers():
    problem = _key_problem(config.ELEVEN_API_KEY)
    if problem:
        raise RenderError(
            "%s\n"
            "Edit %s and set the real key from "
            "https://elevenlabs.io/app/settings/api-keys\n"
            "(.env is gitignored.)" % (problem, ENV_PATH)
        )
    return {"xi-api-key": config.ELEVEN_API_KEY, "Accept": "application/json"}


_voice_cache = {"map": None}


VOICE_ID_RE = re.compile(r"^[A-Za-z0-9]{20}$")


def _permission_error(resp):
    """Turn an ElevenLabs auth/plan refusal into something actionable."""
    try:
        d = (resp.json() or {}).get("detail") or {}
    except ValueError:
        return None
    status = d.get("status")
    msg = d.get("message") or ""
    if status == "missing_permissions":
        return ("The API key is valid but scoped too narrowly: %s\n"
                "Either widen the key at https://elevenlabs.io/app/settings/api-keys, "
                "or set NARRATION_VOICE in %s to a voice ID instead of a name "
                "(an ID needs no voices_read)." % (msg, ENV_PATH))
    if status == "payment_required" or resp.status_code == 402:
        return ("ElevenLabs refused on plan grounds: %s\n"
                "The sample needs ~33,900 credits; Free gives 10,000 and cannot use "
                "library voices via the API. Creator (121,000 credits) covers it." % msg)
    return None


def voices():
    """{lowercased name: voice_id} for every voice the account can use."""
    if _voice_cache["map"] is None:
        r = requests.get(config.ELEVEN_BASE + "/voices", headers=_headers(), timeout=60)
        if r.status_code in (401, 402, 403):
            raise RenderError(_permission_error(r)
                              or "ElevenLabs rejected the key (HTTP %d): %s"
                              % (r.status_code, r.text[:300]))
        r.raise_for_status()
        out = {}
        for v in r.json().get("voices", []):
            name = (v.get("name") or "").strip()
            if name:
                out[name.lower()] = v.get("voice_id")
        _voice_cache["map"] = out
    return _voice_cache["map"]


def resolve_voice(name):
    # A voice ID can be used directly, which avoids needing voices_read at all.
    if VOICE_ID_RE.match((name or "").strip()):
        return name.strip()
    vs = voices()
    vid = vs.get((name or "").strip().lower())
    if not vid:
        raise RenderError(
            "voice %r not found in this workspace.\nAvailable: %s\n"
            "Set NARRATION_VOICE / NARRATION_VOICE_2 in .env to pick others."
            % (name, ", ".join(sorted(vs.keys())) or "(none)")
        )
    return vid


def models():
    r = requests.get(config.ELEVEN_BASE + "/models", headers=_headers(), timeout=60)
    r.raise_for_status()
    return r.json()


def speak(text, voice, model=None, settings=None, seed=None,
          previous_text=None, next_text=None, retries=3):
    """
    One render. Returns (mp3_bytes, alignment_dict, info).

    apply_text_normalization is forced off so the returned character list stays
    in step with the exact string we sent -- the sidecar depends on that.
    """
    model = model or config.DEFAULT_MODEL
    voice_id = resolve_voice(voice)
    url = "%s/text-to-speech/%s/with-timestamps" % (config.ELEVEN_BASE, voice_id)

    body = {
        "text": text,
        "model_id": model,
        "apply_text_normalization": "off",
    }
    if settings:
        body["voice_settings"] = dict(settings)
    if seed is not None:
        body["seed"] = int(seed)
    # Prosodic continuity when a long passage has to be split across requests.
    if previous_text:
        body["previous_text"] = previous_text
    if next_text:
        body["next_text"] = next_text

    params = {"output_format": config.OUTPUT_FORMAT}

    last = None
    for attempt in range(retries):
        try:
            r = requests.post(url, headers=_headers(), params=params, json=body, timeout=300)
        except requests.RequestException as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 429 or r.status_code >= 500:
            last = RenderError("HTTP %d: %s" % (r.status_code, r.text[:300]))
            time.sleep(3 * (attempt + 1))
            continue
        if r.status_code != 200:
            raise RenderError(_permission_error(r)
                              or "HTTP %d from ElevenLabs: %s" % (r.status_code, r.text[:600]))
        j = r.json()
        audio_b64 = j.get("audio_base64")
        if not audio_b64:
            raise RenderError("response had no audio_base64: %s" % json.dumps(j)[:300])
        alignment = j.get("alignment") or {}
        info = dict(
            model=model,
            voice=voice,
            voice_id=voice_id,
            has_alignment=bool(alignment.get("characters")),
            normalized_available=bool((j.get("normalized_alignment") or {}).get("characters")),
            sent_chars=len(text),
        )
        return base64.b64decode(audio_b64), alignment, info
    raise RenderError("gave up after %d attempts: %s" % (retries, last))


def probe(models_to_try=None, voice=None):
    """
    Cheap empirical check of which models actually return alignment.

    The ElevenLabs docs do not state which models support /with-timestamps, so
    rather than guess, spend ~40 characters finding out.
    """
    voice = voice or config.PRIMARY_VOICE
    models_to_try = models_to_try or [
        config.DEFAULT_MODEL, "eleven_v4", "eleven_v3",
        "eleven_multilingual_v2", "eleven_flash_v2_5",
    ]
    seen = []
    results = []
    for m in models_to_try:
        if m in seen:
            continue
        seen.append(m)
        try:
            audio, alignment, info = speak(
                "In the name of God, the Lord of Mercy.", voice, model=m, retries=1
            )
            results.append(dict(
                model=m, ok=True, alignment=info["has_alignment"],
                chars=len(alignment.get("characters") or []),
                audio_bytes=len(audio),
            ))
        except Exception as exc:  # noqa: BLE001 - report, don't crash the probe
            results.append(dict(model=m, ok=False, error=str(exc)[:200]))
    return results
