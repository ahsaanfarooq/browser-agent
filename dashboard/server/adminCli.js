"use strict";
// Wraps admin_cli.py — the ONLY place this dashboard shells out to Python. Every profile
// action (list/create/rename/delete/wake/close) already has its safety properties reviewed
// on the Python side (e.g. close/list never call profiles.activate()); this file must not
// reimplement any of that logic, only invoke the CLI and parse its output.
const cp = require("child_process");

const PYTHON = "/root/browser-agent/venv/bin/python3";
const ADMIN_CLI = "/root/browser-agent/admin_cli.py";
const CWD = "/root/browser-agent";

function lastNonEmptyLine(text) {
  const lines = String(text).split("\n").map(l => l.trim()).filter(Boolean);
  return lines.length ? lines[lines.length - 1] : String(text).trim();
}

// #41 (2026-07-14): admin_cli.py must never be allowed to hang this promise forever. Without a
// bound, a genuinely slow invocation (system load, contention, a future bug) leaves
// viewProxy.js's ensureVnc() — and therefore the whole HTTP request driving the dashboard's View
// modal — stuck indefinitely with a blank black screen and no error surfaced anywhere.
// Reproduced live: a real `start-vnc` call once took 30+s with zero response while this had no
// timeout at all. 25s is generous enough for the slowest legitimate command (`start-vnc`'s
// 2-attempt retry in Session._start_vnc_locked(), or `wake`'s Chrome launch) while still bounding
// worst case to something a caller can catch and recover from.
const ADMIN_CLI_TIMEOUT_MS = 25000;

function runAdminCli(args) {
  return new Promise((resolve, reject) => {
    cp.execFile(PYTHON, [ADMIN_CLI, ...args], { cwd: CWD, timeout: ADMIN_CLI_TIMEOUT_MS }, (err, stdout, stderr) => {
      if (err) {
        if (err.killed) {
          reject(new Error(`admin_cli.py ${args[0]} timed out after ${ADMIN_CLI_TIMEOUT_MS}ms`));
          return;
        }
        reject(new Error(lastNonEmptyLine(stderr) || err.message));
        return;
      }
      try {
        resolve(JSON.parse(stdout));
      } catch (parseErr) {
        reject(new Error(`admin_cli.py produced invalid JSON: ${stdout.trim()}`));
      }
    });
  });
}

module.exports = { runAdminCli };
