# Uploading audio to Cloudflare R2

The site's audio does not live in git. `.gitignore` excludes `data/audio/`, so
every mp3 is served from the R2 bucket `thematicquran-audio` through the public
custom domain `audio.thematicquran.com`. Putting new audio on the site means
uploading it to that bucket.

The web uploader caps out at 100 files at a time, which is why this is done
from the terminal with `rclone`.

Every path below is relative to `quran/`, the directory the site lives in
since the repo was reorganised. Cloudflare Pages builds from `quran/` too, so
a file at `quran/css/styles.css` is served as `/css/styles.css`.

## Before you start

Nothing to set up and no credentials to find. The remote is already configured
on this Mac under the name `r2-storage`, and `rclone` authenticates itself.
Check it answers:

    rclone lsf r2-storage:

The trailing `:` is part of the remote's name — without it `rclone` looks for a
local folder called `r2-storage` and fails.

Never paste the R2 token, Access Key ID or Secret Access Key into a chat, a
note or a file. They grant full read and write on the bucket. `rclone config
show` prints the secret, so don't run that either. If a key has been shared,
rotate it in the Cloudflare dashboard.

## The one command

    cd ~/Desktop/thematic-quran-web/quran
    rclone copy data/audio/narration r2-storage:thematicquran-audio/narration --progress

Two things make that command safe, and both matter:

**`copy`, never `sync`.** `copy` adds and overwrites. `sync` makes the
destination match the source *and deletes everything the source does not
contain*. The bucket holds about 2.1 GB across `english/`, `urdu/`, `intro/`
and `bismillah.mp3` that no single local folder contains, so

    rclone sync data/audio/narration r2-storage:thematicquran-audio   # DO NOT

would delete all 12,592 of those objects — the site's entire audio library.
This was measured, not guessed. There is no undo.

**A destination prefix, never the bare bucket.** The last path segment is
where the files land. `…:thematicquran-audio/narration` puts them under
`narration/`; `…:thematicquran-audio` scatters them across the bucket root
next to `english/` and `urdu/`.

## Check before you commit to it

`--dry-run` performs no writes and prints what would happen. Worth doing
whenever the source folder or the destination prefix is new:

    rclone copy data/audio/narration r2-storage:thematicquran-audio/narration --dry-run

Read the last line: the file count and total size should match the folder you
meant to send. If the output mentions *delete*, stop — a `copy` never deletes,
so that word means the command is a `sync`.

## After the upload

Count what arrived and compare against the folder:

    rclone size r2-storage:thematicquran-audio/narration
    du -sh data/audio/narration

Re-running the same `copy` is cheap and safe: `rclone` skips files already
there with a matching size and timestamp, so it only sends what is missing.
That is also how to finish an upload that was interrupted — just run it again.

## What the bucket holds

    english/            per-ayah Itani translation audio
    urdu/               per-ayah Urdu translation audio
    intro/              per-surah introductions
    narration/          Haleem section narration + timings (see below)
    bismillah.mp3
    ffmpeg-core.wasm

`narration/` is not only audio. It also carries the JSON the player needs:

    narration/index.json          which sections exist, and their files
    narration/timings/NNN.json    word-level timings, one file per surah
    narration/*.mp3               one file per section, or per part of a
                                  long section

Those three have to be uploaded **together**, because the timings describe
those exact mp3s. `js/narration.js` takes all of them from whichever origin
answers first — R2, then the local `data/audio/narration/` copy — so a
half-finished upload cannot mix one build's audio with another build's word
times.

A browser fetching `index.json` needs CORS; an `<audio>` element playing an
mp3 does not. The bucket's CORS policy already allows `thematicquran.com` and
`www.thematicquran.com`, and deliberately not `localhost` — which is why local
development falls through to the local copy. If the JSON ever fails to load on
the live site with a CORS error in the console, that policy is what to check.

## Order of operations when shipping new narration

1. Build the bundle (from `scripts/`, which is where the module path works):

       cd ~/Desktop/thematic-quran-web/quran/scripts
       python3 -m narration_sample.publish --bundle

2. Upload it, from the repo root:

       cd ~/Desktop/thematic-quran-web/quran
       rclone copy data/audio/narration r2-storage:thematicquran-audio/narration --progress

3. Then commit and deploy the site.

R2 first. The site only looks for these files once the new JavaScript is
deployed, so uploading first means there is never a moment when the site asks
for files that are not there yet.
