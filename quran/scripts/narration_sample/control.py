"""
Build the control track from the per-ayah mp3s already on disk.

Costs nothing and is the honest baseline: it is byte-for-byte what the site
serves today, including the ~0.39 s of trailing silence per file and the
loudness drift between adjacent ayat.
"""

import os
import subprocess
import tempfile

from . import align, config


def ayah_path(surah, ayah, lang="english"):
    return os.path.join(config.ROOT, "data", "audio", lang,
                        "%03d%03d.mp3" % (surah, ayah))


def probe_duration(path):
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", path,
    ])
    return float(out.strip())


def concat(surah, start, end, dest, lang="english"):
    """
    Concatenate a section's per-ayah files into one mp3 and return its sidecar.

    Stream copy (-c copy): no re-encode, so the control is unaltered.
    """
    paths = []
    for a in range(start, end + 1):
        p = ayah_path(surah, a, lang)
        if not os.path.exists(p):
            raise FileNotFoundError(p)
        paths.append((a, p))

    fd, listfile = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for _, p in paths:
                fh.write("file '%s'\n" % p.replace("'", "'\\''"))
        subprocess.check_call([
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", listfile,
            "-c", "copy", dest,
        ])
    finally:
        os.unlink(listfile)

    pairs = [(a, probe_duration(p)) for a, p in paths]
    return align.ayah_sidecar_from_durations(pairs)
