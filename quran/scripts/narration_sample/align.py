"""
Collapse ElevenLabs character-level alignment into a shippable timing sidecar.

The API returns, for the text we sent:
    alignment.characters                      -> ["H", "e", "l", ...]
    alignment.character_start_times_seconds   -> [0.0, 0.06, ...]
    alignment.character_end_times_seconds     -> [0.06, 0.11, ...]

Raw, that is ~15 MB for the whole Quran. Collapsed to ayah + word timings it is
~146 KB (ayah only) or ~2.5 MB (word level) -- small enough to ship per section.

Two things this module has to get right:

  1. A leading direction tag like "[measured, reverent]" IS part of the text we
     sent, so its characters appear in the alignment arrays. They must never
     leak into the sidecar, or every highlight will be offset.
  2. The returned character list is not guaranteed to be byte-identical to the
     text we sent (normalisation, or a model that re-spells something). So we
     align by sequential matching rather than assuming index equality, and we
     report how well it matched.
"""


def map_characters_to_text(chars, text):
    """
    Sequential alignment of the returned character list onto `text`.

    Returns (positions, exact) where positions[i] is the index in `text` that
    chars[i] corresponds to (or None if it could not be placed), and `exact` is
    True when the two sequences were identical.
    """
    if len(chars) == len(text) and "".join(chars) == text:
        return list(range(len(text))), True

    positions = []
    j = 0
    for c in chars:
        found = None
        k = j
        # Bounded probe: a normalisation difference is local, not global.
        limit = min(len(text), j + 64)
        while k < limit:
            if text[k] == c:
                found = k
                break
            k += 1
        if found is None:
            positions.append(None)
        else:
            positions.append(found)
            j = found + 1
    return positions, False


def _window(spans_idx, starts, ends):
    """(t0, t1) over a set of alignment indices; None if the set is empty."""
    if not spans_idx:
        return None
    t0 = min(starts[i] for i in spans_idx)
    t1 = max(ends[i] for i in spans_idx)
    return (round(float(t0), 3), round(float(t1), 3))


def build_sidecar(alignment, script, body_offset, ayah_spans, word_spans_list,
                  meta=None, include_words=True):
    """
    Turn one render's alignment into a sidecar dict.

    `ayah_spans` and `word_spans_list` are body-relative char spans, so the
    sidecar never mentions the direction tag.
    """
    chars = alignment.get("characters") or []
    starts = alignment.get("character_start_times_seconds") or []
    ends = alignment.get("character_end_times_seconds") or []
    if not chars or len(chars) != len(starts) or len(chars) != len(ends):
        raise ValueError(
            "malformed alignment: %d chars, %d starts, %d ends"
            % (len(chars), len(starts), len(ends))
        )

    positions, exact = map_characters_to_text(chars, script)

    # body-relative text index -> alignment indices that landed on it
    by_body = {}
    unplaced = 0
    for i, p in enumerate(positions):
        if p is None:
            unplaced += 1
            continue
        b = p - body_offset
        if b < 0:
            continue  # a character of the direction tag; drop it
        by_body.setdefault(b, []).append(i)

    def idx_for(span_start, span_end):
        out = []
        for b in range(span_start, span_end):
            out.extend(by_body.get(b, ()))
        return out

    ayat = []
    for sp in ayah_spans:
        w = _window(idx_for(sp["start"], sp["end"]), starts, ends)
        ayat.append(dict(a=sp["ayah"], t0=(w[0] if w else None), t1=(w[1] if w else None)))

    words = []
    if include_words:
        # ayah lookup per body offset, so each word carries its ayah
        owner = {}
        for sp in ayah_spans:
            for b in range(sp["start"], sp["end"]):
                owner[b] = sp["ayah"]
        for (ws, we) in word_spans_list:
            w = _window(idx_for(ws, we), starts, ends)
            if not w:
                continue
            words.append(dict(a=owner.get(ws), s=ws, e=we, t0=w[0], t1=w[1]))

    # Fill any ayah that got no characters by interpolating from its neighbours,
    # so playback never has a dead window.
    _patch_gaps(ayat)

    sidecar = dict(meta or {})
    sidecar.update(
        dict(
            exact_alignment=exact,
            unplaced_characters=unplaced,
            char_count=len(chars),
            ayat=ayat,
            words=words,
        )
    )
    return sidecar


def _patch_gaps(ayat):
    """Give any ayah with no timing a zero-width window between its neighbours."""
    last = 0.0
    for i, a in enumerate(ayat):
        if a["t0"] is None:
            nxt = None
            for b in ayat[i + 1:]:
                if b["t0"] is not None:
                    nxt = b["t0"]
                    break
            a["t0"] = last
            a["t1"] = nxt if nxt is not None else last
        last = a["t1"]


def ayah_sidecar_from_durations(pairs):
    """
    Exact ayah timings for the local control, where each ayah is its own file.
    `pairs` is [(ayah_no, duration_seconds)].
    """
    ayat = []
    t = 0.0
    for num, dur in pairs:
        ayat.append(dict(a=num, t0=round(t, 3), t1=round(t + dur, 3)))
        t += dur
    return dict(exact_alignment=True, unplaced_characters=0, char_count=0,
                ayat=ayat, words=[])
