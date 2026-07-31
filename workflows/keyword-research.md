# Keyword Research Workflow v3 — manual-verified, 100% free, AI-era (any niche)

Repeatable SOP: keywords + real volume + real competition, every number verified in a FREE tool. Niche-agnostic. Runs on the browser-agent (main Chrome profile: Keyword Surfer + MozBar installed; logged-in Google) + WebFetch. Synthesized from hands-on testing + the top 2026 YouTube tutorials (Ahrefs "research like a pro"; "Keyword research for FREE 2026"; "Keyword research for Google & AI SEO"; Rank Math "AI Keyword Research Hack No One Talks About") + GEO research.

> v3 changes: **removed Google Keyword Planner + Ubersuggest** (per user). Added the **AI/ChatGPT keyword hacks**, multi-platform autocomplete, Answer Socrates, MozBar, and GEO awareness.

INPUT: niche/topic + target country (default US). Optional: site sitemap (dedupe).
OUTPUT: scored table → `keyword | intent | volume (≥2 free sources) | difficulty (DA/refs) | SERP weakness | AI-Overview? | BID | verdict | target page`.

---

## Phase 0 — Setup
- **LOCK GEO** to one country across every tool. *(Gotcha: tools default to account country — caused a Pakistan/PKR mixup that nuked US volumes. Verify `&country=us` / location pill.)*
- If for a site: fetch `sitemap.xml` (+ nested) → existing URLs/titles for dedupe.

## Phase 1 — GATHER ideas (real queries only)
- **Multi-platform autocomplete** (not just Google — different intent per platform): Google, **YouTube, Amazon, Reddit, Quora** autocomplete. Google via `suggestqueries.google.com/complete/search?client=firefox&q=SEED` (WebFetch) + alphabet/modifier soup (`how/best/vs/cost/alternative/for`).
- **Live SERP:** People Also Ask + "Searches related to".
- **Answer Socrates** (`answersocrates.com`) — free; reverse-engineers autocomplete into thousands of real question-queries, cluster + export.
- **Free idea tools:** Ahrefs Keyword Generator (`ahrefs.com/keyword-generator`), Keyword Surfer ideas sidebar, Ryan Robinson (`ryrob.com/keyword-tool`).

## Phase 1.5 — 🔥 AI / ChatGPT keyword HACKS (the 2026 edge)
- **Conversational→Traditional hack (Rank Math):** AI users ask *conversational/situational* queries, not head terms. Use this prompt, then map each query back to a rankable traditional keyword, then validate volume:
  > *"I'm promoting [product/service]. 1) Identify the common denominator connecting customer problems/situations/needs to this product. 2) Break it into logical subcategories. 3) Give conversational & situational queries real people ask online, grouped by subcategory, that naturally point to my product as the solution."*
- **AI sub-query hack (GEO):** AI engines (ChatGPT/Perplexity/AI Overviews) **don't search the full prompt — they split it into smaller sub-queries** and search each (e.g. "best VPN for streaming Netflix in Europe" → "best VPN 2026" + "VPN Netflix streaming" + "VPN Europe servers"). **Target those sub-queries** so the AI retrieves & cites *your* page. Find them by asking ChatGPT (with web/search on) the buyer's question and noting the "Searched for…" queries it runs.
- ChatGPT expands a seed into intent-grouped clusters by funnel stage in ~2 min (vs 45 min manual) — but has **no live volume**, so always validate in Phase 3.

## Phase 2 — FILTER for relevance & intent
Drop piracy/freebie (`bypass/free/crack`), brand-ambiguous (whop vs whoop band; skool vs vans old skool), and sitemap-covered. Tag commercial / informational / navigational.

## Phase 3 — VOLUME (cross-verify ≥2 FREE sources, geo-locked)
Use any two: **Keyword Surfer** (on-SERP, exact-ish + CPC), **WordStream** (`wordstream.com/keywords`), **SearchVolume.io** (bulk), **Ahrefs Free** (bucket `<100/>100`), **Ryan Robinson**. *(No Keyword Planner, no Ubersuggest.)* Disagree wildly → trust the lower, note it. Drop `<10–50/mo` unless a high-value buyer term.

## Phase 4 — VET with the BID method (avoid "trap keywords")
- **B — Business potential (0–3):** does ranking lead to a sale? (3 = "best X for Y / hire / pricing / [tool] integration"; 0 = vanity.)
- **I — Intent, verified on the live SERP:** match the page type you'd build; **check for an AI Overview** that fully answers it (if AIO steals the click — typical for generic how-to/what-is — deprioritize; favor commercial/comparison/tool-specific AIO can't satisfy).
- **D — Difficulty = TRUE competition, not one score:** read the top-3 pages' **Domain Authority + referring domains/backlinks** via **MozBar** (free DA/PA on the SERP) + Ahrefs free KD checker. 🟢 winnable = Reddit/Quora/forums/YouTube/thin/low-DA, few backlinks. 🔴 skip = vendor itself + DA80 directories (G2/Capterra). **Match difficulty to YOUR domain authority.** Record top-3 domains as evidence.

## Phase 5 — CLUSTER & score
- **Cluster** related keywords into ONE article (topical authority; multiplies traffic — don't ship 8 thin posts).
- Priority ≈ **(Volume × Business-potential) ÷ Difficulty**; sanity-check intent + AIO. Tier: **Write-first / Good / Quick-win / Cluster-only**.

---

## Free tool cheat-sheet (v3 — no KP, no Ubersuggest)
| Need | Free tool |
|---|---|
| Seed ideas | ChatGPT (hacks above), Google/YouTube/Amazon/Reddit/Quora autocomplete, Answer Socrates, PAA/related |
| Ideas + bulk volume/KD | Ahrefs Keyword Generator, Ryan Robinson |
| On-SERP volume while browsing | Keyword Surfer (extension) |
| Volume (simple) | WordStream, SearchVolume.io |
| True difficulty (DA + backlinks) | MozBar + Ahrefs free KD checker + manual SERP read |
| Seasonality / geo | Google Trends |
| AI-search visibility (GEO) | target AI sub-queries; Answer Socrates |

## Pitfalls (never repeat)
Geo gotcha · cross-verify volume ≥2 tools · low-competition usually = low-volume in tight niches → cluster, don't write zero-traffic posts · **AI Overviews change which keywords are worth it** · vet difficulty by DA + referring-domains, not one number · match difficulty to your domain authority · ChatGPT/AI ideas have NO real volume → always validate · dedupe vs existing content · manual SERP eyeball mandatory.

## Note: YouTube transcripts are GATED
Direct transcript extraction is blocked across free tools (tried 2026-06-30: WebFetch 403, youtubetotranscript/Cloudflare, NoteGPT/login, Tactiq/empty, YouTube native panel/0-segments, DownSub/no-file). **Reliable learning path = video DESCRIPTION + CHAPTERS (often encode the full framework + even the prompt) + targeted WebSearch on the named hack + top comments.** Don't burn time fighting transcripts. (See youtube.com knowledge.)
