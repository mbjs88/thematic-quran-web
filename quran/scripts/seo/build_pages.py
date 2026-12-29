"""
Give the thematic structure its own crawlable pages.

The reader is a single-page app whose deep links are hash fragments
(#s=2&v=255). Google discards everything after the '#', so a site holding 114
surahs, 1,110 thematic sections and 141 themes offered search engines exactly
one URL to index. This writes real pages -- one per surah, one per theme --
that exist as HTML before any JavaScript runs.

    cd quran/scripts
    python3 -m seo.build_pages          # writes quran/surah/, quran/theme/, sitemap.xml
    python3 -m seo.build_pages --check  # report only, write nothing

WHAT GOES ON A PAGE, AND WHY
----------------------------
Not the translation. Every Qur'an site on the web carries the same English
text, so a page that reproduces it is both the least distinguishable thing we
could publish and a heavier use of a licensed translation than the reader
makes. What is ours is the editorial layer: where one theme ends and the next
begins, what each section is about, and the overview essays drawn from the
classical commentaries. That is the content with nothing to compete with, so
that is what these pages lead with. Each section shows its opening ayah --
enough to place the reader -- and links into the app for the passage itself.

Every page is self-contained: no build step, no framework, no client-side
fetch. A crawler gets the whole text in the first response, which is the
entire point.
"""

import argparse
import html
import json
import os
import re
import sys
from collections import defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA = os.path.join(ROOT, "data")
SITE = "https://thematicquran.com"          # the apex; www 301s elsewhere
OUT_SURAH = os.path.join(ROOT, "surah")
OUT_THEME = os.path.join(ROOT, "theme")

E = lambda s: html.escape(str(s or ""), quote=True)


def ordinal(n):
    """1st, 2nd, 3rd, 4th -- and 11th, 12th, 13th, which a bare %10 gets wrong."""
    n = int(n)
    if 11 <= (n % 100) <= 13:
        return "%dth" % n
    return "%d%s" % (n, {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def slug(s):
    s = re.sub(r"['\u2019]", "", str(s).lower())
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


# ------------------------------------------------------------------ loading

def load():
    with open(os.path.join(DATA, "quran_data.json"), encoding="utf-8") as fh:
        rows = json.load(fh)
    with open(os.path.join(DATA, "theme_breaks.json"), encoding="utf-8") as fh:
        breaks = json.load(fh)
    with open(os.path.join(DATA, "surah_metadata.json"), encoding="utf-8") as fh:
        meta = json.load(fh)["surahs"]
    with open(os.path.join(DATA, "thematic_labels", "taxonomy.json"), encoding="utf-8") as fh:
        tax = json.load(fh)
    with open(os.path.join(DATA, "thematic_labels", "assignments.json"), encoding="utf-8") as fh:
        assign = json.load(fh)

    ayat = defaultdict(dict)
    names = {}
    for r in rows:
        s = int(r["surah_no"])
        ayat[s][int(r["ayah_no_surah"])] = r
        names.setdefault(s, (r["surah_name_roman"], r["surah_name_en"], r["surah_name_ar"]))

    overviews = {}
    odir = os.path.join(DATA, "tafsir_overview")
    for fn in sorted(os.listdir(odir)) if os.path.isdir(odir) else []:
        # _progress.json is the pipeline's own bookkeeping, not a surah.
        if fn.endswith(".json") and not fn.startswith("_"):
            with open(os.path.join(odir, fn), encoding="utf-8") as fh:
                o = json.load(fh)
            overviews[int(o["surah"])] = o.get("sections") or {}
    return ayat, names, breaks, meta, tax, assign, overviews


def sections_for(surah, ayat, breaks):
    """
    Section ranges for a surah.

    theme_breaks lists the FIRST ayah of each section, so a section runs to the
    ayah before the next break. Breaks at or past the surah's length are
    dropped, 1 is always a start, and duplicates are removed -- the same rules
    the reader applies, so the pages and the app never disagree on where a
    section begins.
    """
    last = max(ayat[surah])
    pts = sorted({1} | {b for b in breaks.get(str(surah), []) if 1 < b <= last})
    return [(pts[i], (pts[i + 1] - 1) if i + 1 < len(pts) else last)
            for i in range(len(pts))]


# ------------------------------------------------------------------- layout

CSS = """
:root{--bg:#12101C;--ink:#F3E4CE;--accent:#56A3A6;--dim:rgba(243,228,206,.62);
--line:rgba(243,228,206,.14);--card:rgba(255,255,255,.035)}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.65 Nunito,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.wrap{max-width:52rem;margin:0 auto;padding:1.5rem 1.25rem 5rem}
header.top{border-bottom:1px solid var(--line);margin-bottom:2rem;padding-bottom:1rem}
.brand{font-family:Forum,Georgia,serif;font-size:1.3rem;letter-spacing:.18em;
text-transform:uppercase;color:#fff}
nav.crumbs{font-size:.82rem;color:var(--dim);margin-top:.5rem}
nav.crumbs a{color:var(--dim)}
h1{font-family:Forum,Georgia,serif;font-weight:400;font-size:2.3rem;line-height:1.2;
margin:.3em 0 .3em}
h2{font-family:Forum,Georgia,serif;font-weight:400;font-size:1.45rem;margin:2.2rem 0 .6rem}
h3{font-size:1.05rem;margin:0 0 .35rem;color:#fff}
.lede{font-size:1.1rem;color:var(--dim);margin:0 0 1.5rem}
.facts{display:flex;flex-wrap:wrap;gap:.45rem;margin:0 0 2rem;padding:0;list-style:none}
.facts li{background:var(--card);border:1px solid var(--line);border-radius:999px;
padding:.25rem .8rem;font-size:.82rem;color:var(--dim)}
.sec{border:1px solid var(--line);border-radius:.7rem;background:var(--card);
padding:1rem 1.1rem;margin:0 0 .85rem}
.rng{font-size:.78rem;letter-spacing:.08em;text-transform:uppercase;color:var(--accent)}
.ar{font-size:1.35rem;line-height:2.1;direction:rtl;text-align:right;margin:.6rem 0 .3rem;
font-family:"Scheherazade New",serif}
.en{color:var(--dim);margin:0 0 .5rem}
.tags{display:flex;flex-wrap:wrap;gap:.3rem;margin:.55rem 0 0;padding:0;list-style:none}
.tags li a{font-size:.76rem;border:1px solid var(--line);border-radius:999px;
padding:.15rem .6rem;color:var(--dim);display:inline-block}
.tags li a:hover{color:var(--ink);border-color:var(--accent);text-decoration:none}
.essay{margin:.7rem 0 0;color:var(--dim)}.essay p{margin:.5rem 0}
.cta{display:inline-block;margin:.6rem 0 0;font-size:.85rem}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(14rem,1fr));gap:.6rem;
padding:0;list-style:none;margin:0}
.grid a{display:block;border:1px solid var(--line);border-radius:.6rem;padding:.6rem .8rem;
background:var(--card);color:var(--ink)}
.grid a:hover{border-color:var(--accent);text-decoration:none}
.grid small{display:block;color:var(--dim);font-size:.78rem}
.plist{list-style:none;padding:0;margin:.4rem 0 0}
.plist li{border-bottom:1px solid var(--line);padding:.5rem 0;color:var(--dim);font-size:.94rem}
.plist li:last-child{border-bottom:0}
.plist strong{color:var(--ink);font-weight:600}
.plist a{font-variant-numeric:tabular-nums;margin-right:.5rem;white-space:nowrap}
.pager{display:flex;justify-content:space-between;gap:1rem;margin-top:3rem;
border-top:1px solid var(--line);padding-top:1rem;font-size:.9rem}
footer{margin-top:3rem;border-top:1px solid var(--line);padding-top:1rem;
font-size:.82rem;color:var(--dim)}
@media(max-width:600px){h1{font-size:1.8rem}.wrap{padding:1.25rem 1rem 4rem}}
"""


def page(title, desc, canonical, body, ld, extra_head=""):
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{E(title)}</title>
<meta name="description" content="{E(desc)}">
<link rel="canonical" href="{E(canonical)}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="Thematic Qur'an">
<meta property="og:title" content="{E(title)}">
<meta property="og:description" content="{E(desc)}">
<meta property="og:url" content="{E(canonical)}">
<meta property="og:image" content="{SITE}/assets/og-social-card-v3.png">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{E(title)}">
<meta name="twitter:description" content="{E(desc)}">
<meta name="twitter:image" content="{SITE}/assets/og-social-card-v3.png">
<link rel="icon" type="image/x-icon" href="/assets/favicon.ico">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Forum&family=Nunito:wght@400;600&family=Scheherazade+New&display=swap">
<style>{CSS}</style>
<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False, separators=(',', ':'))}</script>
{extra_head}</head>
<body>
<div class="wrap">
{body}
<footer>
<p><a href="/">Thematic Qur'an</a> &middot; <a href="/surah/">All 114 surahs</a>
&middot; <a href="/theme/">All themes</a></p>
<p>English translation: M.A.S. Abdel Haleem, <em>The Qur'an</em> (Oxford World's
Classics). Recitation: Mishary Al-Afasy. Thematic divisions and section
summaries are our own editorial work.</p>
</footer>
</div>
</body>
</html>
"""


def crumbs(*pairs):
    out = []
    for i, (label, href) in enumerate(pairs):
        out.append(f'<a href="{E(href)}">{E(label)}</a>' if href else E(label))
    return '<nav class="crumbs">' + " &rsaquo; ".join(out) + "</nav>"


def breadcrumb_ld(*pairs):
    return {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i + 1, "name": n,
         **({"item": SITE + h} if h else {})}
        for i, (n, h) in enumerate(pairs)]}


def head_block(title_html, crumb_html):
    return ('<header class="top"><p class="brand">'
            '<a href="/" style="color:inherit">Thematic Qur\'an</a></p>'
            + crumb_html + "</header>" + title_html)


def strip_tags(s, limit=None):
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()
    return (t[:limit].rsplit(" ", 1)[0] + "\u2026") if limit and len(t) > limit else t


# -------------------------------------------------------------- surah pages

def surah_slug(n, roman):
    return "%03d-%s" % (n, slug(roman))


def theme_label(tax):
    return {l["id"]: l for l in tax["labels"]}


def build_surah(n, ayat, names, breaks, meta, assign, overviews, labels, slugs):
    roman, english, arabic = names[n]
    secs = sections_for(n, ayat, breaks)
    md = meta.get(str(n), {})
    kind = "Meccan" if md.get("type") == "makki" else "Madinan"
    ov = overviews.get(n, {})
    last = max(ayat[n])

    title = f"Surah {roman} ({english}) \u2014 thematic structure, section by section"
    desc = (f"Surah {roman}, the {ordinal(n)} "
            f"chapter of the Qur'an, {last} verses, read as {len(secs)} connected "
            f"passages rather than verse by verse. {kind} revelation. "
            "Each section summarised, with Arabic and English.")
    canonical = f"{SITE}/surah/{slugs[n]}/"

    body = [head_block(
        f"<h1>Surah {E(roman)} <span style='color:var(--dim)'>({E(english)})</span></h1>",
        crumbs(("Home", "/"), ("Surahs", "/surah/"), (roman, None)))]
    body.append(f'<p class="lede">{E(arabic)} &middot; chapter {n} of 114, '
                f'{last} verses, read here as {len(secs)} thematic sections.</p>')
    body.append('<ul class="facts">'
                + f"<li>{kind} revelation</li>"
                + (f"<li>revealed {ordinal(md['revelationOrder'])} of 114</li>" if md.get("revelationOrder") else "")
                + f"<li>{last} verses</li><li>{len(secs)} thematic sections</li>"
                + (f"<li>{sum(1 for v in ov.values() if v.get('essay_html'))} commentary overviews</li>" if ov else "")
                + "</ul>")
    body.append(f'<p><a class="cta" href="/#s={n}&v=1">&#9658; Listen to Surah {E(roman)} '
                "with Arabic recitation and English translation</a></p>")
    body.append("<h2>How this surah divides</h2>")

    used = set()
    for start, end in secs:
        key = f"{n}:{start}"
        a = ayat[n].get(start, {})
        o = ov.get(key) or {}
        tags = (assign.get(key) or {}).get("labels") or []
        used.update(tags)
        rng = f"{n}:{start}" if start == end else f"{n}:{start}\u2013{end}"
        body.append('<section class="sec">')
        body.append(f'<p class="rng">{E(rng)}</p>')
        if o.get("title"):
            body.append(f"<h3>{E(o['title'])}</h3>")
        if a.get("ayah_ar"):
            body.append(f'<p class="ar">{E(a["ayah_ar"])}</p>')
        if a.get("ayah_en"):
            body.append(f'<p class="en">{E(a["ayah_en"])}</p>')
        if o.get("in_short"):
            body.append(f"<p>{E(o['in_short'])}</p>")
        if tags:
            body.append('<ul class="tags">' + "".join(
                f'<li><a href="/theme/{E(t)}/">{E(labels.get(t, {}).get("displayName", {}).get("en", t))}</a></li>'
                for t in tags if t in labels) + "</ul>")
        body.append(f'<p><a class="cta" href="/#s={n}&v={start}">Listen to this passage</a></p>')
        body.append("</section>")

    if used:
        body.append("<h2>Themes running through this surah</h2>")
        body.append('<ul class="grid">' + "".join(
            f'<li><a href="/theme/{E(t)}/">{E(labels[t]["displayName"]["en"])}'
            f'<small>{E(strip_tags(labels[t].get("definition"), 70))}</small></a></li>'
            for t in sorted(used) if t in labels) + "</ul>")

    prev_l = (f'<a href="/surah/{slugs[n-1]}/">&larr; {E(names[n-1][0])}</a>' if n > 1 else "<span></span>")
    next_l = (f'<a href="/surah/{slugs[n+1]}/">{E(names[n+1][0])} &rarr;</a>' if n < 114 else "<span></span>")
    body.append(f'<div class="pager">{prev_l}{next_l}</div>')

    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "Article", "headline": title, "description": desc,
         "mainEntityOfPage": canonical, "inLanguage": "en",
         "about": {"@type": "Book", "name": f"Qur'an, Surah {roman}"},
         "isPartOf": {"@type": "WebSite", "name": "Thematic Qur'an", "url": SITE + "/"},
         "publisher": {"@type": "Organization", "name": "The Thematic Quran Project",
                       "url": SITE + "/"}},
        breadcrumb_ld(("Home", "/"), ("Surahs", "/surah/"), (roman, f"/surah/{slugs[n]}/"))]}
    return page(title, desc, canonical, "\n".join(body), ld)


# -------------------------------------------------------------- theme pages

def build_theme(lab, assign, ayat, names, breaks, overviews, slugs):
    tid = lab["id"]
    name = lab["displayName"]["en"] or tid.replace("-", " ").title()
    canonical = f"{SITE}/theme/{tid}/"

    hits = []
    for key, rec in assign.items():
        if tid in (rec.get("labels") or []):
            s, a = (int(x) for x in key.split(":"))
            hits.append((s, a, rec))
    hits.sort()

    by_surah = defaultdict(list)
    for s, a, rec in hits:
        by_surah[s].append((a, rec))

    title = f"{name} in the Qur'an \u2014 {len(hits)} passages across {len(by_surah)} surahs"
    desc = (strip_tags(lab.get("definition"), 150)
            or f"Every passage of the Qur'an dealing with {name.lower()}.")
    desc = f"{desc} {len(hits)} passages across {len(by_surah)} surahs, each as a whole thought rather than a single verse."

    body = [head_block(f"<h1>{E(name)} in the Qur'an</h1>",
                       crumbs(("Home", "/"), ("Themes", "/theme/"), (name, None)))]
    if lab.get("definition"):
        body.append(f'<p class="lede">{E(lab["definition"])}</p>')
    body.append('<ul class="facts">'
                + f"<li>{len(hits)} passages</li><li>{len(by_surah)} surahs</li>"
                + (f"<li>{E(lab['facet'].replace('-', ' '))}</li>" if lab.get("facet") else "")
                + "</ul>")
    al = [x for x in (lab.get("aliases") or []) if x]
    if al:
        body.append("<p>Also searched for as " + ", ".join(f"<em>{E(x)}</em>" for x in al[:12]) + ".</p>")

    body.append("<h2>Where it appears</h2>")
    for s in sorted(by_surah):
        roman, english, _ = names[s]
        secs = {st: en for st, en in sections_for(s, ayat, breaks)}
        ov = overviews.get(s, {})
        body.append(f'<h3 style="margin-top:1.6rem"><a href="/surah/{slugs[s]}/">'
                    f"{s}. {E(roman)}</a> <span style='color:var(--dim);font-weight:400'>({E(english)})</span></h3>")
        # One compact line per passage. A theme like mercy runs to 291 of
        # them, so full cards made a quarter-megabyte page -- past the point
        # where Google indexes the whole thing, and a wall to read. The
        # assignment `notes` stay out of it entirely: they are the labeller's
        # own reasoning ("Ar-Rahman / Ar-Rahim -> mercy"), written to justify a
        # tag, not prose for a reader.
        body.append('<ul class="plist">')
        for a, rec in by_surah[s]:
            end = secs.get(a, a)
            o = ov.get(f"{s}:{a}") or {}
            rng = f"{s}:{a}" if a == end else f"{s}:{a}\u2013{end}"
            row = ayat[s].get(a, {})
            gloss = o.get("in_short") or row.get("ayah_en") or ""
            body.append(
                f'<li><a href="/#s={s}&v={a}">{E(rng)}</a> '
                + (f"<strong>{E(o['title'])}</strong> &mdash; " if o.get("title") else "")
                + E(strip_tags(gloss, 190)) + "</li>")
        body.append("</ul>")

    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "CollectionPage", "name": title, "description": desc,
         "mainEntityOfPage": canonical, "inLanguage": "en",
         "isPartOf": {"@type": "WebSite", "name": "Thematic Qur'an", "url": SITE + "/"}},
        breadcrumb_ld(("Home", "/"), ("Themes", "/theme/"), (name, f"/theme/{tid}/"))]}
    return page(title, desc, canonical, "\n".join(body), ld)


# ------------------------------------------------------------ index + sitemap

def build_surah_index(names, ayat, breaks, slugs):
    title = "All 114 surahs of the Qur'an, by thematic structure"
    desc = ("Every surah of the Qur'an broken into its connected passages \u2014 "
            "1,110 thematic sections in all, each summarised, with Arabic "
            "recitation and English translation.")
    rows = []
    for n in range(1, 115):
        roman, english, _ = names[n]
        k = len(sections_for(n, ayat, breaks))
        rows.append(f'<li><a href="/surah/{slugs[n]}/">{n}. {E(roman)}'
                    f"<small>{E(english)} &middot; {k} sections</small></a></li>")
    body = [head_block(f"<h1>{E(title)}</h1>", crumbs(("Home", "/"), ("Surahs", None))),
            f'<p class="lede">{E(desc)}</p>', '<ul class="grid">' + "".join(rows) + "</ul>"]
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "CollectionPage", "name": title, "description": desc,
         "mainEntityOfPage": f"{SITE}/surah/"},
        breadcrumb_ld(("Home", "/"), ("Surahs", "/surah/"))]}
    return page(title, desc, f"{SITE}/surah/", "\n".join(body), ld)


def build_theme_index(labels, assign):
    counts = defaultdict(int)
    for rec in assign.values():
        for t in (rec.get("labels") or []):
            counts[t] += 1
    by_facet = defaultdict(list)
    for tid, lab in labels.items():
        if counts.get(tid):
            by_facet[lab.get("facet") or "other"].append((lab["displayName"]["en"] or tid, tid))

    title = "Every theme in the Qur'an \u2014 browse all 141"
    desc = ("Mercy, patience, the Day of Judgement, the prophets, prayer and more. "
            "Each theme gathers every passage of the Qur'an that deals with it, "
            "read as whole thoughts rather than isolated verses.")
    # A filter box, not decoration: 141 themes is more than anyone scans, and
    # the homepage's SearchAction names this page with ?q=, so the page has to
    # honour that parameter or the structured data is a false claim.
    body = [head_block(f"<h1>Browse the Qur'an by theme</h1>",
                       crumbs(("Home", "/"), ("Themes", None))),
            f'<p class="lede">{E(desc)}</p>',
            '<input id="tq-filter" type="search" autocomplete="off" '
            'placeholder="Filter themes \u2014 mercy, patience, Moses\u2026" '
            'aria-label="Filter themes" '
            'style="width:100%;padding:.7rem 1rem;margin:0 0 1.5rem;border-radius:.6rem;'
            'background:var(--card);border:1px solid var(--line);color:var(--ink);'
            'font:inherit">',
            '<p id="tq-none" style="display:none;color:var(--dim)">No theme matches that. '
            '<a href="/theme/">Show all</a></p>']
    for facet in sorted(by_facet):
        body.append(f"<h2>{E(facet.replace('-', ' ').title())}</h2>")
        body.append('<ul class="grid">' + "".join(
            f'<li><a href="/theme/{E(tid)}/">{E(nm)}'
            f"<small>{counts[tid]} passages</small></a></li>"
            for nm, tid in sorted(by_facet[facet])) + "</ul>")
    body.append("""
<script>
(function () {
  var box = document.getElementById('tq-filter');
  var none = document.getElementById('tq-none');
  var items = [].slice.call(document.querySelectorAll('.grid > li'));
  var heads = [].slice.call(document.querySelectorAll('h2'));
  items.forEach(function (li) { li.dataset.t = li.textContent.toLowerCase(); });

  function apply(q) {
    q = (q || '').trim().toLowerCase();
    var hits = 0;
    items.forEach(function (li) {
      var on = !q || li.dataset.t.indexOf(q) > -1;
      li.style.display = on ? '' : 'none';
      if (on) hits++;
    });
    // Hide a facet heading whose themes have all been filtered out.
    heads.forEach(function (h) {
      var ul = h.nextElementSibling;
      var any = ul && [].slice.call(ul.children).some(function (li) {
        return li.style.display !== 'none';
      });
      h.style.display = any ? '' : 'none';
      if (ul) ul.style.display = any ? '' : 'none';
    });
    none.style.display = hits ? 'none' : '';
  }

  var q = new URLSearchParams(location.search).get('q');
  if (q) { box.value = q; apply(q); }
  box.addEventListener('input', function () { apply(box.value); });
})();
</script>""")

    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "CollectionPage", "name": title, "description": desc,
         "mainEntityOfPage": f"{SITE}/theme/"},
        breadcrumb_ld(("Home", "/"), ("Themes", "/theme/"))]}
    return page(title, desc, f"{SITE}/theme/", "\n".join(body), ld)


def write_sitemap(urls):
    today = "2026-12-29"
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, pri in urls:
        out.append("  <url><loc>%s</loc><lastmod>%s</lastmod>"
                   "<changefreq>monthly</changefreq><priority>%s</priority></url>"
                   % (loc, today, pri))
    out.append("</urlset>")
    with open(os.path.join(ROOT, "sitemap.xml"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    return len(urls)


def write(path, text, check):
    if check:
        return len(text)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return len(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--check", action="store_true", help="report only, write nothing")
    a = ap.parse_args(argv)

    ayat, names, breaks, meta, tax, assign, overviews = load()
    labels = theme_label(tax)
    slugs = {n: surah_slug(n, names[n][0]) for n in range(1, 115)}

    urls = [(SITE + "/", "1.0"), (SITE + "/surah/", "0.9"), (SITE + "/theme/", "0.9")]
    total = 0

    for n in range(1, 115):
        h = build_surah(n, ayat, names, breaks, meta, assign, overviews, labels, slugs)
        total += write(os.path.join(OUT_SURAH, slugs[n], "index.html"), h, a.check)
        urls.append((f"{SITE}/surah/{slugs[n]}/", "0.8"))

    live = 0
    for tid, lab in sorted(labels.items()):
        if not any(tid in (r.get("labels") or []) for r in assign.values()):
            continue                      # a theme with no passages is an empty page
        h = build_theme(lab, assign, ayat, names, breaks, overviews, slugs)
        total += write(os.path.join(OUT_THEME, tid, "index.html"), h, a.check)
        urls.append((f"{SITE}/theme/{tid}/", "0.7"))
        live += 1

    total += write(os.path.join(OUT_SURAH, "index.html"),
                   build_surah_index(names, ayat, breaks, slugs), a.check)
    total += write(os.path.join(OUT_THEME, "index.html"),
                   build_theme_index(labels, assign), a.check)

    if not a.check:
        write_sitemap(urls)

    print("  surah pages   : 114")
    print("  theme pages   : %d (of %d labels; the rest have no passages yet)"
          % (live, len(labels)))
    print("  index pages   : 2")
    print("  sitemap URLs  : %d" % len(urls))
    print("  total HTML    : %.1f MB%s" % (total / 1e6, "  (nothing written)" if a.check else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
