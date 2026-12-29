"""
Rebuild the 114 podcast episodes so the English is Haleem, not Itani.

The published episodes (rss.com, November 2025) read Talal Itani's
translation one ayah at a time. The site now reads M.A.S. Abdel Haleem's, one
thematic section at a time, so the podcast and the product no longer say the
same words. This rebuilds every episode from the same pieces the site plays.

    cd quran/scripts
    python3 -m narration_sample.episodes fetch          # the Arabic, once
    python3 -m narration_sample.episodes build          # all 114
    python3 -m narration_sample.episodes build --surah 1 36
    python3 -m narration_sample.episodes verify

RECIPE
------
Recovered from the published audio rather than assumed, by correlating each
candidate piece's loudness envelope against episode 001 and reading off the
running order (every boundary landed within 0.06 s):

    intro/NNN.mp3
    then, for each thematic section:
        the Arabic of each ayah in it, in order
        then the English for the whole section

Pieces are butt-joined with nothing between them. The site adds no silence
either -- the pauses you hear are inside the recordings.

Two things the rebuild deliberately does NOT reproduce.

The published episode 001 is missing the English for ayah 1. That is the
dropped-translation bug getAudioUrl still carries a comment about: a defunct
CORS proxy failed, createStitchedAudioBlob caught it, warned, and exported
the gap. Reading from local files cannot drop a piece silently -- a missing
file raises here.

The published grouping of surah 1 is (1-4), (5), (6-7); today's is (1), (2-4),
(5-7). The sections were re-cut after the podcast went out, and this follows
today's, because the point is to match the site.

FORMAT
------
Published episodes are mono, 44.1 kHz, 128 kbps, with cover art and ID3 tags.
The sources disagree -- narration is 24 kHz mono, the Arabic 44.1 kHz stereo,
the rest 44.1 kHz mono -- so every piece is decoded to 44.1 kHz mono PCM and
the whole episode encoded once, which is what the browser's stitcher did.

The site pans the Arabic 25% right and the translation 25% left. The
published episodes are mono, so rss.com flattens that on ingest; rendering
mono here matches what a listener actually hears.
"""

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import config

ROOT = config.ROOT
BUNDLE = os.path.join(ROOT, "data", "audio", "narration")
INDEX = os.path.join(BUNDLE, "index.json")
INTRO = os.path.join(ROOT, "data", "audio", "intro")
RECITER = os.environ.get("EPISODE_RECITER", "Alafasy_128kbps")
ARABIC = os.path.join(ROOT, "data", "audio", "arabic", RECITER)
OUT = os.path.join(ROOT, "data", "audio", "episodes")
COVER = os.path.join(OUT, "cover.png")
TITLES = os.path.join(os.path.dirname(__file__), "episode_titles.json")

EVERYAYAH = "https://everyayah.com/data/%s/%03d%03d.mp3"
RATE, ALBUM, ARTIST = 44100, "Thematic Quran - English", "The Thematic Quran Project"


def _say(*a):
    print(*a)
    sys.stdout.flush()


def manifest():
    with open(INDEX, encoding="utf-8") as fh:
        return json.load(fh)["surahs"]


def titles():
    with open(TITLES, encoding="utf-8") as fh:
        return {int(k): v for k, v in json.load(fh).items()}


def ayah_count(surah, surahs):
    """Last ayah of the surah, from the sections themselves."""
    return max(s["end"] for s in surahs[str(surah)])


# ------------------------------------------------------------------ Arabic

def fetch_one(args):
    surah, verse = args
    dest = os.path.join(ARABIC, "%03d%03d.mp3" % (surah, verse))
    if os.path.exists(dest) and os.path.getsize(dest) > 1000:
        return "have"
    url = EVERYAYAH % (RECITER, surah, verse)
    tmp = dest + ".part"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "thematic-quran-episode-builder"})
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as fh:
            fh.write(r.read())
    except (urllib.error.URLError, OSError) as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        return "fail:%03d%03d:%s" % (surah, verse, e)
    if os.path.getsize(tmp) < 1000:
        os.remove(tmp)
        return "fail:%03d%03d:too small" % (surah, verse)
    os.replace(tmp, dest)
    return "got"


def fetch(surahs_arg=None):
    """
    Pull the recitation once into data/audio/arabic/<reciter>/.

    The other three legs are already on disk; only the Arabic has always been
    streamed from everyayah.com, so it is the one thing a local build needs to
    bring down. Six at a time, resumable, and re-running it costs nothing.
    """
    os.makedirs(ARABIC, exist_ok=True)
    surahs = manifest()
    want = []
    for s in (surahs_arg or range(1, 115)):
        for v in range(1, ayah_count(s, surahs) + 1):
            want.append((s, v))

    _say("  %d ayat wanted from everyayah.com/%s" % (len(want), RECITER))
    done = {"have": 0, "got": 0}
    fails = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for i, r in enumerate(pool.map(fetch_one, want), 1):
            if r.startswith("fail"):
                fails.append(r)
            else:
                done[r] += 1
            if i % 500 == 0 or i == len(want):
                _say("    %5d/%d  on disk %d, fetched %d, failed %d"
                     % (i, len(want), done["have"], done["got"], len(fails)))
    if fails:
        _say("  %d failed:" % len(fails))
        for f in fails[:10]:
            _say("    " + f)
        return 1
    mb = sum(os.path.getsize(os.path.join(ARABIC, f))
             for f in os.listdir(ARABIC) if f.endswith(".mp3")) / 1e6
    _say("  complete: %d files, %.0f MB" % (len(want), mb))
    return 0


# ----------------------------------------------------------------- episodes

def pieces_for(surah, surahs):
    """
    Every file that goes into one episode, in playing order.

    A missing piece raises rather than being skipped: the published episodes
    already show what silently skipping one costs.
    """
    out = [os.path.join(INTRO, "%03d.mp3" % surah)]
    for sec in surahs[str(surah)]:
        for v in range(sec["start"], sec["end"] + 1):
            out.append(os.path.join(ARABIC, "%03d%03d.mp3" % (surah, v)))
        for f in sec["files"]:
            out.append(os.path.join(BUNDLE, f["file"]))
    missing = [p for p in out if not os.path.exists(p)]
    if missing:
        raise SystemExit("surah %d is missing %d piece(s), first: %s"
                         % (surah, len(missing), missing[0]))
    return out


def decode(path):
    """One piece as 44.1 kHz mono signed 16-bit PCM."""
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-map", "0:a", "-ac", "1",
         "-ar", str(RATE), "-f", "s16le", "-"],
        capture_output=True)
    if p.returncode != 0:
        raise SystemExit("cannot decode %s: %s" % (path, p.stderr.decode()[:200]))
    return p.stdout


def build_one(surah, surahs, title, cover):
    dest = os.path.join(OUT, "%03d.mp3" % surah)
    pieces = pieces_for(surah, surahs)

    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", "pipe:0"]
    if cover:
        cmd += ["-i", cover]
    cmd += ["-map", "0:a"]
    if cover:
        cmd += ["-map", "1:v", "-c:v", "copy", "-disposition:v", "attached_pic",
                "-metadata:s:v", "title=Album cover"]
    cmd += ["-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3",
            "-metadata", "title=%s" % title,
            "-metadata", "artist=%s" % ARTIST,
            "-metadata", "album=%s" % ALBUM,
            "-metadata", "track=%d" % surah,
            "-metadata", "genre=Spiritual",
            dest]

    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    frames = 0
    try:
        for p in pieces:
            pcm = decode(p)
            frames += len(pcm) // 2
            enc.stdin.write(pcm)
        enc.stdin.close()
    except BrokenPipeError:
        pass
    err = enc.stderr.read().decode()
    if enc.wait() != 0:
        raise SystemExit("encode failed for surah %d: %s" % (surah, err[:300]))
    return dest, len(pieces), frames / float(RATE)


def build(surahs_arg=None):
    os.makedirs(OUT, exist_ok=True)
    surahs, names = manifest(), titles()
    cover = COVER if os.path.exists(COVER) else None
    if not cover:
        _say("  no cover.png in %s -- episodes will carry no artwork" % OUT)

    todo = list(surahs_arg or range(1, 115))
    total_s, total_b = 0.0, 0
    for s in todo:
        dest, n, dur = build_one(s, surahs, names[s], cover)
        size = os.path.getsize(dest)
        total_s += dur
        total_b += size
        _say("  %03d  %-46s %3d pieces  %7.1f s  %6.1f MB"
             % (s, names[s][:46], n, dur, size / 1e6))
    _say("\n  %d episodes, %.1f h, %.2f GB in %s"
         % (len(todo), total_s / 3600.0, total_b / 1e9, OUT))
    return 0


def verify(surahs_arg=None):
    """
    Does each episode contain what it should, and nothing missing?

    The check that matters is duration: an episode must be as long as its
    pieces decode to, within the slack mp3 encoding adds. A piece quietly
    absent shows up here as a shortfall.
    """
    surahs = manifest()
    bad = 0
    for s in (surahs_arg or range(1, 115)):
        dest = os.path.join(OUT, "%03d.mp3" % s)
        if not os.path.exists(dest):
            _say("  %03d  MISSING" % s)
            bad += 1
            continue
        want = sum(len(decode(p)) // 2 for p in pieces_for(s, surahs)) / float(RATE)
        got = float(subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "format=duration", "-of", "csv=p=0", dest],
            capture_output=True, text=True).stdout.strip())
        off = got - want
        ok = abs(off) < 0.5
        bad += 0 if ok else 1
        _say("  %03d  pieces %8.2f s   file %8.2f s   %+.3f s  %s"
             % (s, want, got, off, "ok" if ok else "MISMATCH"))
    _say("\n  %s" % ("all episodes match their pieces" if not bad
                     else "%d episode(s) need attention" % bad))
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("command", choices=["fetch", "build", "verify"])
    ap.add_argument("--surah", type=int, nargs="*")
    a = ap.parse_args(argv)
    return {"fetch": fetch, "build": build, "verify": verify}[a.command](a.surah)


if __name__ == "__main__":
    raise SystemExit(main())
