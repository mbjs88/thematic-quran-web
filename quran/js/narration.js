/* js/narration.js
 *
 * The English narration: one render per thematic section, read from the
 * M.A.S. Abdel Haleem translation, with word-level timings.
 *
 * This replaces ONLY the translation leg of a session. The site's model is
 * "hear the whole section in Arabic, then hear it in English", and that is
 * left alone: the Arabic recitation is still per ayah from the chosen
 * reciter, and the English that follows is one file for the section instead
 * of one file per verse. The queue, the two gapless players, the speed
 * controls, the wake lock and the error handling are all the site's own --
 * a narration part is just another item in playQueue with its own type.
 *
 * What this file adds on top of that is the highlight: which word is being
 * spoken, lit as it is spoken. The timings come from the sidecar the render
 * was aligned against, never from the DOM, so the words on screen and the
 * words in the audio are the same list.
 *
 * Three facts about the data shape the code:
 *
 *   1. A long section's audio is in parts, cut where the passage changes
 *      subject. Each word carries `p`, the part it falls in, and `t`, the
 *      time within THAT part's own file. Part-local and not section-relative
 *      on purpose: an mp3 cut losslessly keeps the original's gapless-trim
 *      header, so a part's audio starts about 0.15 s later than arithmetic on
 *      the section's clock would say, and every word would light up late.
 *      An unsplit section is the same shape with one part, so there is one
 *      code path and nothing here asks which kind it is holding.
 *   2. Word char offsets index the section's whole body, so a split section
 *      still renders as one continuous passage.
 *   3. All 114 surahs' timings come to 7.8 MB, so they are fetched per surah.
 *      index.json carries only what exists and how long it runs.
 */
(function () {
    'use strict';

    var HALEEM = 'en-haleem';

    /* The whole bundle -- index, per-surah timings and audio -- lives in one
       place, and the first of these that answers is that place.
       data/audio/ is gitignored because the audio belongs in R2, so on a
       deployed site only the first of these exists; on a development
       checkout only the second does. Resolving them together rather than
       separately is what keeps the timings and the audio they describe from
       ever coming from different builds. */
    var ORIGINS = ['https://audio.thematicquran.com/narration/',
                   'data/audio/narration/'];

    var IDX = null;                // index.json, or false once it has failed
    var TIM = {};                  // surah -> timings, or false
    var base = null;               // the origin that answered
    var reachable = null;          // null unknown, true/false once probed
    var cur = null;                // { surah, sec, part } while narrating
    var lastWord = -1, lastAyah = -1;

    function el(id) { return document.getElementById(id); }
    function esc(s) {
        return String(s).replace(/[&<>"]/g, function (c) {
            return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c];
        });
    }

    /* The translation the reader has chosen. A missing selector means the
       default, and the default is Haleem. */
    function chosen() {
        var s = el('languageSelect');
        return s ? s.value : HALEEM;
    }
    function wanted() { return chosen() === HALEEM; }

    /* ------------------------------------------------------------- loading */

    function json(url) {
        return fetch(url).then(function (r) {
            if (!r.ok) throw new Error(r.status);
            return r.json();
        });
    }

    /* Find the index, and with it the origin the rest of the bundle comes
       from. Tried in order and settled once: the audio, the timings and the
       index must all come from whichever answered, or the site could play one
       build's audio against another build's word times. */
    function manifest() {
        if (IDX !== null) return Promise.resolve(IDX);
        var at = 0;
        IDX = (function next() {
            if (at >= ORIGINS.length) { IDX = false; return Promise.resolve(false); }
            var origin = ORIGINS[at++];
            return json(origin + 'index.json').then(function (j) {
                base = origin;
                IDX = j;
                return j;
            }, next);
        })();
        return IDX;
    }

    function timings(surah) {
        var k = String(surah);
        if (TIM[k] !== undefined) return Promise.resolve(TIM[k]);
        if (!base) return Promise.resolve(false);
        return json(base + 'timings/' + ('00' + surah).slice(-3) + '.json')
            .then(function (j) {
                j.sections.forEach(prepare);
                TIM[k] = j;
                return j;
            })
            .catch(function () { TIM[k] = false; return false; });
    }

    /* Word index ranges per part, and the section-level offset of each part,
       worked out once so the highlighter can binary-search inside one part. */
    function prepare(sec) {
        sec.span = [];
        sec.words.forEach(function (w, i) {
            var s = sec.span[w.p];
            if (s) s[1] = i; else sec.span[w.p] = [i, i];
        });
        return sec;
    }

    function sections(surah) {
        var d = (IDX && IDX.surahs) ? IDX.surahs[String(surah)] : null;
        return d || null;
    }

    function listed(surah, start, end) {
        var all = sections(surah);
        if (!all) return null;
        for (var i = 0; i < all.length; i++) {
            if (all[i].start === start && (end == null || all[i].end === end)) return all[i];
            if (end == null && start >= all[i].start && start <= all[i].end) return all[i];
        }
        return null;
    }

    function timed(surah, start) {
        var t = TIM[String(surah)];
        if (!t) return null;
        for (var i = 0; i < t.sections.length; i++) {
            if (t.sections[i].start === start) return t.sections[i];
        }
        return null;
    }

    /* The index answering is not proof the audio did. An upload that put the
       index and the timings up and stopped would otherwise leave a reader
       with a translation leg of silence, so one HEAD on one mp3 settles it;
       failing that, narration stays off and the per-ayah audio plays. */
    function probe() {
        if (reachable !== null) return Promise.resolve(reachable);
        return manifest().then(function (j) {
            if (!j) return (reachable = false);
            var any = null;
            for (var k in j.surahs) { any = j.surahs[k][0]; break; }
            if (!any) return (reachable = false);
            return head(base + any.files[0].file).then(function (ok) {
                return (reachable = ok);
            });
        });
    }

    function head(url) {
        return fetch(url, { method: 'HEAD' })
            .then(function (r) { return r.ok; })
            .catch(function () { return false; });
    }

    /* --------------------------------------------------------- the queue */

    /* The items that replace a section's per-ayah translation audio, or null
       when this section should play the site's own way. */
    function queueFor(surah, start, end) {
        if (!wanted() || reachable === false) return null;
        var sec = listed(surah, start, end);
        if (!sec || !timed(surah, sec.start)) return null;
        return sec.files.map(function (f, k) {
            return {
                url: base + f.file, verse: sec.start, type: 'narration',
                surah: surah, start: sec.start, part: k, dur: f.dur
            };
        });
    }

    /* -------------------------------------------------------- the words */

    /* Rebuild each narrated ayah's English as word spans carrying their own
       part and time, keeping the site's own verse-number badge. The words
       come from the sidecar's own `body` -- the string the timings were
       measured against -- and never from the text already on the page. */
    function decorate(surah) {
        var t = TIM[String(surah)];
        // Word spans with no audio behind them would highlight nothing and
        // seek nowhere, so a reader whose audio did not load keeps plain
        // paragraphs rather than dead ones.
        if (!t || reachable === false) return;
        t.sections.forEach(function (sec) {
            var card = el('section-' + surah + '-' + sec.start);
            if (!card || card.dataset.narrated === '1') return;

            var byAyah = {};
            sec.words.forEach(function (w, i) {
                (byAyah[w.a] || (byAyah[w.a] = [])).push(i);
            });

            for (var n = sec.start; n <= sec.end; n++) {
                var span = el('ayah-en-' + surah + '-' + n);
                if (!span) continue;
                var badge = span.querySelector('.align-super');
                var ws = byAyah[n];
                if (!ws || !ws.length) continue;
                var html = badge ? badge.outerHTML + ' ' : '';
                ws.forEach(function (i) {
                    var w = sec.words[i];
                    html += '<span class="nw" data-sec="' + sec.start +
                        '" data-w="' + i + '">' +
                        esc(sec.body.slice(w.s, w.e)) + '</span> ';
                });
                span.innerHTML = html;
            }

            var li = listed(surah, sec.start, sec.end);
            if (li && li.dropped && li.dropped.length) note(card, li);

            card.dataset.narrated = '1';
        });
    }

    /* Two sections out of 1110 have a bracketed interpolation the narrator
       skipped. Saying so is better than letting a reader follow a highlight
       over words that are not in the recording. */
    function note(card, li) {
        var w = document.createElement('div');
        w.className = 'narr-note';
        w.innerHTML = '<b>Not in the recording:</b> ' +
            li.dropped.map(function (x) { return '“' + esc(x) + '”'; }).join(', ') +
            '. The text is correct; the narration passes over it.';
        var ar = card.querySelector('[dir="rtl"]');
        card.insertBefore(w, ar || card.firstChild);
    }

    function clearWords() {
        var lit = document.querySelectorAll('.nw.lit');
        for (var i = 0; i < lit.length; i++) lit[i].classList.remove('lit');
    }

    /* ---------------------------------------------------- the highlight */

    /* Which word of the current part is being spoken. Binary search inside
       the part's own word range, because `t` is that part's clock. */
    function wordAt(sec, part, t) {
        var r = sec.span[part];
        if (!r) return -1;
        var lo = r[0], hi = r[1], found = -1;
        while (lo <= hi) {
            var mid = (lo + hi) >> 1;
            if (sec.words[mid].t <= t) { found = mid; lo = mid + 1; } else hi = mid - 1;
        }
        return found;
    }

    function tick() {
        applyPending();
        var item = window.narrationItem && window.narrationItem();
        var player = window.narrationPlayer && window.narrationPlayer();
        if (!item || item.type !== 'narration' || !player) {
            if (cur) { cur = null; lastWord = lastAyah = -1; clearWords(); }
            return;
        }
        var sec = timed(item.surah, item.start);
        if (!sec) return;
        if (!cur || cur.sec !== sec || cur.part !== item.part) {
            cur = { surah: item.surah, sec: sec, part: item.part };
            clearWords();          // the part before it left one lit
            lastWord = -1;
        }

        var wi = wordAt(sec, item.part, player.currentTime);
        if (wi === lastWord) return;

        if (lastWord >= 0) {
            var prev = document.querySelector('.nw[data-sec="' + sec.start +
                '"][data-w="' + lastWord + '"]');
            if (prev) prev.classList.remove('lit');
        }
        var node = wi >= 0 ? document.querySelector('.nw[data-sec="' + sec.start +
            '"][data-w="' + wi + '"]') : null;
        if (node) {
            node.classList.add('lit');
            if (!player.paused) keepInView(node);
        }
        lastWord = wi;

        // The reading tracker and the site's own verse cues listen for this.
        // One narration file spans the whole section, so without it the
        // player bar would sit on the verse the session started at while the
        // highlight walked away from it.
        var a = wi >= 0 ? sec.words[wi].a : -1;
        if (a !== lastAyah) {
            lastAyah = a;
            if (a > 0) {
                document.dispatchEvent(new CustomEvent('verse-changed', {
                    detail: { surah: item.surah, verse: a, type: 'translation' }
                }));
                var bar = el('playerVerse');
                if (bar) {
                    var name = (typeof window.getSurahName === 'function')
                        ? window.getSurahName(item.surah) : 'Surah ' + item.surah;
                    bar.textContent = name + ' : Verse ' + a + ' (Translation)';
                }
            }
        }
    }

    /* ------------------------------------------------- click to listen */

    /* Clicking a word plays from that word. Within the part already playing
       that is a seek; anywhere else it starts the section and asks for the
       right file, then seeks once that file is the one in the player --
       `pendingSeek`, because the queue is built and started asynchronously
       and the time means nothing until the right part is loaded. */
    var pendingSeek = null;

    function playWord(surah, start, w) {
        var sec = timed(surah, start);
        var word = sec && sec.words[w];
        if (!word) return false;

        var item = window.narrationItem && window.narrationItem();
        var player = window.narrationPlayer && window.narrationPlayer();
        if (item && item.type === 'narration' && item.start === start
            && item.part === word.p && player) {
            player.currentTime = word.t;
            if (player.paused) player.play();
            tick();
            return true;
        }

        pendingSeek = { surah: surah, start: start, part: word.p, t: word.t };
        if (typeof window.playSession === 'function') {
            window.playSession(surah, start, sec.end, start, 'narration',
                { targetPart: word.p, skipIntro: true });
        }
        return true;
    }

    function applyPending() {
        if (!pendingSeek) return;
        var item = window.narrationItem && window.narrationItem();
        var player = window.narrationPlayer && window.narrationPlayer();
        if (!item || item.type !== 'narration' || !player) return;
        if (item.start !== pendingSeek.start || item.part !== pendingSeek.part) return;
        if (!player.duration) return;              // not loaded yet
        player.currentTime = pendingSeek.t;
        pendingSeek = null;
    }

    document.addEventListener('click', function (e) {
        var node = e.target && e.target.closest ? e.target.closest('.nw') : null;
        if (!node || !wanted()) return;
        var card = node.closest('[id^="section-"]');
        if (!card) return;
        var bits = card.id.split('-');          // section-<surah>-<start>
        e.stopPropagation();
        e.preventDefault();
        playWord(parseInt(bits[1], 10), parseInt(bits[2], 10),
                 parseInt(node.dataset.w, 10));
    }, true);

    function keepInView(node) {
        var r = node.getBoundingClientRect();
        if (r.top < 90 || r.bottom > window.innerHeight - 170) {
            node.scrollIntoView({ block: 'center', behavior: 'smooth' });
        }
    }

    // An interval, not requestAnimationFrame: rAF stops being serviced when
    // the page is not compositing, which freezes the highlight while the
    // audio keeps playing.
    setInterval(tick, 50);

    /* -------------------------------------------------------- the styles */

    var css = document.createElement('style');
    css.textContent = [
        '.nw{border-radius:4px;padding:0 .5px;transition:background-color .12s linear}',
        '.nw.lit{background:rgba(86,163,166,.34);color:#FFF4E2}',
        '.narr-note{margin:0 0 1rem;padding:.7rem .9rem;border-radius:.75rem;',
        'background:rgba(214,122,96,.10);border:1px solid rgba(214,122,96,.42);',
        'color:#E8B7A4;font:400 13px/1.6 Nunito,system-ui,sans-serif}',
        '.narr-note b{color:#F0CBBB}'
    ].join('');
    document.head.appendChild(css);

    /* ---------------------------------------------------------- the hooks */

    /* loadSurah is wrapped rather than edited so that fetching a surah's
       timings and putting the word spans back stays in this file. The site
       re-renders on font, filter and translation changes, which throws the
       spans away; the observer below notices and rebuilds them. */
    function hook() {
        if (typeof window.loadSurah !== 'function' || window.__narrLoadSurah) return;
        window.__narrLoadSurah = window.loadSurah;
        window.loadSurah = function (surah) {
            var r = window.__narrLoadSurah.apply(this, arguments);
            if (wanted()) {
                probe().then(function () { return manifest(); })
                    .then(function (j) { return j && sections(surah) ? timings(surah) : null; })
                    .then(function (t) { if (t) decorate(surah); });
            }
            return r;
        };
    }

    // app.js declares these at top level and this file may run before it has
    // finished evaluating, so keep trying briefly rather than racing it once.
    var tries = 0;
    var iv = setInterval(function () {
        hook();
        if (++tries > 60 || window.__narrLoadSurah) clearInterval(iv);
    }, 100);
    hook();

    var pending = null;
    new MutationObserver(function () {
        clearTimeout(pending);
        pending = setTimeout(function () {
            if (!wanted()) return;
            var s = el('surahSelect');
            var n = s ? parseInt(s.value, 10) : NaN;
            if (n && TIM[String(n)]) decorate(n);
        }, 60);
    }).observe(document.documentElement, { childList: true, subtree: true });

    /* Warm the index on load so the first play does not wait for it. */
    document.addEventListener('DOMContentLoaded', function () { if (wanted()) probe(); });

    window.Narration = {
        HALEEM: HALEEM,
        wanted: wanted,
        queueFor: queueFor,
        ready: function (surah) { return !!(sections(surah) && TIM[String(surah)]); },
        available: function () { return reachable; },
        load: function (surah) { return probe().then(function () { return timings(surah); }); },
        section: timed,
        manifest: function () { return IDX; },
        /* Seek to a word, used by the click handler in app.js. */
        at: function (surah, start, w) {
            var sec = timed(surah, start);
            return sec && sec.words[w] ? sec.words[w] : null;
        },
        playWord: playWord
    };
})();
