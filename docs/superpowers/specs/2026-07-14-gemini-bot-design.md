# gemini-bot — Gemini image-generation HTTP API

Status: approved by user (2026-07-14); implemented and deployed same day; multi-turn chat
continuation added same day per follow-up user request (see Addendum at the end).
Sibling of: `/root/ahsaan-business/qwen-bot` (image generation) and `/root/ahsaan-business/chatgpt-api`
(text generation) — same architecture family, documented together in
`/root/ahsaan-business/BOTS_GUIDE.txt` / `HANDOFF_bots.txt`.

## Motivation

qwen-bot gives free, downloadable AI image generation by driving a real logged-in Qwen account
through headful Chrome. The user wants the same capability against Gemini (`gemini.google.com`),
which has its own native image model ("Nano Banana 2") accessible to a normal logged-in Google
account. gemini-bot is a new, independent HTTP service — not a mode of qwen-bot — following the
proven sibling pattern (own `index.js`, own pm2 process, own port).

## Non-goals

- No text/`/chat` endpoint. The user explicitly scoped this to image generation only; chatgpt-api
  already covers text.
- No multi-account rotation pool. Single profile (`malikahsaan634`) for v1 — the qwen-style
  `ROTATE_EVERY`/pool-refresh machinery is not needed and is not built.
- No bot-managed Xvfb/Chrome launch. Unlike the (outdated) HANDOFF_bots.txt description of the
  original chatgpt-api/qwen-bot, the **current** qwen-bot code already delegates Chrome lifecycle
  to browser-agent's profile broker (`BROKER_URL` `/broker/profiles/<name>/ensure`) — gemini-bot
  follows that same current pattern, not the legacy one.
- No changes to qwen-bot or chatgpt-api. gemini-bot is additive only.

## Verified technical facts (not assumptions)

These were confirmed live against `gemini.google.com` in the current browser-agent session before
writing this spec, the same way qwen-bot's SSE/signed-URL behavior was originally reverse-engineered:

1. **Auth needs nothing extra.** Navigating `malikahsaan634` (already tagged `qwen`/`chatgpt`) to
   `gemini.google.com/app` lands fully authenticated — no "Sign in" state, composer present
   immediately. Gemini rides the profile's existing Google login; there is no Qwen-style
   token-cookie-plus-localStorage seed to build or refresh.
2. **Image generation is an explicit tool, not auto-routed.** Unlike Qwen's "Auto" mode, Gemini's
   composer has an "Upload & tools" (`+`) button whose menu includes a `"Create image ⓝ New"` chip.
   Clicking it is required before typing the prompt.
3. **Completion signal.** Sending fires `POST https://gemini.google.com/_/BardChatUi/data/
   assistant.lamda.BardFrontendService/StreamGenerate?...&_reqid=...`. Its request firing is used
   as the fail-fast "did send actually happen" check (mirrors qwen-bot's 15s `send did not fire`
   guard); the response resolving is a secondary progress signal, but is NOT how the image is
   obtained (see #4).
4. **Download is a native browser download, not a fetched URL.** The generated image's action bar
   has a **"Download full size image"** button. Clicking it (confirmed live) fires a real
   Chromium download — captured via Playwright's own `page.on('download')` event, exactly like any
   normal browser download, no different from a human clicking Save. The downloaded file
   (`Gemini_Generated_Image_*.png`) was verified byte-for-byte: 1,509,476 bytes, 1408×768 PNG,
   matching the size embedded in the backend RPC response for that generation. This replaces the
   originally-planned regex-extraction-from-RPC-blob + in-page-authenticated-fetch approach
   entirely — no CORS, no cookie/credentials handling, no obfuscated-envelope parsing needed at
   all. `awaitCompletion()` polls the DOM for `button[aria-label="Download full size image"]`
   appearing (that appearance IS the completion signal), with the same stall-timeout safety net as
   qwen-bot's DOM-progress polling.
5. **No DOM-fallback / no-URL-extraction needed** — superseded by #4. (The rendered
   `<img src="blob:...">` preview still exists in the DOM at ~1024×559, but is not used; the
   download button always yields the true full-resolution file.)

## Architecture

Single file `/root/ahsaan-business/gemini-bot/index.js`, Express + Playwright, structurally a
close copy of `qwen-bot/index.js` with the differences below. No `sse.js`-equivalent module is
needed — a single inline regex replaces qwen's dedicated SSE parser, so no separate pure-parsing
file is justified (that file exists in qwen-bot because the SSE format needed article-dedup logic
that warranted unit tests; Gemini's blob has no such multi-part complexity to test in isolation).

**Config:** `GEMINI_PORT` (default 4006), `GEMINI_URL = 'https://gemini.google.com/app'`,
`GEMINI_HUMANIZE`, `GEMINI_GAP_MIN`/`MAX`, `GEMINI_IDLE_MS` (default 600000), `GEMINI_GEN_TIMEOUT`
(default 300000), `GEMINI_STALL_MS` (default 90000). Same `BROKER_URL`/`BROKER_TOKEN` defaults as
qwen-bot (same broker instance).

**Profile:** hardcoded single profile name `malikahsaan634` (no pool, no rotation, no
`refreshXPool()`/`ROTATE_EVERY` — that whole subsystem is qwen-only complexity this bot doesn't
need). `init()` calls `broker/profiles/malikahsaan634/ensure`, connects over CDP, reuses an
existing `gemini.google.com` tab if present else opens one — same stray-tab care as qwen-bot's
`closeStrayDefaultTabs`/"only close a tab we just created" logic, since this profile may be shared
with other future consumers.

**Trigger flow (`_run(prompt, reqId)`):**
1. `ensureReady()` — navigate to `GEMINI_URL`, wait for the composer.
2. Click `button[aria-label="Upload & tools"]`, then click the `"Create image"` menu item (by
   text, tolerant of the trailing "New" badge — matches on a text substring, not exact).
3. `armCapture()` — attach `page.on('response')` for the next
   `StreamGenerate` response with a JSON content-type; resolves `started` when the matching
   *request* fires (fail-fast if send never happened, mirroring qwen's 15s `send did not fire`
   check) and `done` with the full response body when it resolves.
4. Type the prompt into the composer textbox (`aria-label="Enter a prompt for Gemini"`), humanized
   per the existing `TYPE_MIN/MAX`/paste-over-`TYPE_MAX_CHARS` rules — reuse qwen-bot's
   `enterPrompt()` verbatim (selector swapped), including its verified-landed retry loop.
5. Press Enter.
6. `awaitCompletion()` — poll the DOM every ~1s for `button[aria-label="Download full size image"]`
   appearing (that appearance is the authoritative completion signal), hard-capped by
   `GEMINI_GEN_TIMEOUT`, early abort after `GEMINI_STALL_MS` of no progress (progress = the
   `"Creating your image"` text present/absent + blob-preview-image count, same shape as qwen-bot's
   signature-comparison stall loop).
7. Click `button[aria-label="Download full size image"]` inside a `page.waitForEvent('download')`,
   `await download.saveAs(path)` into `outputs/`. PNG-header width/height sniff same as qwen-bot's
   `saveImage()` (kept for the API response fields), but no fetch/base64 round-trip — the browser
   already wrote the file.

**Resilience:** `runResilient()` — one reinit-and-retry on failure, WhatsApp alert (reusing the
exact `WA_URL`/`WA_TOKEN`/`WA_TO` defaults and message shape qwen-bot uses — same relay, same
recipient) + kept screenshots only on genuine both-attempts failure. Serialized single-request
queue with humanized gap between requests — identical shape to qwen-bot's `processQueue`/`enqueue`.

**Rate-limit detection:** best-effort regex over the RPC body / DOM text for
`quota|resource.?exhausted|rate.?limit|429|try again later` — flagged explicitly in this spec as
*unverified* (no real throttle has been observed yet, unlike qwen's regex which was built from
actual production incidents). Treat it as a starting point to refine once gemini-bot has run long
enough to see a real rate-limit response shape.

## HTTP API

```
POST /generate {prompt}  -> {ok, prompt, url, file, bytes, width, height, content_type}
GET  /generate?prompt=…  -> streams the PNG bytes directly
GET  /images/<file>      -> static download (express.static, same as qwen-bot)
GET  /health              -> {status, auth_ok, auth_state, busy, queue_length, generated,
                               failures, uptime_seconds, last_error}
POST /reset               -> reinitialize the browser
```

No `/chat` route — deliberately absent per the scope decision, not merely unimplemented.

## Ops / files

- pm2 name: `gemini-bot`, port `4006` (4005 was already occupied by safeescrowx-backend; confirmed free at implementation time).
- Dir: `/root/ahsaan-business/gemini-bot/` — `index.js`, `README.md`, `package.json`
  (`type:module`, `express` + `playwright`, matching qwen-bot's `package.json` shape),
  `outputs/` (generated images + `outputs/shots/<reqId>/` failure screenshots).
- No auth-seed file (no `gemini_auth.json`, no `refresh-auth.cjs`) — this is the one structural
  file qwen-bot has that gemini-bot deliberately does not, per fact #1 above.
- Broker: tag `malikahsaan634` with `gemini` in the profile registry (additive — it keeps its
  existing `chatgpt`/`gsc`/`quota-pool`/`qwen` tags).
- `BOTS_GUIDE.txt` and `HANDOFF_bots.txt` in `/root/ahsaan-business/` get a third-bot section each,
  matching the existing chatgpt-api/qwen-bot documentation shape.

## Testing

No unit-test harness in this bot family (matches qwen-bot/chatgpt-api precedent — HANDOFF_bots.txt
§7.D). Verification is smoke tests against the live service:
- `curl -s localhost:4006/health`
- `curl -s -X POST localhost:4006/generate -d '{"prompt":"..."}' -H 'Content-Type: application/json'`
  (background-run — cold start + generation can exceed 2 minutes)
- Confirm `/health` shows `auth_ok:true` and `last_error:null` after a successful generation.
- One deliberate failure-path check (e.g. temporarily wrong profile name) to confirm the WhatsApp
  alert + screenshot-retention path fires correctly, then revert.

## Addendum (2026-07-14): multi-turn chat continuation

Follow-up user request: allow multiple prompts in the same Gemini chat instead of always opening a
new one, until explicitly told to start fresh.

**Verified live before implementing:** sending a second prompt in an existing chat — without
re-clicking "Create image" — still generates a new image, using the conversation as context (e.g.
"now make it blue" edits the prior image rather than ignoring it). Confirmed the *n*-th "Download
full size image" button on the page always corresponds to the *n*-th image chronologically, so
`.last()` reliably grabs the newest one regardless of how many prior turns are in the chat.

**Design:** module-level `chatOpen` boolean. `true` only after a turn's fresh-chat setup
(navigate + click "Create image") has completed; reset to `false` on `init()`/reinit, idle
shutdown, and any failed turn. `_run(prompt, reqId, {newChat})` starts a fresh chat when
`newChat || !chatOpen`, otherwise reuses the existing page/conversation untouched.
`awaitCompletion()` now takes a `baselineCount` (download-button count captured right before
sending) and waits for the count to *increase*, not just be nonzero — required because a continued
chat already has earlier turns' buttons on the page.

**API additions:** `new_chat` boolean on both `POST /generate` and `GET /generate` (default
`false` = continue); `POST /new_chat` (clears the flag with no browser interaction, for callers
who'd rather reset separately from their next prompt); `chat_open` added to `GET /health`.

**Live verification (2026-07-14):** 3-turn test against the running bot — turn 1 (cold, implicit
new chat) produced a pentagon; turn 2 (no flag) correctly continued the same chat and produced a
distinct hexagon in 27s with no cold start or tool re-click; turn 3 (`new_chat:true`) correctly
forced a fresh chat and produced an unrelated diamond despite the hexagon chat still being open.
Two of the three turns (both fresh-chat starts, not the continuation) hit the existing 90s stall
timeout on their first attempt and self-healed via the existing retry-once logic — worth watching;
if fresh-chat turns keep stalling in practice, `GEMINI_STALL_MS` may need raising above its current
90000 default. This is unrelated to the multi-turn change itself (the continuation turn had no
trouble) and was observed, not introduced, by this work.
