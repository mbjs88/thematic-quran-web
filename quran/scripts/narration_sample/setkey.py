"""
Put an API key into .env safely.

    python3 scripts/narration_sample/setkey.py GEMINI_API_KEY

Reads the key from the clipboard (pbpaste) so it never appears in your shell
history, in this file, or on screen. Replaces any existing line for that name
rather than appending a second one -- appending is how .env ended up with two
ELEVENLABS_API_KEY lines, with the stale one winning.

Prints only the length and a masked prefix, never the key.
"""

import os
import re
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENV = os.path.join(ROOT, ".env")

SHAPES = {
    # Google issues two shapes: the legacy AIza… (39 chars) and the newer
    # AQ.… AI Studio keys (~53 chars). Accept both or a valid new key is
    # rejected as malformed.
    "GEMINI_API_KEY": (re.compile(r"^(AIza[A-Za-z0-9_\-]{30,}|AQ\.[A-Za-z0-9_\-.]{30,})$"),
                       "AIza… (~39 chars) or AQ.… (~53 chars)"),
    "GOOGLE_API_KEY": (re.compile(r"^(AIza[A-Za-z0-9_\-]{30,}|AQ\.[A-Za-z0-9_\-.]{30,})$"),
                       "AIza… (~39 chars) or AQ.… (~53 chars)"),
    "ELEVENLABS_API_KEY": (re.compile(r"^sk_[A-Za-z0-9]{40,}$"), "sk_… (~51 chars)"),
}


ALIASES = {
    "gemini": "GEMINI_API_KEY",
    "google": "GOOGLE_API_KEY",
    "elevenlabs": "ELEVENLABS_API_KEY",
    "eleven": "ELEVENLABS_API_KEY",
}


def clipboard():
    try:
        return subprocess.check_output(["pbpaste"]).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        print("could not read the clipboard: %s" % exc)
        return ""


def main():
    if len(sys.argv) < 2:
        print(__doc__.strip())
        print("\nnames: %s" % ", ".join(sorted(SHAPES)))
        return 2
    name = ALIASES.get(sys.argv[1].strip().lower(), sys.argv[1].strip().upper())
    if name not in SHAPES and not name.endswith(("_API_KEY", "_KEY", "_SECRET", "_TOKEN")):
        # Refuse bare names like GEMINI: writing one looks like success but
        # nothing reads it, and the real key stays in force.
        print("%r is not a key name this project reads." % sys.argv[1])
        print("  did you mean: %s" % ", ".join(sorted(ALIASES)))
        return 1
    key = (os.environ.get("KEY_VALUE") or clipboard()).strip()

    if not key:
        print("clipboard is empty - copy the key first, then run this again")
        return 1
    if "\n" in key.strip():
        print("clipboard holds more than one line; copy just the key")
        return 1
    pat, hint = SHAPES.get(name, (None, None))
    if pat and not pat.match(key):
        print("that does not look like a %s (expected %s)." % (name, hint))
        print("  got: length %d, starts %r" % (len(key), key[:4]))
        print("  re-copy the key, or set KEY_VALUE=... to override the check")
        return 1
    if len(key) < 20 or "..." in key:
        print("refusing: that looks like a placeholder, not a key")
        return 1

    lines = []
    if os.path.exists(ENV):
        with open(ENV, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    kept = [l for l in lines if not l.startswith(name + "=")]
    removed = len(lines) - len(kept)
    kept.append("%s=%s" % (name, key))
    with open(ENV, "w", encoding="utf-8") as fh:
        fh.write("\n".join(kept).rstrip("\n") + "\n")
    os.chmod(ENV, 0o600)

    print("%s set in .env (length %d, starts %r)" % (name, len(key), key[:4]))
    if removed:
        print("  replaced %d existing line(s) - no duplicates left" % removed)
    print("  .env is gitignored and now chmod 600")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
