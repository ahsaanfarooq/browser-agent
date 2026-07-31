"use strict";
// #32: in-memory, advisory-only lease tracking — records who last asked the broker for a
// profile. clear() only removes a lease if the caller matches who set it (a mismatched release
// is a silent no-op, never an error — leases are informational, never enforced). Standalone.
const assert = require("assert");
const leases = require("../leases.js");

let passed = 0, failed = 0;
function ok(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  PASS ${name}`); }
  else { failed++; console.log(`  FAIL ${name}${detail ? "  — " + detail : ""}`); }
}

function main() {
  ok("#32 get() on an unclaimed profile returns null", leases.get("nobody-yet") === null);

  leases.record("qwen-1", "qwen-bot");
  const l1 = leases.get("qwen-1");
  ok("#32 record() then get() returns the requestedBy", l1 && l1.requestedBy === "qwen-bot", JSON.stringify(l1));
  ok("#32 record() then get() includes a timestamp", l1 && typeof l1.at === "number", JSON.stringify(l1));

  leases.clear("qwen-1", "some-other-bot");
  ok("#32 clear() with a mismatched requestedBy is a no-op", leases.get("qwen-1") !== null);

  leases.clear("qwen-1", "qwen-bot");
  ok("#32 clear() with the matching requestedBy removes the lease", leases.get("qwen-1") === null);

  leases.clear("never-claimed", "anyone");
  ok("#32 clear() on a never-claimed profile does not throw", true);

  console.log(`\n${"=".repeat(48)}\ntest_leases: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
