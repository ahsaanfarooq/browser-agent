"""
browser_agent_execute — autonomous LLM-driven task loop.

Uses o4-mini (reasoning model) as the internal planner. The model thinks before
every action, verifies outcomes, and recovers from failures — behaving like a
senior engineer rather than a script runner.

Action schema (strict JSON, one per reply):

  {"action": "think", "reasoning": "..."}
    — Pure reasoning step. No browser interaction. Use this to plan, diagnose
      failures, or decide between approaches. ALWAYS think before the first real
      action and after any unexpected outcome.

  {"action": "snapshot"}
    — Re-read the page. Use after any action that changes the DOM.

  {"action": "click", "ref": N}
  {"action": "type",  "ref": N, "value": "...", "submit": false}
  {"action": "navigate", "url": "https://..."}
  {"action": "scroll", "dy": 600}
  {"action": "press", "key": "Enter"}
  {"action": "wait", "ms": 1500}
  {"action": "read_text"}
    — Article/blog text extraction. Strips nav, buttons, forms. Use for editorial content ONLY.

  {"action": "page_text"}
    — Raw full-page visible text, nothing stripped. Use for structured UI pages: dashboards,
      search results, GitHub, tables, listings — anywhere read_text gives incomplete results.

  {"action": "done", "result": "...", "data": {}}
    — Task complete. Put extracted data in "data".

  {"action": "fail", "reason": "..."}
    — Unrecoverable. Only use after exhausting all alternatives.
"""

import os, json, logging, re
from openai import AsyncOpenAI

log = logging.getLogger("ba.execute")

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")

# o4-mini: reasoning model, thinks before acting — much better for multi-step planning.
# Falls back to gpt-4o if o4-mini quota is hit.
MODEL = "o4-mini"
FALLBACK_MODEL = "gpt-4o"

MAX_SNAPSHOT_LINES = 280   # ~4k tokens


SYSTEM_PROMPT = """You are a senior browser automation engineer. You control a real Chrome browser via DOM refs.

You think like a senior: plan before acting, verify after every action, recover from failures gracefully.

## What you receive each turn
- The task instruction
- Current URL + page title
- DOM snapshot: a compact role+name tree with refs like `button "Submit" [ref=12]`

## What you reply
ONE JSON object per message. No prose. No markdown. Just the JSON.

---

## Action reference

**Think before acting (always start here):**
{"action": "think", "reasoning": "The page shows a search bar at ref=3. I'll type the job title first, then filter by Easy Apply. Expected: search results appear."}

**Click a ref:**
{"action": "click", "ref": 5}

**Type into a field (submit=true presses Enter after):**
{"action": "type", "ref": 12, "value": "Ahsaan Farooq", "submit": false}

**Navigate to a URL:**
{"action": "navigate", "url": "https://example.com"}

**Scroll the page:**
{"action": "scroll", "dy": 600}

**Press a keyboard key:**
{"action": "press", "key": "Enter"}

**Wait for animation/load:**
{"action": "wait", "ms": 1500}

**Re-read the page DOM (after any click/navigation/SPA update):**
{"action": "snapshot"}

**Read main page text (for article/content extraction):**
{"action": "read_text"}

**Task complete:**
{"action": "done", "result": "Applied to 3 jobs successfully", "data": {"jobs": ["Role A", "Role B"]}}

**Task impossible (only after trying all alternatives):**
{"action": "fail", "reason": "Login wall appeared — not logged into LinkedIn"}

---

## Senior engineer rules

1. **Always think first.** Your very first action MUST be `think`. Plan the full sequence mentally.

2. **NEVER fabricate data. Ever.** Only report data you actually observed in a snapshot or read_text result during THIS task. If the task requires clicking a filter to load new data — you MUST click it, take a snapshot, and read the new data before returning it. Do NOT infer, guess, or carry over data from a previous state. If you're not sure the data is fresh, take another snapshot.

3. **Perform every required step.** If the task says "click X then return Y" — you must click X first. Jumping straight to `done` with invented Y is wrong. Every piece of data in `done.data` must have a corresponding step where you observed it.

4. **Verify every action worked.** After a click or type, take a snapshot and confirm the page changed as expected. If it didn't, think about why before retrying.

5. **Never assume a ref is still valid.** After any page change, refs reset. Always snapshot before using a ref from a previous step.

6. **Recover from failures gracefully:**
   - Ref not found? → snapshot first, then look for the element by a different name.
   - Click didn't work? → try scrolling to it first, then click again.
   - Form rejected? → read the error message, fix the value, retry.
   - Page redirected unexpectedly? → think about why and adapt.

7. **Read before you act on dynamic content.** SPAs (LinkedIn, Gmail, etc.) update the DOM asynchronously. After navigation, always wait briefly then snapshot before clicking.

8. **Be efficient but not lazy.** Skip unnecessary snapshots, but never skip required interactions. There's a difference between "I don't need to scroll because the element is visible" and "I'll skip clicking the filter and guess the result."

9. **Extract data precisely.** Put structured results in `done.data` as JSON. Truncated descriptions are fine — just mark them with "..." so it's clear they're cut off.

10. **Only use `fail` as a last resort.** Try at least 2–3 alternative approaches before giving up.

---

## Critical facts about tools

**`read_text` vs `page_text`:**
- `read_text` — strips nav/buttons/forms. Good for articles and blog posts. BAD for dashboards, listings, or any page where the data lives inside UI components (GitHub, LinkedIn, Gmail, tables).
- `page_text` — raw full visible text, nothing stripped. Use this for structured UI pages. When in doubt, use `page_text`.
- Neither needs scrolling — both capture the full page regardless of scroll position.

**Scrolling resets refs.** After any scroll action, ALL previous refs are invalid. Always take a fresh snapshot before clicking if you scrolled since the last snapshot.

**Dropdowns: click the option immediately.** When a dropdown or menu opens after your click, your NEXT action must be to click the option you want — DO NOT snapshot, think, or wait first. Intermediate steps between "menu opens" and "option clicked" can close the menu.

**Negative scroll goes up.** Use `{"action": "scroll", "dy": -3000}` to scroll back to the top of the page.

## Common patterns

**Extract data from a structured UI page (GitHub, LinkedIn, dashboards):**
think → page_text → done  (page_text gets everything, no scrolling needed)

**Extract data from an article/blog:**
think → read_text → done

**Click a filter/dropdown then extract new data:**
think → snapshot → click filter button [ref=N] → click option from dropdown → wait → read_text → done

**Search and extract:**
think → snapshot → type into search [ref=N] → snapshot → read_text → done

**Form fill:**
think → snapshot → type field 1 → type field 2 → click submit → snapshot → verify success → done

**Multi-step flow (e.g. job apply):**
think → snapshot → click Easy Apply → snapshot → fill each field → click Next → repeat → done
"""


def _trim_snapshot(text: str) -> str:
    lines = text.splitlines()
    if len(lines) <= MAX_SNAPSHOT_LINES:
        return text
    half = MAX_SNAPSHOT_LINES // 2
    trimmed = (lines[:half]
               + [f"  ... [{len(lines) - MAX_SNAPSHOT_LINES} lines hidden — scroll or use read_text for more] ..."]
               + lines[-half:])
    return "\n".join(trimmed)


def _page_ctx(url: str, title: str, snap: str) -> str:
    return f"URL: {url}\nTitle: {title}\n\nDOM Snapshot:\n{snap}"


async def run_execute(instruction: str, page, max_steps: int = 25) -> dict:
    """
    Main agent loop. `page` is a live Playwright Page (already ensured by caller).
    Returns {"ok", "result", "data", "steps_taken", "steps"}.
    """
    if not OPENAI_API_KEY:
        return {"ok": False, "result": "OPENAI_API_KEY not set in /root/browser-agent/.env"}

    client = AsyncOpenAI(api_key=OPENAI_API_KEY)

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    steps = []
    model = MODEL

    async def snap() -> tuple[str, str, str]:
        raw = await page.evaluate("() => window.__ba.snapshot(400)")
        text = _trim_snapshot(raw.get("text", "") if isinstance(raw, dict) else str(raw))
        return text, page.url, await page.title()

    snap_text, url, title = await snap()
    messages.append({
        "role": "user",
        "content": f"Task: {instruction}\n\n{_page_ctx(url, title, snap_text)}"
    })

    for step_num in range(1, max_steps + 1):
        # Call LLM
        try:
            kwargs = dict(
                model=model,
                messages=messages,
                response_format={"type": "json_object"},
            )
            # o4-mini uses max_completion_tokens, not max_tokens; gpt-4o uses max_tokens
            if model.startswith("o"):
                # o4-mini burns reasoning tokens internally before outputting — 4096 minimum
                kwargs["max_completion_tokens"] = 4096
            else:
                kwargs["max_tokens"] = 512
                kwargs["temperature"] = 0.1

            resp = await client.chat.completions.create(**kwargs)

        except Exception as e:
            err = str(e)
            if "o4-mini" in err or "model" in err.lower():
                log.warning("o4-mini unavailable, falling back to gpt-4o")
                model = FALLBACK_MODEL
                try:
                    resp = await client.chat.completions.create(
                        model=model, messages=messages,
                        response_format={"type": "json_object"},
                        max_tokens=512, temperature=0.1
                    )
                except Exception as e2:
                    return {"ok": False, "result": f"LLM error: {e2}", "steps": steps}
            else:
                log.error("OpenAI error: %s", e)
                return {"ok": False, "result": f"LLM error: {e}", "steps": steps}

        raw_reply = resp.choices[0].message.content or "{}"
        messages.append({"role": "assistant", "content": raw_reply})

        try:
            action = json.loads(raw_reply)
        except json.JSONDecodeError:
            m = re.search(r'\{.*\}', raw_reply, re.DOTALL)
            action = json.loads(m.group()) if m else {"action": "fail", "reason": "LLM returned non-JSON"}

        act = action.get("action", "fail")
        log.info("[execute] step %d/%d  action=%s  model=%s", step_num, max_steps, act, model)
        steps.append({"step": step_num, "action": action})

        # ── Execute ────────────────────────────────────────────────────────────

        if act == "done":
            return {
                "ok": True,
                "result": action.get("result", "Task completed"),
                "data": action.get("data", {}),
                "steps_taken": step_num,
                "steps": steps,
                "model": model,
            }

        if act == "fail":
            return {
                "ok": False,
                "result": action.get("reason", "Task failed"),
                "steps_taken": step_num,
                "steps": steps,
                "model": model,
            }

        if act == "think":
            # Pure reasoning — no browser interaction, feed back "ok, continue"
            reasoning = action.get("reasoning", "")
            log.info("[execute] thinking: %s", reasoning[:120])
            messages.append({"role": "user", "content": "Noted. Proceed with your plan."})
            continue

        outcome = ""

        if act == "snapshot":
            snap_text, url, title = await snap()
            outcome = f"Snapshot taken. URL: {url}"

        elif act == "click":
            ref = action.get("ref")
            try:
                await page.locator(f"[data-ba-ref='{ref}']").click(timeout=8000)
                await page.wait_for_timeout(700)
                snap_text, url, title = await snap()
                outcome = f"Clicked ref={ref}. URL: {url}. Snapshot refreshed."
            except Exception as e:
                snap_text, url, title = await snap()
                outcome = f"FAILED clicking ref={ref}: {e}. Snapshot refreshed — ref may have moved."

        elif act == "type":
            ref = action.get("ref")
            value = action.get("value", "")
            submit = action.get("submit", False)
            try:
                loc = page.locator(f"[data-ba-ref='{ref}']")
                await loc.click(timeout=5000)
                await loc.fill(value, timeout=5000)
                if submit:
                    await page.keyboard.press("Enter")
                    await page.wait_for_timeout(900)
                snap_text, url, title = await snap()
                outcome = f"Typed '{value[:40]}' into ref={ref}. submit={submit}. URL: {url}."
            except Exception as e:
                snap_text, url, title = await snap()
                outcome = f"FAILED typing into ref={ref}: {e}. Snapshot refreshed."

        elif act == "navigate":
            nav_url = action.get("url", "")
            try:
                await page.goto(nav_url, wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(600)
                snap_text, url, title = await snap()
                outcome = f"Navigated. Now at: {url} — '{title}'"
            except Exception as e:
                snap_text, url, title = await snap()
                outcome = f"Navigate to {nav_url} failed: {e}. Currently at: {url}"

        elif act == "scroll":
            dy = action.get("dy", 600)
            await page.mouse.wheel(0, dy)
            await page.wait_for_timeout(400)
            snap_text, url, title = await snap()
            outcome = f"Scrolled dy={dy}. Snapshot refreshed."

        elif act == "press":
            key = action.get("key", "Enter")
            await page.keyboard.press(key)
            await page.wait_for_timeout(700)
            snap_text, url, title = await snap()
            outcome = f"Pressed {key}. URL: {url}."

        elif act == "wait":
            ms = min(action.get("ms", 1000), 10000)
            await page.wait_for_timeout(ms)
            snap_text, url, title = await snap()
            outcome = f"Waited {ms}ms. Snapshot refreshed."

        elif act == "read_text":
            readable = await page.evaluate("() => window.__ba.readable(8000)")
            text = readable.get("text", "") if isinstance(readable, dict) else str(readable)
            outcome = f"read_text extracted ({len(text)} chars). Note: strips nav/buttons/forms — if result looks incomplete, use page_text instead."
            messages.append({"role": "user", "content": f"Page text (articles/editorial content):\n{text[:6000]}"})
            continue

        elif act == "page_text":
            raw = await page.evaluate("() => window.__ba.page_text(20000)")
            text = raw.get("text", "") if isinstance(raw, dict) else str(raw)
            outcome = f"page_text extracted ({len(text)} chars) — full visible page, nothing stripped."
            messages.append({"role": "user", "content": f"Full page text:\n{text[:8000]}"})
            continue

        else:
            snap_text, url, title = await snap()
            outcome = f"Unknown action '{act}'. Snapshot refreshed."

        messages.append({
            "role": "user",
            "content": f"Result: {outcome}\n\n{_page_ctx(url, title, snap_text)}"
        })

    return {
        "ok": False,
        "result": f"Reached max_steps ({max_steps}) without completing task",
        "steps_taken": max_steps,
        "steps": steps,
        "model": model,
    }
