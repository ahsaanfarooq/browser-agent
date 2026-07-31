"""#39 (2026-07-13, peer-agent audit): recipes/browser_do had no way for step N to use a value
step N-1's response produced — the missing piece for 'create a resource, then use the ID the
server just assigned it' flows (SendPulse's create-trigger -> fetch-chain -> save-chain, a POST
whose response carries data.chain_id that a later GET/PUT needs).

Confirmed the OLD silent-failure mode directly against knowledge/recipes/test:chain_threading_probe.json
— a real fixture a peer-agent session saved while diagnosing this: step 2's URL references
{{chain_id}}, which was never in `args`, so the OLD _subst() left the literal '{{chain_id}}' text
in place with no error at all (it would have gone out URL-encoded as %7B%7Bchain_id%7D%7D).

New: a step may declare capture:{name:"$.path"} to pull a value out of its own result (evaluated
against the parsed JSON body for request/fetch ops) into a per-run `captured` scope; a LATER step
references it via {{captured.name}} (namespaced — never bare {{name}}, so it can't collide with a
same-named call-time arg). ANY unresolved placeholder ({{arg}} or {{captured.name}}) now raises
immediately instead of silently passing the literal text through — verified for both the old bug
(now fixed) and a brand new not-yet-resolvable capture reference."""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case


async def test(srv, page, t):
    # ---- unit: _json_path_get ----
    obj = {"data": {"chain_id": "abc123", "items": [{"id": 1}, {"id": 2}]}}
    found, val = srv._json_path_get(obj, "$.data.chain_id")
    await case(t, "json_path: $. prefix + dotted key", found and val == "abc123", detail=str((found, val)))
    found, val = srv._json_path_get(obj, "data.chain_id")
    await case(t, "json_path: bare dotted key (no $. prefix)", found and val == "abc123", detail=str((found, val)))
    found, val = srv._json_path_get(obj, "$.data.items[1].id")
    await case(t, "json_path: array index", found and val == 2, detail=str((found, val)))
    found, val = srv._json_path_get(obj, "$.data.nope")
    await case(t, "json_path: missing key reports found=False, not a crash", found is False, detail=str((found, val)))
    found, val = srv._json_path_get(obj, "$")
    await case(t, "json_path: bare '$' returns the whole object", found and val == obj, detail=str((found, val)))

    # ---- unit: _resolve_step ----
    step = {"op": "request", "url": "https://x/{{botId}}/chains/{{captured.chain_id}}"}
    resolved = srv._resolve_step(step, {"botId": "b1"}, {"chain_id": "c1"})
    await case(t, "_resolve_step substitutes both arg and captured in one string",
               resolved["url"] == "https://x/b1/chains/c1", detail=str(resolved))

    raised = None
    try:
        srv._resolve_step({"url": "{{captured.nope}}"}, {}, {})
    except RuntimeError as e:
        raised = str(e)
    await case(t, "_resolve_step raises (not silently passes through) for an unresolved captured.* ref",
               raised is not None and "captured.nope" in raised, detail=str(raised))

    raised2 = None
    try:
        srv._resolve_step({"url": "{{unknownArg}}"}, {"botId": "b1"}, {})
    except RuntimeError as e:
        raised2 = str(e)
    await case(t, "_resolve_step raises for an unresolved bare arg placeholder too",
               raised2 is not None and "unknownArg" in raised2, detail=str(raised2))

    # ---- integration: capture chains into a later step, via the real _run_steps/_do_step path ----
    # Monkeypatch http_request so this is deterministic and offline (no real SendPulse call needed
    # to prove the CHAINING mechanism itself — that's covered end-to-end by the real fixture below).
    import browser as browsermod
    orig = browsermod.http_request
    seen_urls = []

    async def fake_http_request(context, method, url, **kw):
        seen_urls.append(url)
        if method == "POST":
            return {"status": 201, "ok": True, "url": url, "headers": {},
                    "json": {"data": {"chain_id": "chain_xyz"}}, "body": "", "truncated": False}
        return {"status": 200, "ok": True, "url": url, "headers": {},
                "json": {"data": {"received_chain_id": url.rsplit("/", 1)[-1]}},
                "body": "", "truncated": False}

    browsermod.http_request = fake_http_request
    try:
        res = await srv._run_steps(page, [
            {"op": "request", "method": "POST", "url": "https://x/bots/{{botId}}/triggers",
             "json_body": {"keyword": "{{keyword}}"}, "capture": {"chain_id": "$.data.chain_id"}},
            {"op": "request", "method": "GET",
             "url": "https://x/bots/{{botId}}/chains/{{captured.chain_id}}"},
        ], args={"botId": "b1", "keyword": "hello"})
    finally:
        browsermod.http_request = orig

    await case(t, "chained recipe run succeeds end-to-end", res.get("ok") is True, detail=str(res))
    await case(t, "captured chain_id from step 0 flowed into step 1's URL",
               seen_urls[1] == "https://x/bots/b1/chains/chain_xyz", detail=str(seen_urls))
    await case(t, "top-level result exposes the captured scope",
               res.get("captured", {}).get("chain_id") == "chain_xyz", detail=str(res.get("captured")))

    # a capture path that doesn't match anything in the response stops the batch with a clear error
    async def fake_http_request_bad_shape(context, method, url, **kw):
        return {"status": 200, "ok": True, "url": url, "headers": {}, "json": {"unexpected": "shape"},
                "body": "", "truncated": False}
    browsermod.http_request = fake_http_request_bad_shape
    try:
        res2 = await srv._run_steps(page, [
            {"op": "request", "method": "POST", "url": "https://x/y",
             "capture": {"chain_id": "$.data.chain_id"}},
        ])
    finally:
        browsermod.http_request = orig
    await case(t, "a capture path that doesn't match the real response shape fails the step (not silent)",
               res2.get("ok") is False and "chain_id" in res2.get("error", ""), detail=str(res2))

    # ---- reproduce the EXACT old bug shape that a peer-agent session actually hit and saved to
    #      knowledge/recipes/test:chain_threading_probe.json (frozen inline copy — that fixture has
    #      since been FIXED on disk to use {{captured.chain_id}}, checked separately below) ----
    OLD_BROKEN_STEPS = [
        {"op": "request", "method": "POST",
         "url": "https://login.sendpulse.com/api/messenger-service/bots/{{botId}}/triggers",
         "json_body": {"keywords": ["{{keyword}}"], "name": "{{keyword}}"}},
        {"op": "request", "method": "GET",
         "url": "https://login.sendpulse.com/api/messenger-service/bots/{{botId}}/chains/{{chain_id}}"},
    ]
    browsermod.http_request = fake_http_request
    try:
        res3 = await srv._run_steps(page, OLD_BROKEN_STEPS, args={"botId": "b1", "keyword": "hello"})
    finally:
        browsermod.http_request = orig
    await case(t, "OLD-SHAPE unresolved {{chain_id}} now ERRORS the step (used to silently pass through)",
               res3.get("ok") is False, detail=str(res3))
    await case(t, "error message names the actual unresolved placeholder",
               "chain_id" in res3.get("error", ""), detail=str(res3.get("error")))
    # crucially: the broken URL was NEVER sent as the literal '{{chain_id}}' text
    await case(t, "the broken request was never actually fired with the literal placeholder text",
               not any("{{chain_id}}" in u or "%7B%7Bchain_id%7D%7D" in u for u in seen_urls),
               detail=str(seen_urls))

    # ---- the REAL saved fixture, now fixed to use capture + {{captured.chain_id}} — must actually
    #      run correctly end-to-end (positive check, not just "the old shape now errors") ----
    rec_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "knowledge", "recipes", "test:chain_threading_probe.json")
    await case(t, "the real fixture exists on disk", os.path.exists(rec_path), detail=rec_path)
    rec = json.load(open(rec_path))
    await case(t, "fixture step 0 now declares a capture", "capture" in rec["steps"][0], detail=str(rec["steps"][0]))
    await case(t, "fixture step 1 now uses the namespaced {{captured.chain_id}}",
               "{{captured.chain_id}}" in rec["steps"][1]["url"], detail=rec["steps"][1]["url"])

    seen_urls.clear()
    browsermod.http_request = fake_http_request
    try:
        res4 = await srv._run_steps(page, rec["steps"], args={"botId": "b1", "keyword": "hello"})
    finally:
        browsermod.http_request = orig
    await case(t, "the FIXED real fixture runs successfully end-to-end", res4.get("ok") is True, detail=str(res4))
    await case(t, "the FIXED real fixture's step 1 actually used the captured chain_id",
               seen_urls[-1].endswith("/chains/chain_xyz"), detail=str(seen_urls))


if __name__ == "__main__":
    run_server(test, load_fixture=False)
