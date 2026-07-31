"""Standalone task runtime for browser-agent — the "task compiler" target.

Once a site's behaviour is understood through the MCP, a task is emitted as a small Python file
in tasks/ that imports THIS module and runs without Claude/tokens. It reuses the SAME proxy,
stealth, Chrome profile and CDP plumbing as the MCP (config / profiles / proxy / browser.Session),
so a compiled task behaves exactly like the agent did — just deterministic and free to run.

The two things that ever block automation are handled here, first-class:
  • PROXY down  -> ensure_proxy(wait=True) polls until the residential tunnel is back (fail-closed;
                  never launches into the bare VPS IP).
  • CAPTCHA     -> wait_for_captcha(detector) detects a challenge, brings up the live view, and
                  BLOCKS until a human clears it. Sites that never challenge -> pass captcha=None
                  and the gate is skipped (e.g. youtube).

Step vocabulary (a focused, proven subset of the MCP's _do_step — most real tasks are eval-driven):
  navigate, wait, wait_for, click_text, click, click_xy, fill, type, press, scroll, jiggle_scroll,
  has_text, read, eval. An 'eval' step's return value is collected and returned by do().

Loops / conditions live in the task file as ordinary Python around do() — that's the "logical code"
you asked for; this runtime just provides reliable primitives + the proxy/captcha gates.
"""
import asyncio, time, logging
import config, profiles, proxy
import browser as browsermod

log = logging.getLogger("ba.agent")

# Native-setter fill: survives React/Vue controlled inputs that ignore a plain .value assignment.
_FILL_JS = r"""
({selector, text}) => {
  const el = document.querySelector(selector);
  if (!el) return false;
  if (el.isContentEditable) { el.focus(); el.textContent = text;
    el.dispatchEvent(new Event('input', {bubbles:true})); return true; }
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
  setter.call(el, text);
  el.dispatchEvent(new Event('input', {bubbles:true}));
  el.dispatchEvent(new Event('change', {bubbles:true}));
  return true;
}
"""

_CENTER_JS = r"""
(selector) => {
  const el = document.querySelector(selector);
  if (!el) return null;
  el.scrollIntoView({block:'center', inline:'center'});
  const r = el.getBoundingClientRect();
  if (r.width < 1 || r.height < 1) return null;
  return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
}
"""

# Jiggle scroll: bottom -> up a bit -> bottom again. Forces lazy-loaders to fetch the next page of
# items (learned the hard way on the Fiverr dashboard). selector = the scroll container, or null=window.
_JIGGLE_JS = r"""
(selector) => {
  const c = selector ? document.querySelector(selector) : (document.scrollingElement || document.body);
  if (!c) return null;
  const fire = () => c.dispatchEvent(new Event('scroll', {bubbles:true}));
  c.scrollTop = c.scrollHeight; fire();
  c.scrollTop = c.scrollHeight - 300; fire();
  c.scrollTop = c.scrollHeight; fire();
  return c.scrollHeight;
}
"""


class Agent:
    """One compiled task's handle on the real browser. Usage:
        a = Agent(profile='main', captcha='...js...')
        await a.start()
        await a.do([...steps...])
        await a.close()
    """

    def __init__(self, profile=None, captcha=None, headful_view=True, proxy_wait=True):
        self.profile = profile                # which Chrome profile to drive (None = current active)
        self.captcha = captcha                # default captcha detector (JS expr true-when-blocked)
        self.headful_view = headful_view      # bring up noVNC so a human can solve captchas
        self.proxy_wait = proxy_wait          # poll-wait when proxy is down vs. raise immediately
        self.sess = browsermod.Session()
        self.page = None

    # ---------- lifecycle ----------
    async def start(self):
        if self.profile:
            profiles.activate(self.profile)
        await self.ensure_proxy(wait=self.proxy_wait)
        self.page = await self.sess.ensure()
        log.info("agent ready | profile=%s url=%s", config.ACTIVE_PROFILE, self.page.url)
        return self.page

    async def close(self):
        # Leave detached Chrome running (cheap to reattach); just drop our Playwright connection.
        try:
            if self.sess.browser and self.sess.browser.is_connected():
                await self.sess.browser.close()
        except Exception:
            pass

    # ---------- the two blockers ----------
    async def ensure_proxy(self, wait=True, poll=10, timeout=None):
        """Fail-closed proxy gate. wait=True -> block until the residential tunnel passes traffic."""
        start = time.time()
        while True:
            if proxy.is_alive():
                return True
            if not wait:
                raise RuntimeError(f"residential proxy {config.PROXY_HOST}:{config.PROXY_PORT} is DOWN (fail-closed)")
            if timeout and time.time() - start > timeout:
                raise RuntimeError(f"proxy still down after {timeout}s")
            log.warning("proxy down — waiting %ss for the tunnel to come back...", poll)
            await asyncio.sleep(poll)

    async def wait_for_captcha(self, detector=None, poll=3, timeout=900, on_detect=None):
        """If `detector` (a JS expression that is TRUE while a captcha blocks us) fires, bring up
        the live view and BLOCK until a human clears it. detector=None -> no-op (site never gates)."""
        det = detector if detector is not None else self.captcha
        if det is None:
            return False
        present = await self._truthy(det)
        if not present:
            return False
        log.warning("CAPTCHA detected on %s — waiting for a human to solve it in the live view...",
                    self.page.url)
        if self.headful_view:
            try:
                self.sess.start_vnc()
            except Exception as e:
                log.warning("could not start live view: %s", e)
        if on_detect:
            on_detect()
        start = time.time()
        while present:
            if time.time() - start > timeout:
                raise RuntimeError(f"captcha not solved within {timeout}s")
            await asyncio.sleep(poll)
            present = await self._truthy(det)
        log.info("captcha cleared — resuming")
        return True

    async def _truthy(self, js_expr):
        try:
            return bool(await self.page.evaluate(f"() => !!({js_expr})"))
        except Exception:
            return False

    # ---------- step runner ----------
    async def do(self, steps, captcha="__default__"):
        """Run a list of step dicts. Before each step, the captcha gate is checked (unless the task
        has no captcha). Returns the list of results (eval/read/has_text values; None otherwise)."""
        det = self.captcha if captcha == "__default__" else captcha
        out = []
        for i, step in enumerate(steps):
            if det is not None:
                await self.wait_for_captcha(det)
            try:
                out.append(await self.step(step))
            except Exception as e:
                log.error("step %s (%s) failed: %s", i, step.get("op"), e)
                raise
        return out

    async def step(self, s):
        op = s.get("op")
        page = self.page
        if op == "navigate":
            await page.goto(s["url"], wait_until=s.get("wait_until", "domcontentloaded"),
                            timeout=s.get("timeout", 45000))
        elif op == "wait":
            await page.wait_for_timeout(s.get("ms", 1000))
        elif op == "wait_for":
            return await self._wait_for(s)
        elif op == "click_text":
            if not await self.sess.click_text(s["text"], exact=s.get("exact", True)):
                raise RuntimeError(f"click_text: no visible element matching {s['text']!r}")
        elif op == "click":                          # real mouse click on a CSS selector
            c = await page.evaluate(_CENTER_JS, s["selector"])
            if not c:
                raise RuntimeError(f"click: selector not found/visible: {s['selector']}")
            await self.sess.human_click_xy(c["x"], c["y"])
        elif op == "click_xy":
            await self.sess.human_click_xy(s["x"], s["y"])
        elif op == "fill":
            ok = await page.evaluate(_FILL_JS, {"selector": s["selector"], "text": s["text"]})
            if not ok:
                # fall back to Playwright's own fill
                await page.fill(s["selector"], s["text"], timeout=8000)
            if s.get("submit"):
                await page.keyboard.press("Enter")
        elif op == "type":
            from playwright.async_api import TimeoutError as _PWTimeout  # noqa
            loc = page.locator(s["selector"]).first
            await self.sess.human_type(loc, s["text"])
            if s.get("submit"):
                await page.keyboard.press("Enter")
        elif op == "press":
            await page.keyboard.press(s["key"])
        elif op == "scroll":
            await page.evaluate("(y) => window.scrollBy(0, y)", s.get("y", 600))
        elif op == "jiggle_scroll":
            return await page.evaluate(_JIGGLE_JS, s.get("selector"))
        elif op == "has_text":
            body = await page.evaluate("() => document.body.innerText")
            return s["text"].lower() in (body or "").lower()
        elif op == "read":
            if s.get("selector"):
                return await page.evaluate(
                    "(sel) => { const e = document.querySelector(sel); return e ? e.innerText : null; }",
                    s["selector"])
            return await page.evaluate("() => document.body.innerText")
        elif op == "eval":
            return await page.evaluate(s["js"])
        else:
            raise ValueError(f"unknown op {op!r}")
        return None

    async def _wait_for(self, s, poll=0.4):
        deadline = time.time() + s.get("timeout", 15000) / 1000
        while time.time() < deadline:
            if "selector" in s:
                hit = await self.page.evaluate(
                    "(sel) => { const e = document.querySelector(sel); return !!(e && e.getBoundingClientRect().width); }",
                    s["selector"])
            elif "text" in s:
                body = await self.page.evaluate("() => document.body.innerText")
                hit = s["text"].lower() in (body or "").lower()
            elif "js" in s:
                hit = await self._truthy(s["js"])
            else:
                raise ValueError("wait_for needs selector|text|js")
            if hit:
                return True
            await self.page.wait_for_timeout(int(poll * 1000))
        raise RuntimeError(f"wait_for timed out: {s}")


async def run_task(steps, profile=None, captcha=None, **kw):
    """One-shot helper: start an Agent, run linear steps, return results, leave Chrome warm."""
    a = Agent(profile=profile, captcha=captcha, **kw)
    await a.start()
    try:
        return await a.do(steps)
    finally:
        await a.close()
