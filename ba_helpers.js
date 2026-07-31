// window.__ba — the browser-agent page helper, injected once per document (via add_init_script
// for future navigations, and on-demand by ensure_helpers() for already-loaded pages).
//
// Design goals:
//  * ONE artifact: snapshot() returns a role+name outline with the actionable ref INLINE, so a
//    model reads the page once and acts from the same output (no separate elements() round-trip).
//  * Shadow DOM: the walk pierces open shadow roots. Playwright's CSS engine also pierces open
//    shadow roots, so a [data-ba-ref="N"] stamped inside a shadow root is still clickable.
//  * Same-origin iframes: descended for VISIBILITY only (their content is shown, prefixed) — refs
//    are NOT stamped there because a main-frame CSS locator can't cross a frame boundary. Use the
//    native aria tool or click_xy for frame interaction.
//  * Monotonic refs + generations: every scan/snapshot clears prior data-ba-ref attributes and
//    assigns FRESH, never-reused ref ids under a new generation. A ref therefore identifies exactly
//    one element for exactly one generation; a stale ref simply stops resolving (clean error),
//    which is the stale-ref guard.
// Version guard: bump BA_V whenever this file changes so a long-running Chrome (which cached the
// OLD helper via add_init_script) picks up the new code on the next ensure_helpers() call instead
// of keeping stale helpers until Chrome restarts. ensure_helpers() re-injects when window.__ba.v
// doesn't match this number (parsed from the source in browser.py).
var BA_V = 4;
window.__ba = (window.__ba && window.__ba.v === BA_V) ? window.__ba : (function () {
  let counter = 0;   // monotonic, never reused within a document
  let gen = 0;       // snapshot generation (bumped on every scan/snapshot)

  // Broadened set of genuinely-actionable elements (was: a,button,input,textarea,select,role=
  // button/link/tab,onclick,contenteditable). Added checkbox/switch/radio/menuitem*/option/
  // combobox/textbox roles, <summary>, and focusable [tabindex] — real controls SPAs rely on.
  const ROLE_SEL = [
    'a', 'button', 'input', 'textarea', 'select', 'summary',
    '[role=button]', '[role=link]', '[role=tab]', '[role=checkbox]', '[role=switch]',
    '[role=radio]', '[role=menuitem]', '[role=menuitemcheckbox]', '[role=menuitemradio]',
    '[role=option]', '[role=combobox]', '[role=textbox]', '[role=searchbox]',
    '[onclick]', '[contenteditable=true]', '[tabindex]:not([tabindex="-1"])'
  ].join(',');

  const ROLE_MAP = {
    A: 'link', BUTTON: 'button', INPUT: 'textbox', TEXTAREA: 'textbox', SELECT: 'combobox',
    H1: 'heading', H2: 'heading', H3: 'heading', H4: 'heading', H5: 'heading', H6: 'heading',
    IMG: 'img', SUMMARY: 'button', NAV: 'navigation', A_ARIA: 'link'
  };

  function visible(el) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  }

  function roleFor(el) {
    return el.getAttribute && (el.getAttribute('role') || ROLE_MAP[el.tagName] || '');
  }

  function nameFor(el) {
    const v = (el.getAttribute && el.getAttribute('aria-label')) || el.placeholder ||
      (el.tagName === 'INPUT' ? el.value : '') ||
      (el.childElementCount === 0 ? (el.innerText || el.textContent || '') : '') ||
      (el.getAttribute && el.getAttribute('title')) || '';
    return v.replace(/\s+/g, ' ').trim().slice(0, 100);
  }

  function isActionable(el) {
    try { return el.matches && el.matches(ROLE_SEL); } catch (e) { return false; }
  }

  // Clear every previously-stamped ref, piercing shadow roots, so refs never collide across scans.
  function clearRefs(root) {
    root.querySelectorAll('[data-ba-ref]').forEach(e => e.removeAttribute('data-ba-ref'));
    root.querySelectorAll('*').forEach(e => { if (e.shadowRoot) clearRefs(e.shadowRoot); });
  }

  function stamp(el) {
    const ref = counter++;
    el.setAttribute('data-ba-ref', String(ref));
    return ref;
  }

  // --- scan(): flat list of actionable elements (shadow-pierced) with fresh refs ---
  function scan(contains) {
    gen++;
    clearRefs(document);
    const want = (contains || '').toLowerCase();
    const out = [];
    const walk = (root, frame) => {
      for (const el of root.querySelectorAll(ROLE_SEL)) {
        if (!visible(el)) continue;
        const label = ((el.getAttribute && el.getAttribute('aria-label')) || el.placeholder ||
          el.value || (el.innerText || '').trim() || (el.getAttribute && el.getAttribute('title')) || '')
          .replace(/\s+/g, ' ').slice(0, 80);
        const rec = {
          ref: frame ? null : stamp(el),   // refs only in main frame (locator can't cross frames)
          tag: el.tagName.toLowerCase(),
          type: (el.getAttribute && (el.getAttribute('type') || el.getAttribute('role'))) || '',
          name: (el.getAttribute && (el.getAttribute('name') || el.id)) || '',
          text: label,
        };
        if (frame) rec.frame = frame;
        if (!want || `${rec.tag} ${rec.type} ${rec.name} ${rec.text}`.toLowerCase().includes(want))
          out.push(rec);
      }
      // pierce shadow roots (same document -> refs resolvable by Playwright)
      for (const el of root.querySelectorAll('*')) if (el.shadowRoot) walk(el.shadowRoot, frame);
    };
    walk(document, null);
    // descend same-origin iframes for visibility only
    for (const f of document.querySelectorAll('iframe')) {
      try { const d = f.contentDocument; if (d && d.body) walk(d.body, f.id || f.name || 'iframe'); }
      catch (e) { /* cross-origin: skip */ }
    }
    return { gen, count: out.length, elements: out };
  }

  // Name-hoisting (1A): when a ref-bearing element has NO own name, look into its subtree for a
  // SINGLE meaningful name coming from a descendant that will NOT itself get a ref (e.g. a link
  // wrapping one <span>Label</span> or plain text). If found, return {name, skip} so we emit the
  // name on the ref line and suppress re-emitting that descendant — avoiding the redundant
  // `link [ref=N]` + `span "Label"` pair that inflated snapshots. Returns null if the subtree has
  // 0 or >1 nameable/ref-bearing descendants (ambiguous — leave the tree as-is).
  function hoistName(el, frame) {
    let found = null;   // the descendant whose name we hoist
    const scan1 = (node) => {
      for (const ch of node.children) {
        if (!(ch.getBoundingClientRect && visible(ch))) continue;
        // a descendant that would get its OWN ref line means we must NOT collapse the subtree
        if (isActionable(ch) && !frame) return false;
        const role = roleFor(ch), nm = nameFor(ch);
        if (role || (nm && ch.childElementCount === 0)) {
          if (found) return false;             // >1 nameable node — ambiguous, bail
          if (nm) found = ch;
        }
        if (scan1(ch) === false) return false;
        if (ch.shadowRoot && scan1(ch.shadowRoot) === false) return false;
      }
      return true;
    };
    if (scan1(el) === false) return null;
    return found ? { name: nameFor(found), skip: found } : null;
  }

  // Landmark descriptor for an element, or null. Used to disambiguate same-labelled clickables:
  // when two `link "Contents"` refs exist, appending `{in:nav}` vs `{in:main}` lets the agent
  // pick the right one in ONE call instead of a follow-up browser_elements() disambiguation
  // (the #1 click-targeting bottleneck). Only landmark ancestors qualify, so the hint is short.
  function landmarkFor(el) {
    if (!el || !el.tagName) return null;
    const byTag = { NAV: 'nav', MAIN: 'main', HEADER: 'header', FOOTER: 'footer',
                    ASIDE: 'aside', FORM: 'form' };
    const byRole = { navigation: 'nav', main: 'main', banner: 'header', contentinfo: 'footer',
                     complementary: 'aside', search: 'search', form: 'form', region: 'region' };
    const r = (el.getAttribute && el.getAttribute('role')) || '';
    const base = byTag[el.tagName] || byRole[r];
    if (!base) return null;
    const label = ((el.getAttribute && el.getAttribute('aria-label')) || '').trim();
    if (label) return base + ':' + label.slice(0, 24);
    if (el.id) return base + '#' + el.id;
    return base;
  }

  // --- snapshot(): compact role+name outline with the actionable ref INLINE ---
  function snapshot(maxLines) {
    maxLines = maxLines || 400;
    gen++;
    clearRefs(document);
    const out = [];
    const skip = new Set();   // descendants whose name was hoisted onto an ancestor's ref line
    const refMeta = [];       // {i, key, landmark} per actionable ref line — for post-hoc disambiguation
    const emit = (depth, role, name, ref, frame) => {
      let line = '  '.repeat(Math.min(depth, 12)) + role + (name ? ` "${name}"` : '');
      if (ref !== null && ref !== undefined) line += ` [ref=${ref}]`;
      if (frame) line += `  {frame:${frame}}`;
      out.push(line);
    };
    const walk = (el, depth, frame, landmark) => {
      if (out.length >= maxLines) return;
      if (skip.has(el)) return;                 // this node's name was hoisted up; drop its subtree
      let childDepth = depth;
      if (el.getBoundingClientRect && visible(el)) {
        const role = roleFor(el);
        let name = nameFor(el);
        const act = isActionable(el);
        if (role || (name && el.childElementCount === 0)) {
          const ref = (act && !frame) ? stamp(el) : null;
          if (ref !== null && !name) {          // ref line with no own name — try to hoist a child's
            const h = hoistName(el, frame);
            if (h) { name = h.name; skip.add(h.skip); }
          }
          emit(depth, role || el.tagName.toLowerCase(), name, ref, frame);
          if (ref !== null) refMeta.push({ i: out.length - 1, key: (role || '') + '|' + (name || ''), landmark });
          childDepth = depth + 1;
        }
      }
      const childLandmark = landmarkFor(el) || landmark;   // deepest enclosing landmark wins
      if (el.shadowRoot) for (const ch of el.shadowRoot.children) walk(ch, childDepth, frame, childLandmark);
      for (const ch of el.children) walk(ch, childDepth, frame, childLandmark);
      if (el.tagName === 'IFRAME') {
        try { const d = el.contentDocument; if (d && d.body) walk(d.body, childDepth, el.id || 'iframe', childLandmark); }
        catch (e) { /* cross-origin */ }
      }
    };
    walk(document.body, 0, null, null);
    // Disambiguate ONLY duplicated clickable labels: append the enclosing landmark so the agent
    // picks the right one in one shot. Unique labels stay untouched — snapshot size unchanged for
    // the common case.
    const counts = {};
    for (const m of refMeta) counts[m.key] = (counts[m.key] || 0) + 1;
    for (const m of refMeta) if (counts[m.key] > 1 && m.landmark) out[m.i] += ` {in:${m.landmark}}`;
    return { gen, lines: out.length, text: out.join('\n') };
  }

  // --- snapshotDiff(): what changed since the previous snapshot on THIS page ---
  // Compares role+name lines IGNORING the [ref=N] suffix (refs churn every generation, so a naive
  // line diff would report the whole page as changed). First call reports the page as all-added.
  // Resets on navigation (state lives in this document's __ba). The killer feature for multi-stage
  // SPA flows: re-diff after each action to see only the delta instead of re-reading the page.
  let lastLines = null;
  const stripRef = (s) => s.replace(/ \[ref=\d+\]/, '');
  function snapshotDiff(maxLines) {
    const cur = snapshot(maxLines);
    const curLines = cur.text ? cur.text.split('\n') : [];
    let added, removed;
    if (lastLines === null) {
      added = curLines.slice();
      removed = [];
    } else {
      const lastSet = new Set(lastLines.map(stripRef));
      const curSet = new Set(curLines.map(stripRef));
      added = curLines.filter(l => !lastSet.has(stripRef(l)));
      removed = lastLines.filter(l => !curSet.has(stripRef(l)));
    }
    lastLines = curLines;
    return { gen: cur.gen, added_count: added.length, removed_count: removed.length,
             added, removed };
  }

  // --- readable(): main article content with nav/footer/script chrome stripped ---
  // A lightweight readability pass (no external lib): clone the body, drop boilerplate elements,
  // then prefer the richest <main>/<article>/[role=main] container, falling back to the cleaned
  // body. Cuts tokens hard when reading article-style pages vs. raw body.innerText.
  const JUNK_SEL = 'script,style,noscript,svg,template,nav,header,footer,aside,form,button,' +
    'select,[role=navigation],[role=banner],[role=contentinfo],[role=search],[aria-hidden=true]';
  function readable(maxChars) {
    maxChars = maxChars || 20000;
    const clone = document.body.cloneNode(true);
    clone.querySelectorAll(JUNK_SEL).forEach(e => e.remove());
    const cands = [...clone.querySelectorAll('main,article,[role=main]')];
    let best = clone, bestLen = (clone.innerText || '').trim().length;
    for (const c of cands) {
      const len = (c.innerText || '').trim().length;
      if (len > 0 && len >= bestLen * 0.4 && len <= bestLen) { best = c; bestLen = len; }
    }
    const text = (best.innerText || '').replace(/\n{3,}/g, '\n\n').trim().slice(0, maxChars);
    return { chars: text.length, text };
  }

  // --- page_text(): raw visible text of the full page, no stripping ---
  // Unlike readable() which removes nav/button/form elements (great for articles,
  // breaks for structured UI pages like GitHub trending, dashboards, tables),
  // page_text() returns body.innerText verbatim. Use when the data you want lives
  // inside elements that readable() would strip.
  function page_text(maxChars) {
    maxChars = maxChars || 30000;
    const text = (document.body.innerText || '').replace(/\n{3,}/g, '\n\n').trim().slice(0, maxChars);
    return { chars: text.length, text };
  }

  return {
    scan, snapshot, snapshotDiff, readable, page_text,
    v: BA_V,
    get gen() { return gen; },
  };
})();
