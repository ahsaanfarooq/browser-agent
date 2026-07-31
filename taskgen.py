"""Compile a self-contained, single-file browser task from the canonical template.

Injects the per-site delta (profile, captcha gate, the do() choreography, the status classifier)
into templates/standalone.py.tmpl and writes ONE portable .py file (zero browser-agent imports).
Used by the MCP tool browser_compile_task and callable directly.
"""
import os, re, json, textwrap, py_compile
import config

TEMPLATE = os.path.join(config.BASE, "templates", "standalone.py.tmpl")
TASKS_DIR = os.path.join(config.BASE, "tasks")


def _indent(code, spaces=8):
    """Re-indent a body of code to `spaces`, normalizing the caller's own indentation first."""
    body = textwrap.dedent(code).strip("\n")
    if not body.strip():
        body = "raise NotImplementedError"
    pad = " " * spaces
    return "\n".join((pad + ln) if ln.strip() else "" for ln in body.split("\n"))


def compile_task(name, do_body, classify_body, profile_dir, proxy, captcha=None,
                 captcha_timeout=70, extra="", out_path=None):
    """Fill the template and write a standalone task file. Returns {path, ok, error?}.

    name           : human label (also used for the default filename)
    do_body        : Python source for `async def do(self, item)` — the choreography (uses self.* helpers)
    classify_body  : Python source for `def classify(self, signals)` — reads this site's status
    profile_dir    : absolute path to the logged-in Chrome profile to drive
    proxy          : proxy URL ("" = direct; never for logged-in accounts)
    captcha        : JS expression string that is TRUE while a captcha blocks us, or None
    captcha_timeout: seconds to wait for a human to clear a captcha
    extra          : optional module-level constants/helpers block
    out_path       : where to write (default tasks/<slug>.py)
    """
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_").lower() or "task"
    if not out_path:
        out_path = os.path.join(TASKS_DIR, slug + ".py")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    with open(TEMPLATE) as f:
        tmpl = f.read()

    cap_repr = "None" if not captcha else "r" + json.dumps(captcha).replace('\\\\', '\\')
    if captcha:
        # keep the JS readable as a raw triple-ish string; json.dumps escaping is safe for exec
        cap_repr = "r'''" + captcha.replace("'''", "\\'\\'\\'") + "'''"

    filled = (tmpl
              .replace("@@NAME@@", name)
              .replace("@@MODULE@@", slug)
              .replace("@@FILE@@", os.path.basename(out_path))
              .replace("@@PROFILE_DIR@@", profile_dir)
              .replace("@@PROXY@@", proxy or "")
              .replace("@@CAPTCHA_DETECTOR@@", cap_repr)
              .replace("@@CAPTCHA_TIMEOUT@@", str(int(captcha_timeout)))
              .replace("@@EXTRA@@", extra or "")
              .replace("@@DO_BODY@@", _indent(do_body, 8))
              .replace("@@CLASSIFY_BODY@@", _indent(classify_body, 8)))

    with open(out_path, "w") as f:
        f.write(filled)

    try:
        py_compile.compile(out_path, doraise=True)
        return {"ok": True, "path": out_path, "name": name}
    except py_compile.PyCompileError as e:
        return {"ok": False, "path": out_path, "error": str(e)}
