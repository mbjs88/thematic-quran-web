"""
Generate out/index.html -- the listening + sync harness.

Everything (including the timing sidecars) is inlined into the one HTML file so
it opens straight from disk with no server and no fetch(): only the <audio>
elements touch the filesystem.

What the page is for:
  * hear the variants back to back on the same section, position-preserved, so
    the comparison is about prosody and not about where you happened to be
  * watch the word-level highlight run off the timing sidecar, which is the
    other half of option C that has to be proved before committing to it
  * score blind -- labels hidden and order shuffled -- because knowing which
    render is "the new one" is worth about half a point of imagined quality
"""

import json
import os

from . import config, textsrc

TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Narration Sample</title>
<style>
  :root{
    --bg:#0e1a1b; --panel:#15262a; --panel2:#1b3034; --line:#24454b;
    --ink:#e8f1f1; --dim:#8fb0b3; --accent:#56A3A6; --hot:#ffd479;
    --good:#4ec9a0; --bad:#e06c6c;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);
    font:16px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Nunito,sans-serif;
    padding:24px 16px 80px}
  .wrap{max-width:900px;margin:0 auto}
  h1{font-size:22px;margin:0 0 4px}
  .sub{color:var(--dim);font-size:14px;margin-bottom:20px}
  .bar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;
    background:var(--panel);border:1px solid var(--line);border-radius:12px;
    padding:12px;margin-bottom:18px;position:sticky;top:0;z-index:5}
  select,button{background:var(--panel2);color:var(--ink);border:1px solid var(--line);
    border-radius:8px;padding:8px 12px;font:inherit;font-size:14px;cursor:pointer}
  button:hover{border-color:var(--accent)}
  button.on{background:var(--accent);color:#06211f;border-color:var(--accent);font-weight:700}
  .vgrid{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}
  .vbtn{flex:1 1 150px;text-align:left;padding:10px 12px;line-height:1.35}
  .vbtn small{display:block;color:var(--dim);font-size:11px;margin-top:3px}
  .vbtn.on small{color:#06403c}
  .panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;
    padding:16px;margin-bottom:16px}
  .meta{display:flex;gap:16px;flex-wrap:wrap;color:var(--dim);font-size:12px;
    margin-bottom:12px;font-variant-numeric:tabular-nums}
  .meta b{color:var(--ink);font-weight:600}
  .ok{color:var(--good)} .warn{color:var(--bad)}
  audio{width:100%;margin-bottom:14px}
  .body{font-size:18px;line-height:1.95}
  .ayah{display:block;padding:7px 10px;border-radius:8px;margin-bottom:4px;
    border-left:3px solid transparent;transition:background .15s,border-color .15s}
  .ayah.live{background:rgba(86,163,166,.13);border-left-color:var(--accent)}
  .anum{color:var(--accent);font-size:12px;font-weight:700;margin-right:8px;
    font-variant-numeric:tabular-nums}
  .w{border-radius:3px;padding:1px 0}
  .w.live{background:var(--hot);color:#2a1a00;font-weight:600}
  .w.seekable{cursor:pointer}
  .w.seekable:hover{background:rgba(255,212,121,.3)}
  .score{display:flex;gap:6px;align-items:center;margin-top:10px;flex-wrap:wrap}
  .score button{padding:5px 11px;font-size:13px}
  .note{color:var(--dim);font-size:12px;margin-top:10px;line-height:1.5}
  .missing{color:var(--dim);font-style:italic;padding:10px 0}
  table{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}
  th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line)}
  th{color:var(--dim);font-weight:600}
</style>
</head>
<body>
<div class="wrap">
  <h1>Narration sample &mdash; section-atomic vs per-ayah</h1>
  <div class="sub">Option C under test. Judge blind, then reveal. The reference
    case is Al-Baqarah 2:282&ndash;284: if dry legal prose holds your attention,
    the rest will.</div>

  <div class="bar">
    <select id="sec"></select>
    <button id="blind" class="on">Blind: on</button>
    <button id="words" class="on">Word highlight: on</button>
    <button id="reveal">Show scores</button>
    <span class="note" style="margin:0">Switching variant keeps your position.</span>
  </div>

  <div class="vgrid" id="vgrid"></div>

  <div class="panel">
    <div class="meta" id="meta"></div>
    <audio id="au" controls preload="metadata"></audio>
    <div class="body" id="body"></div>
    <div class="score" id="score"></div>
    <div class="note">Click any word to seek. Scores are kept in this browser only.</div>
  </div>

  <div class="panel" id="sheet" style="display:none">
    <b>Scores</b>
    <table><thead><tr><th>Section</th><th>Variant</th><th>Score</th></tr></thead>
    <tbody id="sheetbody"></tbody></table>
  </div>
</div>

<script>
const DATA = __DATA__;
const LS = "narrationSampleScores.v1";
let scores = {};
try { scores = JSON.parse(localStorage.getItem(LS) || "{}"); } catch (e) { scores = {}; }

let si = 0, vkey = null, blind = true, showWords = true;
let shuffleMap = {};

const el = id => document.getElementById(id);
const au = el("au");

function sec(){ return DATA.sections[si]; }

// Stable per-section shuffle so blind labels don't move around mid-session.
function order(s){
  if (shuffleMap[s.id]) return shuffleMap[s.id];
  const ks = s.variants.map(v => v.key);
  let seed = 0;
  for (const c of s.id) seed = (seed * 31 + c.charCodeAt(0)) % 99991;
  for (let i = ks.length - 1; i > 0; i--) {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    const j = seed % (i + 1);
    [ks[i], ks[j]] = [ks[j], ks[i]];
  }
  shuffleMap[s.id] = ks;
  return ks;
}

function initSections(){
  el("sec").innerHTML = DATA.sections.map((s, i) =>
    `<option value="${i}">${s.name} ${s.surah}:${s.start}-${s.end} — ${s.why}</option>`).join("");
  el("sec").onchange = e => { si = +e.target.value; vkey = null; renderAll(); };
}

function renderVariants(){
  const s = sec();
  const keys = blind ? order(s) : s.variants.map(v => v.key);
  if (!vkey || !s.variants.some(v => v.key === vkey)){
    // Default to a take that actually exists, so the page is usable before
    // any paid render has been done.
    vkey = keys.find(k => (s.variants.find(x => x.key === k) || {}).available) || keys[0];
  }
  el("vgrid").innerHTML = keys.map((k, i) => {
    const v = s.variants.find(x => x.key === k);
    const label = blind ? `Take ${String.fromCharCode(65 + i)}` : v.label;
    const note = blind ? (v.available ? "" : "not rendered yet")
                       : `${v.packaging} · ${v.text_source}${v.voice ? " · " + v.voice : ""}`;
    return `<button class="vbtn ${k === vkey ? "on" : ""}" data-k="${k}" ${v.available ? "" : "disabled style=opacity:.4"}>
      ${label}<small>${note}</small></button>`;
  }).join("");
  [...el("vgrid").querySelectorAll("button")].forEach(b => {
    b.onclick = () => { switchVariant(b.dataset.k); };
  });
}

function cur(){ return sec().variants.find(v => v.key === vkey); }

function switchVariant(k){
  const t = au.currentTime, playing = !au.paused;
  vkey = k;
  renderVariants(); renderMeta(); renderBody(); renderScore();
  loadAudio();
  // Keep the listening position so the comparison is like-for-like.
  const go = () => { try { au.currentTime = Math.min(t, au.duration || t); } catch (e) {}
                     if (playing) au.play().catch(() => {}); };
  if (au.readyState >= 1) go(); else au.addEventListener("loadedmetadata", go, { once: true });
}

function loadAudio(){
  const v = cur();
  au.src = v.available ? v.audio : "";
}

function renderMeta(){
  const v = cur(), s = sec();
  if (!v.available){ el("meta").innerHTML = `<span class="missing">Not rendered yet — run <b>build.py render</b>.</span>`; return; }
  const wpm = v.duration ? Math.round(v.words_total / (v.duration / 60)) : 0;
  const align = v.packaging === "section"
    ? (v.exact_alignment ? `<span class="ok">exact</span>`
        : `<span class="warn">approx (${v.unplaced_characters} unplaced)</span>`)
    : "ayah-level (file boundaries)";
  el("meta").innerHTML = [
    `<span>duration <b>${v.duration.toFixed(1)}s</b></span>`,
    `<span>rate <b>${wpm} wpm</b></span>`,
    `<span>ayat <b>${s.end - s.start + 1}</b></span>`,
    `<span>timing <b>${align}</b></span>`,
    blind ? "" : `<span>model <b>${v.model || "—"}</b></span>`,
  ].filter(Boolean).join("");
}

function renderBody(){
  const v = cur();
  if (!v.available){ el("body").innerHTML = ""; return; }
  const words = v.words || [];
  const byAyah = {};
  for (let i = 0; i < words.length; i++){
    (byAyah[words[i].a] = byAyah[words[i].a] || []).push(i);
  }
  el("body").innerHTML = v.spans.map(sp => {
    const idxs = byAyah[sp.ayah];
    let inner;
    if (showWords && idxs && idxs.length){
      inner = idxs.map(i => {
        const w = words[i];
        return `<span class="w seekable" data-w="${i}">${esc(v.body.slice(w.s, w.e))}</span>`;
      }).join(" ");
    } else {
      inner = esc(v.body.slice(sp.start, sp.end));
    }
    return `<span class="ayah" data-a="${sp.ayah}"><span class="anum">${sp.ayah}</span>${inner}</span>`;
  }).join("");
  [...el("body").querySelectorAll(".w")].forEach(n => {
    n.onclick = () => { au.currentTime = (cur().words[+n.dataset.w] || {}).t0 || 0; au.play().catch(() => {}); };
  });
}

function esc(s){ return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }

// ---- the highlighter: rAF, not timeupdate (which only fires ~4x/sec) -------
let liveW = -1, liveA = -1, lastT = -1, lastV = null;
function tick(){
  const v = cur();
  // Deliberately NOT gated on !au.paused: you judge a take by scrubbing it,
  // and a highlighter that only moves during playback goes stale the moment
  // you seek while paused -- or while the browser stalls fetching the seek.
  if (v && v.available){
    const t = au.currentTime;
    if (t === lastT && v === lastV){ requestAnimationFrame(tick); return; }
    lastT = t; lastV = v;
    const ws = v.words || [];
    if (showWords && ws.length){
      let i = bsearch(ws, t);
      if (i !== liveW){
        if (liveW >= 0) markW(liveW, false);
        if (i >= 0) markW(i, true);
        liveW = i;
      }
    }
    const a = ayahAt(v, t);
    if (a !== liveA){ markA(liveA, false); markA(a, true); liveA = a; }
  }
  requestAnimationFrame(tick);
}

function bsearch(ws, t){
  let lo = 0, hi = ws.length - 1, best = -1;
  while (lo <= hi){
    const m = (lo + hi) >> 1;
    if (ws[m].t0 <= t){ best = m; lo = m + 1; } else hi = m - 1;
  }
  if (best >= 0 && t > ws[best].t1 + 0.35) return -1;  // in a gap/pause
  return best;
}

function ayahAt(v, t){
  // Hold the last ayah through the gap between spans. Dropping to -1 in every
  // inter-ayah pause makes the highlight blink off several times a minute.
  let held = -1;
  for (const a of v.ayat){
    if (t >= a.t0 && t <= a.t1) return a.a;
    if (a.t0 <= t) held = a.a;
  }
  return held;
}

function markW(i, on){
  const n = el("body").querySelector(`.w[data-w="${i}"]`);
  if (n){ n.classList.toggle("live", on); if (on) keepVisible(n); }
}
function markA(a, on){
  const n = el("body").querySelector(`.ayah[data-a="${a}"]`);
  if (n){ n.classList.toggle("live", on); if (on && !showWords) keepVisible(n); }
}
function keepVisible(n){
  const r = n.getBoundingClientRect();
  if (r.top < 90 || r.bottom > innerHeight - 40) n.scrollIntoView({ block: "center", behavior: "smooth" });
}

// ---- scoring ---------------------------------------------------------------
function renderScore(){
  const s = sec(), v = cur();
  const k = s.id + "|" + v.key, got = scores[k];
  el("score").innerHTML = "<span class='note' style='margin:0'>Score this take:</span>" +
    [1, 2, 3, 4, 5].map(n => `<button data-n="${n}" class="${got === n ? "on" : ""}">${n}</button>`).join("") +
    (got ? ` <span class="note" style="margin:0">saved</span>` : "");
  [...el("score").querySelectorAll("button")].forEach(b => {
    b.onclick = () => { scores[k] = +b.dataset.n; localStorage.setItem(LS, JSON.stringify(scores)); renderScore(); renderSheet(); };
  });
}

function renderSheet(){
  const rows = [];
  for (const s of DATA.sections){
    for (const v of s.variants){
      const k = s.id + "|" + v.key;
      if (scores[k]) rows.push(`<tr><td>${s.surah}:${s.start}-${s.end}</td><td>${v.label}</td><td>${scores[k]}</td></tr>`);
    }
  }
  el("sheetbody").innerHTML = rows.join("") || `<tr><td colspan="3" class="note">No scores yet.</td></tr>`;
}

function renderAll(){ renderVariants(); renderMeta(); renderBody(); renderScore(); loadAudio(); liveW = -1; liveA = -1; }

el("blind").onclick = () => { blind = !blind; el("blind").classList.toggle("on", blind);
  el("blind").textContent = "Blind: " + (blind ? "on" : "off"); renderAll(); };
el("words").onclick = () => { showWords = !showWords; el("words").classList.toggle("on", showWords);
  el("words").textContent = "Word highlight: " + (showWords ? "on" : "off"); renderBody(); liveW = -1; };
el("reveal").onclick = () => { const p = el("sheet"); p.style.display = p.style.display === "none" ? "block" : "none"; renderSheet(); };

initSections(); renderAll(); renderSheet(); requestAnimationFrame(tick);
</script>
</body>
</html>
"""


def _relevant_variants():
    """Active provider's variants, plus any other that already has audio."""
    out = list(config.variants_for())
    keys = {v["key"] for v in out}
    for var in config.VARIANTS:
        if var["key"] in keys:
            continue
        for s in config.SAMPLE_SECTIONS:
            sid = config.section_id(s["surah"], s["start"], s["end"])
            if os.path.exists(os.path.join(config.OUT, sid, var["key"] + ".mp3")):
                out.append(var)
                break
    return out


def _load(path):
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def build_data():
    sections = []
    for s in config.SAMPLE_SECTIONS:
        sid = config.section_id(s["surah"], s["start"], s["end"])
        d = os.path.join(config.OUT, sid)
        variants = []
        for var in _relevant_variants():
            side = _load(os.path.join(d, var["key"] + ".json"))
            mp3 = os.path.join(d, var["key"] + ".mp3")
            available = bool(side) and os.path.exists(mp3)
            entry = dict(
                key=var["key"], label=var["label"], packaging=var["packaging"],
                text_source=var.get("text"), voice=var.get("voice"),
                available=available, audio="%s/%s.mp3" % (sid, var["key"]),
            )
            if available:
                entry.update(
                    duration=side.get("duration") or 0,
                    exact_alignment=side.get("exact_alignment"),
                    unplaced_characters=side.get("unplaced_characters", 0),
                    model=side.get("model"),
                    body=side.get("body", ""),
                    spans=side.get("spans", []),
                    ayat=side.get("ayat", []),
                    words=side.get("words", []),
                timing_provider=side.get("timing_provider"),
                timing_quality=side.get("timing_quality"),
                    words_total=len((side.get("body") or "").split()),
                )
            variants.append(entry)
        sections.append(dict(
            id=sid, surah=s["surah"], start=s["start"], end=s["end"],
            name=textsrc.surah_name(s["surah"]), why=s["why"], variants=variants,
        ))
    return dict(sections=sections)


def write():
    os.makedirs(config.OUT, exist_ok=True)
    html = TEMPLATE.replace("__DATA__", json.dumps(build_data(), ensure_ascii=False))
    path = os.path.join(config.OUT, "index.html")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html)
    return path
