# Narration sampling harness

Decides, on evidence, whether **option C — section-atomic narration** beats the
per-ayah narration the site ships today, and whether the timing sidecar is
accurate enough to drive word-level highlighting.

Everything lands in `out/` (gitignored). The whole sample costs **$5.62**.

## Why this exists

The site currently serves 6,236 independently generated English mp3s. Measured
on the shipped files:

| Artifact | Measured |
|---|---|
| Trailing silence per file | 0.39 s mean → **40 min of dead air** across the Quran (4% of runtime) |
| Loudness drift between adjacent ayat | 1.74 dB mean; **36%** of transitions over 2 dB, 18% over 3 dB |
| Speaking rate | **127 wpm** (audiobook norm 150–160) |

Prosody resets at every one of those 6,236 boundaries. That is the monotone —
not the voice. Rendering a whole section in one pass removes the resets, and
`/with-timestamps` hands back character-level timings from the *same*
generation, so audio and highlighting can never drift apart.

## Setup

QF credentials are already in `.dev.vars`. Add a **Gemini** key to `.env` — free
from <https://aistudio.google.com/apikey>:

```
GEMINI_API_KEY=<your key>
```

Don't paste that line verbatim: the client rejects an obvious placeholder up
front rather than letting it fail later as an opaque error.

Optional: `GEMINI_VOICE`, `GEMINI_VOICE_2`, `GEMINI_TTS_MODEL`,
`NARRATION_PROVIDER` (`gemini` default, or `elevenlabs`), `NARRATION_TIMING`.

### Why Gemini

| Full Qur'an, 16.2 h at 150 wpm | Now | From 2027-01-01 |
|---|---|---|
| Gemini 3.8 Flash-Lite, batch | $4.42 | $8.84 |
| Gemini 3.8 Flash TTS, batch | **$6.60** | $13.21 |
| Gemini 3.8 Flash TTS, standard | $13.21 | $26.42 |
| ElevenLabs | $128.67 of credits, behind a **$299/mo** plan | — |

Beyond price, Gemini takes the delivery direction **out of band**: style is a
`speech_metadata` annotation and the docs state the text field is a strict
verbatim transcript. ElevenLabs puts `[measured, reverent]` inside the text,
where it can be rendered as a literal sound effect. For scripture that failure
mode is removed structurally rather than by careful prompting.

The cost of that choice: Gemini returns audio bytes and nothing else. No
timestamps, no alignment, no timepoints. Timings come from `timing.py`.

## Use

Run from `scripts/`:

```bash
python3 -m narration_sample.build cost
```

```bash
python3 -m narration_sample.build probe
```

```bash
python3 -m narration_sample.build all
```

```bash
python3 scripts/narration_sample/serve.py
```

- `cost` — characters and dollars before you spend anything.
- `probe` — the docs don't say which models return alignment, so this spends
  ~40 characters finding out. Run it first and set `NARRATION_MODEL` to match.
- `control` — free; concatenates the per-ayah mp3s already on disk.
- `render` — the paid renders. Skips anything already present; `--force` to redo.
- `harness` — writes `out/index.html`.
- `all` — control + render + harness.

Then open <http://127.0.0.1:8777/>.

## The experiment

| Variant | Provider | Packaging | Isolates |
|---|---|---|---|
| `control_itani_perayah` | local files | per ayah | what ships today (free) |
| `g0_perayah` | Gemini | per ayah | holds text constant, varies packaging |
| `g1_plain` | Gemini | section | option C, no style direction |
| `g2_styled` | Gemini | section | option C + style direction |
| `g3_voice2` | Gemini | section | option C, second voice |
| `e1_plain`, `e2_tagged` | ElevenLabs | section | comparison only; needs a paid plan |

ElevenLabs variants are off by default. Render them with
`build render --provider elevenlabs`.

`g0_perayah` is the control that matters: comparing it to `c1_plain`
isolates the effect of section-atomic rendering from the change of translation.
Comparing either to `control_itani_perayah` tells you whether the whole package
beats what's live.

The harness opens **blind** — labels hidden, order shuffled per section and
stable within a session. Switching takes preserves your playback position, so
you compare the same moment. Scores are kept in `localStorage`.

Judge on **Al-Baqarah 2:282–284**. Dry legal prose is the honest test; if that
holds attention the rest will.

## Sidecar format

One JSON per render, beside its mp3:

```json
{ "surah": 9, "start": 43, "end": 55,
  "duration": 197.6, "exact_alignment": true, "unplaced_characters": 0,
  "body": "...the section text...",
  "spans": [{"ayah": 43, "start": 0, "end": 118}],
  "ayat":  [{"a": 43, "t0": 0.0, "t1": 11.65}],
  "words": [{"a": 43, "s": 0, "e": 3, "t0": 0.0, "t1": 0.21}] }
```

`spans`, `s` and `e` are character offsets into `body`. Sizes for the whole
Quran: **~146 KB** ayah-level, **~2.5 MB** word-level (collapsed from ~15 MB of
raw character data).

## Timings

Gemini gives none, so `timing.py` supplies them. Providers, best first:

| Provider | Quality | Needs | State |
|---|---|---|---|
| `whisper` | word-level, local, free — **in use** | `whisper-cli` + `ggml-small.en.bin` (both present) | **working: 0.060 s mean error, 87% within 100 ms** |
| `elevenlabs` | forced alignment of known text | the `forced_alignment` permission | **refused** on this key |
| `pause` | **approximate, ayah-level only** | nothing | in use, and visibly wrong |
| `none` | audio plays, no highlighting | nothing | — |

`NARRATION_TIMING=auto` (the default) tries them in that order and records
which one was used in the sidecar, so an approximate result is never passed off
as an exact one.

**The ElevenLabs route is closed.** `/v1/forced-alignment` was probed and
answered:

> The API key you used is missing the permission `forced_alignment` to execute
> this operation.

That permission is not grantable on the free plan, so the hoped-for split
(Gemini for audio, ElevenLabs free purely for timings) does not exist.

**Gemini returns no timings of any kind.** Confirmed against the current
speech-generation docs: the only timing controls are input-side (inline
`<short pause>` tags, `speech_metadata.style`). Google *Cloud* TTS — a
different product on `texttospeech.googleapis.com` — does return `timepoints`,
but only for SSML `<mark>` tags via `enableTimePointing`, and with its own
non-Gemini voices. Keeping the Gemini voice means aligning locally.

### whisper.cpp: known text, so not really ASR

`whisperalign.py` is the answer, and the reason it is reliable is that **the
words are already known** — they are the script we sent. Whisper only supplies
*when*, never *what*:

1. `whisper-cli` transcribes one word per segment with DTW token timestamps.
2. The heard sequence is matched to the known sequence (`difflib`, normalised
   tokens, so punctuation and Haleem's curly quotes cannot cause a mismatch).
3. Times transfer onto the known words; anything misheard or dropped is
   interpolated from its neighbours.

A recognition error therefore softens one word's edge instead of
desynchronising the rest of the section. Unit-tested with a deliberately
corrupted transcript (a misheard word and a dropped word): both were flagged
`INTERP`, placed correctly, and the output stayed monotonic.

`validate()` measures true error rather than asserting accuracy:
`control_itani_perayah.mp3` is per-ayah files concatenated, so its ayah
boundaries are exact by construction. Aligning that file and diffing gives a
real error distribution on real audio before any of this is trusted.

    python3 -m narration_sample.whisperalign check      # is it ready?
    python3 -m narration_sample.whisperalign            # measure the error
    python3 -m narration_sample.whisperalign calibrate  # re-derive the lag

### Measured accuracy

79 ayah boundaries, 5 sections, against exactly known truth:

| Stage | Mean error | Within 100 ms | Within 250 ms | Worst |
|---|---|---|---|---|
| Pause detection (rejected) | — | 0% | 61% | — |
| whisper, as first written | 0.444 s* | 0% | 36%* | 0.689 s* |
| + DTW actually enabled | 0.198 s | 49% | 70% | 0.819 s |
| + token-level `t_dtw` | 0.281 s | 0% | 43% | 0.621 s |
| + lag correction | **0.060 s** | **87.3%** | **97.5%** | 0.341 s |

\* worst section; see below for why the overall figure was misleading.

Word match rate against the Gemini renders is 98.2–99.8%, and word-level
highlighting was verified in-browser at six points across a 128 s section —
correct word and correct ayah every time.

### Three traps on the way there, all of which looked like success

These are written down because each one produced plausible output while being
wrong, and the next person will hit them again.

**1. `-dtw` is silently ignored when flash attention is on.** whisper.cpp
prints, once, at init:

    dtw_token_timestamps is not supported with flash_attn - disabling
    dtw = 0

Flash attention defaults to **on**, so passing `-dtw` alone does nothing and
you get segment-interpolated timestamps instead. They look fine — monotonic,
plausible — but drift with ayah length: error was 0.118 s on 3 s ayat and
0.444 s on 13 s ayat. `-nfa` is mandatory alongside `-dtw`.

**2. The `offsets` field is not the DTW result.** With `-ojf`, each token
carries both `offsets` (derived from segment boundaries) and `t_dtw` (the real
alignment, in centiseconds). `offsets` is unusable at word scale: in a real
sample the token ` set` came back as `1670-1670`, a zero-width span, while its
true position was 660 ms. Read `t_dtw`.

**3. Whisper's DTW timestamps carry a constant lag.** Once the first two were
fixed, every one of the 79 errors was *positive* — min +0.182 s, mean
+0.281 s, sd 0.083 s — and all five sections agreed (+0.20 to +0.33) despite
ayah lengths from 2.9 s to 48 s. That is a bias, not noise. Subtracting
`DTW_LAG = 0.28` takes mean error from 0.281 s to 0.060 s.

The constant is the measured mean, not the value that maximises an accuracy
metric on the same 79 points — fitting the metric to the sample would have
given 0.27 and a better-looking table. It was calibrated on the control
narrator; `calibrate()` re-derives it from any per-ayah render, which is
exactly what `g0_perayah` will provide for the Gemini voice. Override with
`NARRATION_DTW_LAG`.

### Retiming costs nothing

Audio and timings are separate artifacts, so a better aligner can be rolled
over every existing render without re-generating any audio:

    python3 -m narration_sample.build retime

It replaces only the timing fields, leaves text and spans alone, and skips
per-ayah variants whose boundaries are already exact file lengths. All 11
Gemini renders were upgraded from `pause` to `whisper` this way, for zero
quota.

### Pause detection: measured and rejected

The obvious free idea is to put `<long pause>` between ayat and find the gaps
with ffmpeg. It does not work, and the numbers are worth keeping:

| Approach | Within 100 ms | Within 250 ms |
|---|---|---|
| N longest silences | 0% | 23% |
| + word-count position prior (DP) | 0% | 61% |

The reason is specific: in the shipped audio, **mid-ayah pauses average 0.75 s
(max 1.47 s) while ayah-boundary gaps average 0.38 s**. The pauses inside a
sentence are longer than the ones between them, so "pick the longest gaps"
picks the wrong ones. Adding a word-count prior helps a lot but still misses
badly on sections with long ayat.

Making the inserted marker long enough to win outright would need ~1.8 s per
boundary — about 3.1 hours of dead air across the Qur'an, worse than the 40 min
the current build already wastes. `pausealign.py` is kept, clearly flagged, as
a last-resort fallback only.

## Things that will bite you

- **`x-auth-token` takes the RAW token.** Sending `Bearer <token>` returns
  *"The access token is expired or inactive"*, which sends you hunting for the
  wrong bug. `scripts/overview_pipeline/qf_client.py` has this wrong today.
- **A direction tag is part of the billed text and appears in the alignment
  arrays.** `align.py` strips it by offset; if you add tags anywhere other than
  a single section-leading direction, revisit that code or every highlight
  shifts.
- **Tags can be read as literal sound effects.** ElevenLabs warns about this.
  In scripture that is unacceptable — keep to one descriptive voice direction at
  the top of a section, never per-ayah, and listen to every tagged render.
- **Determinism is not guaranteed** even with `seed`. Re-rendering one ayah will
  not match its neighbours, which is the strongest argument for treating the
  section as the atomic unit.
- **`apply_text_normalization` is forced `off`** so the returned characters stay
  in step with the exact string sent. `align.py` still falls back to sequential
  matching and reports `exact_alignment: false` plus an unplaced count if a model
  diverges — watch that field.
- Haleem renders **"God", not "Allah"**, and QF ships two verses with
  `<sup foot_note=…>` markup (stripped here).

## Long sections do not behave like short clips

This is the most expensive lesson here, because every voice and direction
decision was being made on 55-second clips.

Taking the SAME words, voice, style and shift, and rendering them standalone
versus as part of a 166-second section:

| | median F0 | intonation | loud range |
|---|---|---|---|
| 9:48-51 rendered alone (55 s) | 83.6 Hz | 3.32 st | 21.54 dB |
| the same span inside 9:43-55 (166 s) | 93.5 Hz | **2.55 st** | 26.06 dB |

Inside a long section the model sits 1.9 semitones higher, loses 0.77 st of
pitch movement, and speeds up -- while gaining dynamic range. None of that is
visible in a short sample.

It inverts conclusions. A direction asking for pitch variation made a 55 s clip
**31 wpm faster** (125 -> 156) and 4.8 st higher, which looked like a clear
reason to reject it. The same direction on a 184 s section came out **14 wpm
slower** (145 -> 131) and 6 Hz *lower*. Judged on the clip it loses; judged on a
real section it wins on every axis. **Judge any direction change on a
full-length section.**

## Pitch: normalise to a target, never a fixed offset

The same voice reading different passages comes back at different pitches.
Across the five sample sections with one fixed -0.8 st offset applied:

    83.0, 85.1, 87.3, 90.8, 92.2 Hz    -- a 1.8 semitone spread

Over 1,222 sections that is audible drift between neighbouring sections of one
surah. `postfx.shift_to()` measures the render and shifts it onto a target
instead, landing inside 0.04 semitones. It iterates, because both shift methods
undershoot large requested shifts by 0.5-1.5 st, so the arithmetic alone does
not get there.

A render that already sits on target gets no processing at all, which is
strictly better than reaching the same depth by shifting. The production
direction does exactly that on long sections (84.4 Hz unaided against an 83.6 Hz
target), so no tape pass is applied.

## What the prototype actually achieves

All five sample sections, rendered with `prod` and verified.

Pitch is uniform across sections, which is the point of normalising to a target
rather than applying an offset -- note how much shift each section needed to
get there:

| section | ayat | F0 | shift applied | INTONE | jitter | loud range | wpm | word match |
|---|---|---|---|---|---|---|---|---|
| control, ships today | 13 | 83.7 Hz | - | 4.08 | 3.38 | **15.45 dB** | - | - |
| 9:43-55 | 13 | 84.4 Hz | none | 3.01 | 1.11 | 24.15 dB | 131 | 99.8% |
| 2:282-284 | 3 | 83.5 Hz | -2.53 st | 2.41 | 1.04 | 25.51 dB | 134 | 99.1% |
| 18:71-82 | 12 | 83.7 Hz | -1.00 st | 3.25 | 1.08 | 23.53 dB | 144 | 98.9% |
| 55:1-30 | 30 | 83.5 Hz | -2.29 st | 2.29 | 1.08 | 24.44 dB | 123 | 99.3% |
| 56:1-26 | 26 | 83.7 Hz | -3.52 st | 2.98 | 1.20 | 24.50 dB | 107 | 97.6% |

* **Depth matched and uniform**: 83.5-84.4 Hz against the control's 83.7 Hz.
  Base pitch needed up to 3.5 st of correction to get there, so the
  normalisation is doing real work, not rubber-stamping.
* **Dynamic range up 52-65%** on the control. This is the axis that caused the
  monotone complaint.
* **Creak down to about a third** (1.04-1.20 against 3.38).
* A -3.52 st shift cost almost nothing: jitter 1.20 against 1.04-1.11 for
  sections that were barely shifted. Large shifts are safer here than expected.
* **Pace is NOT uniform: 107-144 wpm, a 35% spread.** Pitch was normalised;
  pace was not. Whether that wants normalising too is a judgement call --
  some variation by content is natural, drift between adjacent sections of one
  surah is not.

### Timing quality

1,556 of 1,570 words (99.1%) are anchored to audio the aligner actually heard.
The other 14 are interpolated across gaps and are flagged `interp: true` in the
sidecar, because a guess should not be presented with the authority of a
measurement.

The 14 are not random -- they are typographic:

| cause | examples |
|---|---|
| a word repeated in one section (ambiguous anchor) | `travelled` x3 in 18:71-82 |
| em-dash compounds whisper does not reproduce | `Right--what`, `Left--what`, `front--ahead` |
| Haleem's bracketed editorial insertions | `[the`, `debt]` |

So the alignment floor is set by the typography of the translation, not by the
aligner. Normalising dashes and brackets before sending text to whisper (while
keeping the display text intact) would likely close most of the remaining gap.

### Verified, not assumed

    python3 -m narration_sample.build verify --variants prod

All five sidecars pass: duration matches audio, ayah spans ordered and
non-overlapping, word times monotonic and inside the audio, word count equal to
the body, no span pointing at whitespace, no word outside the ayah it claims.

In the browser, 13 seek probes across the longest section (184 s) and the
hardest one (26 short ayat) hit the **exact** word index every time, with no
tolerance applied. Range requests return 206, so seeking works.

## The single-surah prototype

    python3 -m narration_sample.build surah 55      # render every section
    python3 -m narration_sample.prototype 55        # build the page

Writes a self-contained `out/prototype/` -- the page inlines its data, so it
needs no server to read, only to stream audio with seeking.

It exists because the harness cannot answer the question that matters. The
harness is a lab instrument: blind A/B, score sheets, variant buttons. It
proves the timings are accurate. It cannot tell you whether the thing is good
to read. This renders the same data in the product's own visual language so
that question can be asked.

Two things it is careful to get right:

**It uses the site's real sections.** `config.SAMPLE_SECTIONS` are hand-picked
stress cases, deliberate outliers at 1.5-3.7x the median. Anything meant to
look like the product reads `data/theme_breaks.json` through
`config.sections_for_surah()` instead. Ar-Rahman is 14 sections of 1-14 ayat,
nothing like the 13-ayah monsters the harness was built around.

**Nothing is driven by audio file boundaries.** One mp3 per thematic section;
which word is lit comes from the sidecar's word times. This is the whole point
of option C -- highlighting no longer cares where the audio is cut, so locking
sections and allowing custom breaks stop being in conflict.

### The highlighter must not depend on requestAnimationFrame

The obvious implementation is a rAF loop, and it is what the harness uses. It
is wrong for a product.

rAF only runs while the page is compositing. A backgrounded tab, an occluded or
minimised window, and some remote-display setups all stop it -- and a frozen
highlight that jumps when you come back looks exactly like broken timing data
rather than a paused loop. This was not theoretical: while verifying this page,
rAF delivered **zero** frames with the page open and the audio audible.

So the highlight is driven by a 50 ms interval plus the audio element's own
`timeupdate`, `seeked`, `play` and `loadedmetadata` events. Words change about
twice a second at 130 wpm, so 20 Hz is an order of magnitude more than needed,
and `seeked` makes scrubbing instant. `update()` only writes to the DOM when
the word or ayah actually changes, so the idle cost is one binary search.

## The locked production configuration

Chosen by ear on 2026-12-07 from a four-way comparison on 9:48-51, and now the
`prod` variant in `config.py`:

| | |
|---|---|
| voice | `en-gb-podcaster-1` -- 31, Winchester English (Google's label for RP), Radio Host |
| model | `gemini-3.8-flash-tts` |
| style | `PROD_STYLE` -- the varied direction (beat the plain reverent one on every axis on a full-length section) |
| post | pitch normalised to an 83.6 Hz target; no processing when already on target |
| packaging | section-atomic |

    python3 -m narration_sample.build render --variants prod

Three things about this worth not re-deriving later:

**The voice is nothing the brief would have found.** The brief was "an older
man, an intellectual, think Attenborough". `podcaster-1` is 31 and described as
a radio host; every age and persona filter written from that brief throws it
away. It won because it is the deepest British male voice in the library, and
that only became visible by rendering all 47 and measuring them.

**The style direction is a pitch control.** It is worth -1.1 st on this voice
(93.2 Hz bare -> 87.5 Hz directed) as well as ~25 wpm of pace. Changing the
direction text changes the pitch, so re-measure after any edit to it.

**The pitch shift runs before alignment, not after.** `tape` restores duration
to within 0.008% (13 ms over 163 s), which is well inside the aligner's 0.060 s
mean error, so doing it the other way round would almost certainly be fine.
Almost certainly fine is not worth building on when ordering the two steps
correctly is free: align the audio that actually ships. For per-ayah variants
the shift is applied to each part before its duration is measured, for the same
reason -- those timings ARE the part durations.

## Choosing the narrator

The brief was "an authoritative male English accent -- an older man, an
intellectual; think Attenborough".

Do not pick from the 30 prebuilt voice names. The Extended Voice Library has
**2,150** voices with `accent`, `gender`, `pitch`, `persona` and `description`
metadata, and `GET /v1beta/voices` is free -- it is not metered against TTS
quota. Query it:

    python3 -m narration_sample.voicelab find --accent bristol --gender male
    python3 -m narration_sample.voicelab find --query "documentary" --gender male

Two schema traps:

* The response paginates with **`next_page_token`** (snake_case). Reading the
  camelCase `nextPageToken` returns the first 1000 voices and no token, which
  looks exactly like "the library has 1000 voices". Half the library, silently.
* **There is no `age` field.** Ages are prose inside `description`
  ("56-year-old Nature Documentary Narrator from Bristol"). `voicelab.age_of()`
  parses it. A filter that treats a missing age as a young age drops everything.
* `accent` for RP is **"Winchester English"**. "Received pronunciation" matches
  nothing.

Searching all 2,150: only **15** en-GB male voices state an age of 48+, and
exactly **one** is an older British male with a documentary-narrator persona and
deep/velvety/unhurried delivery:

| voice | age | accent | persona / description |
|---|---|---|---|
| **`en-gb-storyteller-4`** | 56 | Bristol | Nature Documentary Narrator. "deep, velvety, and unhurried" |
| `en-gb-concierge-10` | 64 | Liverpool | Hotel Concierge. "deep, velvety, and unhurried" |
| `en-gb-training-1` | 55 | Winchester (RP) | Instructional Video Host. "confident and clear" |
| `en-gb-techagent-3` | 55 | Glasgow | Tech Support. "reflective, calm, and reassuring" |

Note what the library does **not** have: no Winchester/RP voice over 48 carries
a narration persona or unhurried descriptors. The RP options over 48 are an
instructional host whose description says "currently sitting next to you on the
bus" and a "relaxed" librarian. The brief's accent and the brief's *delivery*
pull apart here, and delivery is the one you hear.

## Flash vs Flash-Lite TTS

Measured on 9:48-51 (the median section: 4 ayat, 106 words), same style
direction, four voices, both models:

| voice | flash wpm | lite wpm | flash seconds | lite seconds |
|---|---|---|---|---|
| `en-gb-storyteller-4` | 118 | 129 | 54.1 | 49.2 |
| `en-gb-concierge-10` | 115 | 125 | 55.1 | 51.0 |
| `en-gb-training-1` | 110 | 122 | 57.6 | 51.9 |
| `en-gb-techagent-3` | 114 | 123 | 55.8 | 51.7 |

**Flash is 8-10% slower than Lite on every voice, in the same direction every
time.** That is not noise, it is Flash honouring the "unhurried" direction more
closely.

**That conclusion later inverted.** "Slower is what we are buying" assumed
slower was always better. It is not: on Ar-Rahman, Flash came back at 93-104
wpm and was described as stretched and ponderous against a 125 wpm reference.
Pace has a floor as well as a ceiling, and Flash can fall through it on
end-stopped text.

Surah 61 was then rendered on Lite -- the only model whose daily cap was still
open -- and landed at **124 wpm overall**, against the 125 wpm of the clip
that was picked as best. The 8-10% that made Lite the worse model is what
makes it the right one for passages Flash over-slows. Choose per surah on
measured pace, not once for the whole Qur'an.

Whole-Qur'an cost, Haleem, 145,682 words, at measured rates:

| model | tier | audio | cost |
|---|---|---|---|
| flash-tts | batch | 21.3 h | **US$8.66** |
| flash-tts | standard | 21.3 h | US$17.31 |
| flash-lite-tts | batch | 19.5 h | US$5.30 |
| flash-lite-tts | standard | 19.5 h | US$10.61 |

The whole argument is worth **US$3.36**, so pick on sound, not price. Prices
double on 2027-01-01.

A slower voice bills *more* for identical text, because audio output is billed
at 25 tokens per second of audio. `build cost` used to assume a flat 150 wpm,
which understated flash by 31%; it now uses the measured rates above.

Renders carry a ~6 dB spread in mean volume between voices (-20.6 dB for
`storyteller-4` to -26.5 dB for `training-1` on Lite), so a production run needs
a loudness-normalisation pass regardless of which voice wins.

## Why the current narration sounds monotone

"Monotone" was assumed to be a pitch problem for months. It is not. Measured
with `prosody.py` against what ships today (9:43-55, 13 ayat):

| | median F0 | intonation (st) | jitter (st) | loudness sd | loudness p5-95 |
|---|---|---|---|---|---|
| **control, ships today** | **83.7 Hz** | **4.08** | **3.38** | **4.89 dB** | **15.45 dB** |
| `en-gb-csagent-13` | 95.2 Hz | 3.95 | 0.94 | 7.60 dB | 25.82 dB |
| `en-gb-podcaster-1` | 87.5 Hz | 3.36 | 1.08 | 6.87 dB | 21.66 dB |
| `en-gb-storyteller-4` | 114.8 Hz | 3.74 | 1.12 | 7.80 dB | 25.73 dB |

The control has **more** pitch movement than every candidate and the *least*
repetitive ayah contours (`prosody contours` gives it r=0.03 against 0.28 for
section-atomic renders). Three plausible explanations died on this data:

* *Not* narrow pitch range -- its intonation is the highest measured.
* *Not* per-ayah contour reset -- its onsets and endings vary MORE than
  section-atomic renders, and its contour correlation is near zero.
* *Not* a shallow voice -- at 83.7 Hz it is deeper than anything in the
  library.

What it actually is: **dynamic range**. The control moves through 15.45 dB where
every Gemini render moves through 21.7-25.8 dB. It never swells and never drops
to a hush. Pitch moves; volume does not. That is what a listener calls flat.

This is consistent with per-ayah packaging: loudness-normalising each ayah file
so playback levels match is exactly the operation that crushes dynamic range.
It also means **every section-atomic render already beats what ships today on
the axis that matters** -- by 40-65%.

Its jitter of 3.38 st, three times any Gemini render, is the other half: that is
vocal creak, not expression. A deep voice near the bottom of its range creaks,
and creak inflates a naive F0 spread statistic while sounding like gravel. Hence
`measure()` reporting intonation and jitter separately rather than one sd. The
first version of this module reported 6.9 st of sd on ordinary read prose
(physically implausible) because octave errors and creak were both folded into
one number.

## Depth: measured, not claimed

`pitch` has three values and calls 1150 voices "low", so it cannot rank depth,
and descriptions say "deep" without saying how deep. Render and measure:

    python3 -m narration_sample.voicelab screen --lang en-GB --gender male

A 27-word probe costs ~0.1 cent per voice, so the whole British male roster
(47 voices) is measurable for the price of one section. Keep `--jobs` at 2-4:
TTS RPM is far lower than text RPM and 8-way concurrency 429s about 40% of a run.

Results worth keeping:

* The deepest British male voice in the library is **93.2 Hz**
  (`en-gb-podcaster-1`), and **nothing reaches the control's 83.7 Hz.** The
  library floor is ~1.9 st above what ships today.
* Metadata actively misleads. The best voice found -- deepest-but-one at
  95.2 Hz, highest intonation at 3.95, lowest jitter at 0.94 -- is
  `en-gb-csagent-13`, described as a *22-year-old customer service agent from
  Bristol*. Every "older man, intellectual" filter discards it. The
  second-deepest, `en-gb-podcaster-1`, is a 31-year-old. Age and persona labels
  do not predict depth or expressiveness; only measurement does.
* **The style direction is a pitch control, not just a pace control.** The
  reverent direction lowers F0 by ~1.1 st versus no direction (93.2 -> 87.5 Hz
  for podcaster-1) as well as slowing delivery.

## Depth and expression pull against each other

Asking Gemini for more expression makes it raise its pitch and speed up. Same
two voices, four style directions:

| voice | style | median F0 | intonation | wpm |
|---|---|---|---|---|
| `podcaster-1` | reverent | 87.5 Hz | 3.36 | 125 |
| `podcaster-1` | witness | 88.6 Hz | 3.49 | 128 |
| `podcaster-1` | documentary | 94.8 Hz | 3.52 | 129 |
| `podcaster-1` | **expressive** | **115.3 Hz** | **4.24** | 156 |
| `csagent-13` | reverent | 95.2 Hz | 3.95 | 117 |
| `csagent-13` | expressive | 112.6 Hz | 3.75 | 141 |

`expressive` bought podcaster-1 the most intonation measured anywhere (4.24,
above the control's 4.08) at the cost of 4.8 semitones of depth and 31 wpm of
pace. The trade is consistent across voices.

`voicelab deepen` decouples them, shifting pitch without changing duration:

    voicelab deepen --src <render>.mp3 --target 84.0

Two methods, audibly different. `rubberband` preserves formants: the same
speaker pitching down. `tape` resamples so formants fall with the pitch: a
physically larger speaker. Perceived depth is as much formants as F0, so `tape`
is often the more convincing one despite being the cruder technique. Both
undershoot the requested target by 0.5-1.5 st at large shifts, so check the
measured result rather than trusting the arithmetic.

Best combinations found:

| render | median F0 | intonation | jitter | wpm |
|---|---|---|---|---|
| `csagent-13` reverent, tape -2.2 st | 85.2 Hz | 3.77 | 1.06 | 117 |
| `podcaster-1` reverent, tape -0.8 st | 83.6 Hz | 3.32 | 1.27 | 125 |
| `podcaster-1` expressive, rubberband -5.5 st | 90.6 Hz | **4.75** | 2.06 | 156 |

The third beats the control on both depth and expression, but 156 wpm is too
fast for scripture and a 5.5 st shift raises jitter to 2.06. The first is the
balanced pick.

## Measured results

14 renders landed before the daily cap. Haleem carries 5–12% **more** words
than Itani in every section, and the section-atomic renders are still shorter
than the control in every case.

| Section | Variant | Dur | Words | wpm | Silence | Loudness sd | Adj. jump |
|---|---|---|---|---|---|---|---|
| 9:43–55 | control (Itani, per-ayah) | 197.6s | 390 | 118 | 27.6% | 1.42 dB | 1.04 dB |
| 9:43–55 | g1 plain | 128.2s | 401 | **188** | 24.0% | 1.08 | 1.21 |
| 9:43–55 | g2 styled | 163.4s | 401 | **147** | 23.2% | 0.96 | 1.11 |
| 9:43–55 | g3 voice2 | 159.4s | 401 | **151** | 21.0% | 0.92 | 0.92 |
| 2:282–284 | control | 145.5s | 331 | 137 | 30.5% | 1.42 | 1.27 |
| 2:282–284 | g1 plain | 116.4s | 349 | 180 | 20.4% | 0.68 | 0.82 |
| 2:282–284 | g2 styled | 132.2s | 349 | 158 | 27.0% | 1.15 | 0.88 |
| 2:282–284 | g3 voice2 | 131.3s | 349 | 159 | 25.2% | 0.71 | 0.70 |
| 18:71–82 | control | 156.2s | 338 | 130 | 32.3% | 1.37 | 1.07 |
| 18:71–82 | g1 plain | 112.7s | 379 | 202 | 24.7% | 1.04 | 1.03 |
| 18:71–82 | g2 styled | 138.6s | 379 | 164 | 27.3% | 1.17 | 1.07 |
| 18:71–82 | g3 voice2 | 133.1s | 379 | 171 | 27.9% | 1.01 | 0.90 |
| 55:1–30 | control | 104.2s | 251 | 145 | 19.7% | 1.18 | 1.61 |
| 55:1–30 | g1 plain | 98.9s | 276 | 167 | 22.9% | 0.76 | 0.73 |
| 55:1–30 | g2 styled | 118.0s | 276 | 140 | 31.5% | 1.07 | 1.27 |

Three things fall out of this:

- **The style direction is the pace control.** With no direction Gemini runs
  167–202 wpm, which is too fast for scripture. `GEMINI_STYLE` pulls it to
  140–164 wpm — the audiobook band. The worry that "unhurried" would reproduce
  the control's sluggishness was wrong in the opposite direction.
- **Loudness stepping is gone.** Adjacent-window jump falls from ~1.32 dB mean
  across the controls to ~0.84 dB on `g3`, and dynamic range from 5.3 dB to
  3.1 dB. That artifact was per-file gain drift between separately rendered
  ayat; one render per section removes it by construction.
- **`g3` (Rasalgethi) is the most even take** on every metric in every section
  it rendered. `g2` vs `g3` is now an ears decision, not a numbers one.

Still unrendered: `g3` for 55:1–30, all variants for 56:1–26, and `g0_perayah`
(the same-voice per-ayah control) — **12 of its 13 parts are on disk; one
render completes it.** That is the single most valuable render left, because it
isolates section-atomic packaging with voice and translation held constant.

## Gemini TTS silently drops text, and the match rate is what catches it

This is the most important failure in the harness, because it is the one that
produces a wrong Qur'an rather than a rough one.

Ar-Rahman 55:47-54 contains the refrain "Which, then, of your Lord's blessings
do you both deny?" four times in eight ayat. One render came back having
spoken it three times: 17 words -- verses 52 and 53 -- were simply absent from
the audio. The recording was fluent, the prosody was good, the sidecar was
internally consistent, and every structural check in `build verify` passed.
Nothing sounded wrong. You could only catch it by following the text.

The signal was whisper's match rate: **76.4%, where every other section of the
surah scored 96-100%.**

It took a wrong diagnosis first. The obvious reading was that whisper had lost
its place among the repeats and skipped ahead -- plausible, because whisper
genuinely does that on repetitive audio, and it reports no error when it does.
A `repair_gaps()` was written to re-transcribe just the window under the long
unmatched run. It recovered 3 of the 17 words, and debugging why exposed the
real answer: the window it computed was **zero seconds long**, because whisper
had placed the end of the third refrain and the start of "They will sit" both
at 27.02 s. There was no gap to re-transcribe.

What settled it was transcribing a fixed window across the join:

    window 20-32s: "...do you both deny? They will sit on couches
                    upholstered with brocade."

The audio really does run straight from the third refrain into verse 54. The
words were never spoken. Whisper was right; **the TTS dropped them.** An
earlier render of the identical script had come back complete at 41.6 s and
100% matched, against 36.9 s for the bad one -- about the 4.7 s those 17 words
need. So the fault is non-deterministic, and a retry is the fix.

`repair_gaps()` was deleted rather than kept. It solved a problem that does
not exist, and its docstring asserted a diagnosis the evidence had refuted;
leaving it in would have been worse than having nothing.

What replaced it:

- **The match rate is a content check, not a quality metric.** Below
  `config.MIN_MATCH` (90%) the render is retried, up to
  `config.TTS_ATTEMPTS`. The *best* attempt is kept, never the newest, so a
  retry can only improve a section. If every attempt falls short the sidecar
  gets a `content_warning` and the build says so loudly.
- `whisperalign.dropped_phrases()` reconstructs the missing text from the
  sidecar, so a failure names the words rather than just a percentage.
- `build verify --surah N` checks the surah's real thematic sections -- not
  the `SAMPLE_SECTIONS` stress cases -- and fails any section whose audio does
  not contain its script.
- The prototype refuses to present suspect audio as sound: the section renders
  its text normally (the text comes from the Haleem data and is unaffected)
  above a banner naming exactly what the recording skips.

Spending TTS quota on a retry is worth it. For scripture, audio that omits a
verse is a far worse failure than audio that is merely aligned imprecisely.

**Watch for this on every repetitive surah.** Ar-Rahman is the extreme case at
31 refrains, but Al-Mursalat, Al-Qamar and the Ash-Shu'ara cycles have the
same shape, and the full 1,222-section run must treat a low match rate as a
blocking error rather than a note.

### One flag, two spellings

The word dicts in flight carry `exact`; the sidecar on disk carries `interp`.
A check that reads only one of them sees every word in the other
representation as fine -- which is how a section missing 17 words first got
reported as perfectly matched. `whisperalign._measured()` is now the single
predicate that understands both, and everything else goes through it.

## The pitch shift was damaging the audio, unevenly

Normalising every section to 83.6 Hz removed pitch drift between neighbours
and introduced something worse in its place.

`tape` is `asetrate` + `aresample` + **`atempo`**, and `atempo` is a WSOLA
time-stretch sized by the shift. Because Gemini's raw renders land at
different pitches, each section got a different amount of it. Across one
surah the raw renders ranged **84.9 to 112.1 Hz -- about 4.8 semitones of
swing from the same voice on the same settings** -- so the processing ranged
from 1.6% to 35%.

Ranked by how much stretch each section received, 55:30-35 sat at the very
top with 1.6% and 55:36-41 at 9.9%. Asked to compare two sections blind, the
reviewer picked 30-35 as the best of the surah and described 36-41 as
"stretched". It was: the filter had stretched it by a tenth. Pace was ruled
out first -- 36-41 is the *faster* of the two, 115 wpm against 103.

An A/B settled it. One section, three processings at identical length and
pace: untouched, `tape` at the shift 36-41 received, and `rubberband` at the
same pitch change. The tape one was identified as stretched; the others were
not.

There is an objective trace of it too. Re-aligning the same section after
each treatment, **`tape` drops whisper's match rate to 98.8% while
`rubberband` holds 100%** with duration preserved exactly. The artifact is
large enough to cost a speech recogniser accuracy, not merely to be disliked.

Wrong turn worth recording: the first explanation was that `shift_to`
iterated by re-shifting its own output, stacking a WSOLA pass, a resample and
a lossy re-encode each time. That is real, and it is fixed -- each attempt now
re-shifts the ORIGINAL by a corrected total, so exactly one generation of
processing reaches the output. But measuring when stacking actually triggers
showed it needs about -4 st, and every section here was within -1.82. All of
them got one pass. The stacking fix is correct hygiene for the -5.19 st case
and was not the cause.

What changed:

- `PROD_PITCH_METHOD` is now **`rubberband`**. It holds duration without
  time-stretching, so the artifact scales with nothing. The cost is that
  formants no longer move with the pitch, which is some of what made `tape`
  sound convincingly larger.
- `config.MAX_SHIFT_ST` (2.5 st). Past it, the render landed too far from
  target to be worth forcing; re-rolling costs one request, while processing
  it that hard costs quality on every listen.
- **The unprocessed render is kept** as `<variant>.raw.mp3`. Pitch processing
  used to happen in place, which destroyed the only copy that had never been
  through a filter -- so when the shift turned out to be the problem, every
  section had to be re-rendered to try anything else. That is the expensive
  part of this mistake and it should not be repeatable.
- `build repitch --surah N [--target HZ] [--method M]` re-derives the shipped
  audio from the raw and rebuilds timings. **Pitch target and method are no
  longer one-way decisions, and changing them costs no quota.**

Note that raising the target does not rescue `tape`: at 92 Hz the mean stretch
is still 5.6% and the worst case 21.9%, because the outlying renders dominate.
The variance in raw render pitch is the real problem; the method choice is
what makes it harmless.

## theme_breaks are section STARTS, and every render assumed ENDS

The harness read `data/theme_breaks.json` as the LAST ayah of each section.
The site reads it as the FIRST. Nothing caught it, because both readings
produce plausible-looking sections of plausible length from the same file.

The authority is `js/ui-renderer.js`:

    breaks.forEach((startVerse, index) => {
        const nextBreak = breaks[index + 1];
        const endVerse = nextBreak ? (nextBreak - 1) : lastVerseNum;

So for Ar-Rahman the site renders **13** sections -- 1-4, 5-9, 10-13, ... --
while the harness had been rendering **14**: 1-1, 2-5, 6-10, ... Only the
very first boundary agrees, and then only by accident.

It surfaced the moment the prototype was put on the real page instead of a
lookalike: the override decorated one section and left twelve untouched,
because exactly one of its sections matched a card. A standalone page would
never have revealed it -- it would have drawn whatever sections it was given
and looked entirely correct.

`config.sections_for_surah()` now reproduces the site's derivation exactly,
including the two preparation steps in `app.js loadSurah()` that are easy to
miss: breaks at or past the ayah count are dropped, and 1 is prepended when
absent. Verified against the live DOM -- the computed list and the rendered
cards are identical for surah 55.

Everything rendered before this is cut in the wrong places. The audio is
fine; the boundaries are not, so it cannot be used and must be re-rendered.

**The lesson is about the prototype's shape, not the bug.** A prototype that
imitates the product can only confirm what it was told. Building on the real
page meant the first mismatch was fatal and immediate, which is the whole
value of doing it that way.

## The pitch target was borrowed from a voice that is not in the library

`PROD_PITCH_TARGET` was 83.6 Hz. That number came from measuring the CONTROL
track -- the narration the site ships today -- at 83.7 Hz, and then making
every new render match it.

The control is a different voice from a different source. This voice library's
**floor is 93.2 Hz**. So the target was unreachable by any voice in it, and
hitting it meant pushing every render 1-3 semitones below its natural range,
every time, forever.

Described by the reviewer, unprompted: *"it sounds like a slowed down
computer."* Both halves of that are literally what the processing does.

- **"Slowed down"** -- pitch-down is the acoustic signature of a tape running
  slow, so lowering F0 reads as slowing even when the tempo is untouched. It
  was untouched: raw and shipped measured 120/132/99/127/132 wpm, identical.
- **"Computer"** -- `rubberband` holds formants fixed while dropping F0. A
  real speaker cannot do that; a larger chest moves both together. Preserving
  formants is what makes the result sound synthetic rather than deep, and it
  is the reason `tape` sounded more convincing despite the time-stretch
  damage. Neither method was good. The operation was the problem.

The trap was that this was invisible from the start. The clip chosen as "the
right depth" early on had already been pitched down the same way, so the
processing was baked into the reference before there was anything to compare
it against. Every later judgement was made against a processed baseline.

Surah 61 now ships unprocessed, straight from the model:

    build repitch --surah 61 --target 0

which is free, because the raw renders are kept. The narration sits at
87-100 Hz rather than ~84 -- a lighter instrument, a person reading rather
than a large room.

**If depth is wanted, it has to come from the voice, not from a filter.**
Pick a voice that is naturally low and accept where it sits, or re-roll
renders until one lands low on its own -- the same voice varies 84.9-112.1 Hz
across renders. Processing F0 after the fact costs either time-stretch
artifacts or formant mismatch, and there is no third option.

## Hard limits found the hard way

**`setkey` takes the full variable name.** `setkey gemini` used to uppercase to
`GEMINI` and write a `GEMINI=` line, which nothing reads -- so the old key in
`GEMINI_API_KEY=` stayed in force and every call kept reporting the old tier,
while the tool printed a cheerful success. Because `GEMINI` was not in `SHAPES`,
the format check was skipped too, so a 53-char `AQ.…` key passed a validator
that only knew about 39-char `AIza…` keys. `setkey` now aliases short names and
accepts both key shapes.

**A successful render does not prove you are on a paid tier.** A new key in a
new project gets its own fresh 10-requests-per-day free allowance, which works
and then dies on request 11. Probe the tier instead: free-tier RPM on flash is
~10-30 and Tier 1 is ~1000, so 40 concurrent tiny `generateContent` calls either
all succeed (paid) or come back 429 with a quota id ending `-FreeTier`. The
rejected ones cost nothing.


- **Free tier is 10 TTS requests/day** for `gemini-3.8-flash-tts`. Not a
  character budget — a request count. The cap is what stopped the run:
  `Rate limit exceeded ... (limit: 10 requests per day on Free Tier)`.
  At that rate the 1,228-section Qur'an takes ~123 days. `gemini.py` now
  raises `QuotaError` immediately on a per-day 429 instead of retrying.
- **Billing must be settled to lift it.** An earlier call returned
  `Your billing account has an outstanding balance` — the account has billing
  configured but is demoted to free-tier limits until it is paid. Paid tier
  puts the whole Qur'an at roughly $6.60 on the batch tier.
- **Per-ayah variants now resume.** They cost one request per ayah, so a
  13-ayah section could never finish inside a 10/day cap. Existing
  `_tmp_*.mp3` parts are reused and kept rather than deleted after concat.

## Status

Harness verified working against real renders: HTTP Range serving, seeking,
and ayah highlighting all confirmed in-browser (scrub to 3s/20s/62s/100s →
ayah 43/45/48/52, correct every time, paused or playing).

Two bugs were found and fixed by that verification:

- `serve.py` used `SimpleHTTPRequestHandler`, which ignores `Range` and always
  answers 200 with the whole file. Browsers will *play* that but refuse to
  *seek* in it — `currentTime` silently snaps back. Click-to-seek and
  position-preserving variant switching were both dead. It now serves 206
  Partial Content, threaded.
- The highlighter's `tick()` was gated on `!au.paused`, so scrubbing while
  paused never moved the highlight, and a buffering stall mid-seek left it
  stale. The gate is gone and ayah spans now hold through inter-ayah gaps
  instead of blinking off.

Word-level highlighting is live and verified end to end on the single-surah
prototype: 16 probes across two sections (48 words, and the 112-word 72 s
section where the refrain repeats) matched the sidecar exactly, with exactly
one word lit and one ayah active at every sampled time.

A third bug surfaced there and is fixed: `load()` never reset `lastWord` /
`lastAyah` or cleared the DOM, and `update()` only ever clears the one word it
lit last, by index *within the current section*. So switching sections
stranded the old section's highlight permanently and then cleared the wrong
word in the new one. Playing section A then section B was enough to trigger
it. `load()` now clears all highlights and resets both cursors.

**Ar-Rahman is rendered: 14/14 sections, 760 timed words, 7.7 minutes.**
13 pass `build verify --surah 55`. The fourteenth, 55:47-54, is audio with an
ayah pair missing (see the section above) and needs one re-render; the daily
TTS cap was already spent when that was found. The prototype ships it clearly
flagged rather than silently.

## Splitting the twenty-eight long sections

Twenty-eight of the 1110 sections ran past two minutes; one, 9:43-55, past
three. They are split, and `split.py` is the whole of it:

    python3 -m narration_sample.split --lock     # freeze the decisions
    python3 -m narration_sample.split            # what would happen
    python3 -m narration_sample.split --apply    # cut and align
    python3 -m narration_sample.split --verify   # re-read what is on disk

Result: 59 parts, longest 106.8 s, every one under the 120 s limit. Nothing
was re-rendered and nothing was paid for; cutting is ffmpeg and alignment is
the local whisper model.

### A long section does not become two sections

The tempting move is to add a break to `theme_breaks.json` and let 2:142-148
render as 142-143 and 144-148. It is wrong here for a reason only visible in
the data: thematic labels are keyed by a section's LAST ayah, so the first
piece of every split would come out unlabelled. Twenty-eight new labels would
have to be written before the split could ship, every section id in `out/`
would change, and 2:282 -- the longest verse in the Qur'an, 109 s on its own
-- cannot be split at an ayah boundary at any price.

So the section stays one section and the AUDIO arrives in parts. The whole
section's `prod.mp3` and `prod.json` are left exactly as they were; the parts
are an addition, and `prototype.py` emits them as `parts` beside the section
it already emitted. A player that knows nothing about parts is unaffected.

### Where a cut may fall is not a matter of opinion

`prod.json`'s word times are not evidence of silence. The last word of an ayah
has its `t1` padded out through the pause that follows it -- measured across
these 31 cuts, by 0.38 s to 1.47 s -- so **every** cut looks like it lands
mid-word when tested against a word's own span. That test is wrong and will
reject all 31. The real test is the pause `silencedetect` measured, which
travels with each decision as `silence: [p0, p1]`, and the cut sits at its
midpoint so both parts keep room at the seam. Narrowest pause used: 0.42 s.

### Each part carries its own clock, because the shared one cannot be trusted

The first design kept one clock per section and had the player add an offset
per part. It was abandoned on measurement. An mp3 cut with `-c copy` carries
the original's Xing/LAME header, so the decoder applies the original's
gapless trim to a file that does not need it: the parts of 2:142-148 decode
to 0.147 s **less** than the section they came from. Cutting on an exact frame
boundary read from the packet table does not help, and neither does the
segment muxer. Checked against the section's own timings, every word of part 2
sat 0.162 s off -- consistently, the whole part, half a word of highlighting.

Aligning each part against the file the browser will actually play settles it
by measurement instead. It pays for itself twice: it also re-reads the audio
against the text it should contain, so a cut that clipped a word would show up
as a fall in the match rate rather than as a silent defect. 59 parts, median
match 99.4 %, 24 at 100 %, worst 92.1 % -- and `dropped_phrases` empty for
every one of them. That worst case, 8:55-66 part 2, is the verse about a
hundred and two hundred and a thousand fighters: whisper writes the numbers as
digits, so "two thousand" scores as a miss. Nothing is missing from the audio.

### Two clamps at the edges, both measured

Whisper puts the first word of a file at 0 whether or not the file opens with
silence, and a part cut at a pause midpoint always does -- 0.14 s to 0.62 s of
it. Left alone the opening word of every part lights up before it is spoken.
At the other end, a part aligned on a padded copy (see below) can put its last
word's end inside the padding, 0.66 s past where the speaking stops.
`edge_silence()` measures both ends and each clamp may only move a word
inwards, never past its own other edge. After it: median lead-in 0.27 s,
median run-out 0.35 s, no negative or inverted span anywhere.

### whisper.cpp with DTW can abort after succeeding

37:11-39 part 1 transcribes correctly -- every segment printed, one of them
twice and out of order -- and then exits -6 with no message. It is the file,
not the machine: three thread counts all aborted on it, while the same audio
with a second of silence appended aligned first time. So `align_part()` falls
back to a padded copy. Appending is the one change to the input that cannot
move a timestamp, since every word is over before the padding begins, and the
sidecar records `aligned_padded` when it was needed.

### Verified, not assumed

`--verify` re-measures every part file rather than trusting the table written
beside it, and asks the one question that catches a bad seam: run the parts'
text together and it must be the section's text exactly. A word lost or
duplicated at a cut shows up there and nowhere else. 59/59 pass. All six
spot-checked parts also load in a real browser with durations matching their
sidecars to the millisecond, and seek and play to the end.

### Where the decisions live

`out/_splits/manifest.json` holds the candidates and the recommendation for
each section, with al-Biqa'i's reading where it speaks to the boundary;
`splitpicker.html` is the review page; `out/_splits/decisions.json` is the
frozen answer, in the same shape the page posts, so a hand-moved cut and a
recommended one are the same kind of thing to the splitter. Per section,
`prod.split.json` is the table of parts -- named so, not `prod.parts.json`,
because that is caught by a glob for `prod.part*.json`.

## Haleem is the site's default, Itani is still there

`publish.py` puts both halves of that onto the real site and is idempotent:

    python3 -m narration_sample.publish --text      # into data/quran_data.json
    python3 -m narration_sample.publish --bundle    # into data/audio/narration
    python3 -m narration_sample.publish             # both

### The text

`ayah_en` now holds Abdel Haleem and `ayah_en_itani` holds Talal Itani. That
way round because `ayah_en` is read by app.js, ui-renderer.js, the downloader,
the video exporter and the SEO description, all of which mean "the English
text" -- changing what is in it IS making Haleem the default, and nothing
downstream had to learn a new key. `ui-renderer.js` gained one function,
`translationKey()`, which is the only place that decides which field a
reader's choice reads from. Neither translation is copied over the other and
nothing is mutated at run time, so switching is a re-render, not a rewrite.

Re-running must not lose Itani, so `ayah_en_itani` is written only when it is
absent. Without that guard the second run would file the Haleem text away as
Itani and the original would be gone from the repo.

Fifteen verses needed a repair on the way in. Quran.com's Haleem carries
footnote anchors inside the verse text; strip them and the following space
goes too, leaving "the Ever Watchful.Neither slumber" and "say ,'God is
enough'". A space is never closed up before a PERIOD, only before the other
marks: Haleem writes a trailing-off oath as ". . .", with the spaces, in three
verses, and a rule that tidied those turned his ellipsis into "...".

### The audio

Three files, split by how often each is needed:

    index.json         every surah's sections, durations and audio names, no
                       text and no timings: 124 KB, loaded once
    timings/SSS.json   one surah's words and ayah spans, loaded when that
                       surah is opened. All 114 together are 7.8 MB, which is
                       why they are not one file; al-Baqarah alone is 609 KB
    SSS_AAA-BBB.mp3    1141 files, 18.2 h, hard-linked rather than copied so a
                       second gigabyte of mp3 does not land on the disk

A split section ships as several files and every word carries `p`, the part it
falls in, with `t`, the time inside THAT file. An unsplit section is the same
shape with one part, so `js/narration.js` has one code path and never asks
which kind it is holding. Char offsets index the whole section's body either
way, so a split section still renders as one continuous passage.

### Only the English leg changes

The site's model is "hear the section in Arabic, then hear it in English", and
that is intact: the Arabic is still per ayah from the chosen reciter, and the
English that follows is one file for the section instead of one per verse. A
narration part is an ordinary item in `playQueue` with its own type, so the
two gapless players, the speed control, the wake lock and the error handling
are all the site's own. `audio-player.js` gained about fifteen lines.

Downloads follow the same rule. `translationLeg()` in `audio-downloader.js`
loads a surah's timings before asking -- a bulk download reaches surahs the
reader never opened, and without them it would quietly stitch Haleem's words
on the page to Itani's recording.

### What a dropped phrase actually looks like

The gate that decides whether to warn a reader was wrong twice before it was
right, and both wrong answers looked reasonable:

- **Match percentage** punishes a short section for a hyphen: two tokens out
  of fourteen is over ten per cent. It flagged four sections, all of them fine.
- **Any run of unmatched words** flagged twenty-nine, also all fine. Whisper
  writes "all-knowing" as one token where Haleem writes "all knowing", so
  every divine-name formula reads as a three-word run it could not match, and
  it has no idea what to do with "Alif Lam Mim" either.

A real drop has NO TIME IN IT: the measured words either side meet, leaving no
audio for the script's words to occupy. Five runs in 1110 sections pass that
test. Three are the ". . ." ellipsis, which is punctuation. Two are real, and
both are a bracketed interpolation Gemini skipped -- the audio says "wipe them
off the earth" where the text reads "off the [face of the] earth", and "We
saved him and Lot to the land" where it reads "Lot [and sent them] to the
land". Those two sections carry a note in the UI; the other 1108 do not.

The seventeen-word drop from Ar-Rahman that this harness was built to catch
registers on that test unmistakably -- 17 words in 0.000 s -- and turns out to
sit in `055_047-054`, a section the corrected sectioning no longer produces.

### prototype.py is retired

It is refused rather than deleted, because it would write
`data/audio/narration/index.json` in its own old shape over the one
`publish.py` writes, and the site would stop finding its narration.
