"use strict";
// In-memory, advisory-only record of "who last asked the broker for this profile." Never
// enforced — nothing blocks two consumers from driving the same profile's Chrome at once (see
// Phase 3 design spec §2.2). Resets on dashboard restart; that's an accepted trade-off, same as
// Phase 1's "last active" being advisory-only.
const leases = new Map();

function record(name, requestedBy) {
  leases.set(name, { requestedBy, at: Date.now() });
}

function clear(name, requestedBy) {
  const l = leases.get(name);
  if (l && l.requestedBy === requestedBy) leases.delete(name);
}

function get(name) {
  return leases.get(name) || null;
}

module.exports = { record, clear, get };
