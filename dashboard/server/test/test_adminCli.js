"use strict";
// #2: adminCli.js must call child_process.execFile with the right args, resolve parsed JSON on
// success, and reject with a clean message (last non-empty stderr line) on nonzero exit or
// invalid JSON. Mocks child_process.execFile directly — never spawns the real admin_cli.py or
// touches real Chrome/profiles. Standalone.
const assert = require("assert");
const cp = require("child_process");
const adminCli = require("../adminCli.js");

let passed = 0, failed = 0;
function ok(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  PASS ${name}`); }
  else { failed++; console.log(`  FAIL ${name}${detail ? "  — " + detail : ""}`); }
}

async function main() {
  const origExecFile = cp.execFile;

  // --- success: valid JSON stdout resolves ---
  cp.execFile = (bin, args, opts, cb) => {
    cb(null, JSON.stringify({ ok: true, echoedArgs: args }), "");
  };
  const result = await adminCli.runAdminCli(["list"]);
  ok("#2 resolves parsed JSON on success", result.ok === true, JSON.stringify(result));
  ok("#2 passes admin_cli.py's exact absolute path as the first arg to execFile",
     result.echoedArgs[0] === "/root/browser-agent/admin_cli.py", JSON.stringify(result.echoedArgs));
  ok("#2 passes the given CLI args through after the script path",
     JSON.stringify(result.echoedArgs.slice(1)) === '["list"]', JSON.stringify(result.echoedArgs));

  // --- nonzero exit: rejects with stderr's last non-empty line ---
  cp.execFile = (bin, args, opts, cb) => {
    const err = new Error("Command failed");
    cb(err, "", "Traceback (most recent call last):\n  File ...\nKeyError: \"unknown profile 'x'\"\n");
  };
  let caught = null;
  try { await adminCli.runAdminCli(["rename", "x", "y"]); } catch (e) { caught = e; }
  ok("#2 rejects on nonzero exit", caught !== null);
  ok("#2 rejection message is the last non-empty stderr line, not the full traceback",
     caught && caught.message === "KeyError: \"unknown profile 'x'\"", caught && caught.message);

  // --- invalid JSON stdout: rejects with a clear parse-error message, does not throw unhandled ---
  cp.execFile = (bin, args, opts, cb) => {
    cb(null, "not valid json{{{", "");
  };
  let caught2 = null;
  try { await adminCli.runAdminCli(["list"]); } catch (e) { caught2 = e; }
  ok("#2 rejects cleanly on invalid JSON stdout (no unhandled throw)", caught2 !== null);
  ok("#2 invalid-JSON rejection message mentions the bad output",
     caught2 && caught2.message.includes("not valid json"), caught2 && caught2.message);

  // --- #41 (2026-07-14): a hung admin_cli.py (system load, a stuck flock, whatever) must not
  // hang the caller forever — runAdminCli() must pass a bounded `timeout` to execFile so Node
  // kills the child and the promise rejects instead of leaving viewProxy.js's ensureVnc()
  // (and therefore the whole dashboard HTTP request) stuck indefinitely with a blank screen and
  // no error. Reproduced live: a real start-vnc call once took 30+s with zero response while
  // runAdminCli had no timeout at all.
  let sawTimeoutOption = null;
  cp.execFile = (bin, args, opts, cb) => {
    sawTimeoutOption = opts && opts.timeout;
    const err = new Error("Command failed");
    err.killed = true;
    err.signal = "SIGTERM";
    cb(err, "", "");
  };
  let caught3 = null;
  try { await adminCli.runAdminCli(["start-vnc", "somewhere"]); } catch (e) { caught3 = e; }
  ok("#41 passes a bounded numeric timeout option to execFile (not undefined/0/Infinity)",
     typeof sawTimeoutOption === "number" && sawTimeoutOption > 0 && sawTimeoutOption < Infinity,
     String(sawTimeoutOption));
  ok("#41 rejects cleanly (does not hang / throw unhandled) when execFile reports a killed-by-timeout child",
     caught3 !== null, String(caught3));

  cp.execFile = origExecFile;

  console.log(`\n${"=".repeat(48)}\ntest_adminCli: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
