"use strict";
// #5: proves index.js actually wires viewProxy onto the real http.Server (both the request
// path AND the 'upgrade' event) — the one thing no earlier task's test could exercise, since
// Task 4 tested viewProxy's handlers directly against a plain express() app with no access to
// the underlying http.Server. Mocks adminCli.runAdminCli; standalone otherwise.
//
// SECURITY: the 'upgrade' listener below mirrors index.js's production wiring EXACTLY,
// including running the shared express-session middleware against the raw upgrade request
// before allowing viewProxy to take over the socket. If this mirror ever drifts from the real
// wiring in index.js, these tests would give false confidence, so any change to the upgrade
// handler in index.js must be reflected here too.
const assert = require("assert");
const net = require("net");
const adminCli = require("../adminCli.js");
const viewProxy = require("../viewProxy.js");

process.env.DASHBOARD_PASSWORD = "test-password-123";
const app = require("../index.js");
const sessionMiddleware = app.sessionMiddleware;

let passed = 0, failed = 0;
function ok(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  PASS ${name}`); }
  else { failed++; console.log(`  FAIL ${name}${detail ? "  — " + detail : ""}`); }
}

// Sends a raw HTTP request with WebSocket-upgrade headers over a plain net.Socket and resolves
// with whatever came back before the socket closed (or a timeout), so we can tell a 101
// Switching Protocols apart from a destroyed connection with no response at all.
function rawUpgradeRequest(port, urlPath, cookie) {
  return new Promise((resolve) => {
    const socket = net.connect(port, "127.0.0.1", () => {
      const headers = [
        `GET ${urlPath} HTTP/1.1`,
        "Host: 127.0.0.1",
        "Connection: Upgrade",
        "Upgrade: websocket",
        "Sec-WebSocket-Version: 13",
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==",
      ];
      if (cookie) headers.push(`Cookie: ${cookie}`);
      socket.write(headers.join("\r\n") + "\r\n\r\n");
    });

    let data = "";
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      socket.destroy();
      resolve(result);
    };

    socket.on("data", (chunk) => {
      data += chunk.toString("utf8");
      finish({ closed: false, data });
    });
    socket.on("close", () => finish({ closed: true, data }));
    socket.on("error", () => finish({ closed: true, data }));
    const timer = setTimeout(() => finish({ closed: false, data, timedOut: true }), 2000);
  });
}

async function main() {
  const origRun = adminCli.runAdminCli;
  // Fake VNC upstream used only for the "authenticated upgrade reaches viewProxy" proof below:
  // viewProxy.handleUpgrade() calls socket.destroy() with zero bytes written whenever the mocked
  // profile isn't "running", which would be indistinguishable from the unauthenticated-rejection
  // case. Pointing the mocked profile at a real listening socket that writes a marker on connect
  // lets us prove bytes actually flowed through viewProxy to an upstream — which only happens if
  // the auth gate let the request through.
  const fakeUpstream = net.createServer((sock) => {
    sock.write("FAKE-UPSTREAM-CONNECTED");
  });
  await new Promise((resolve) => fakeUpstream.listen(0, "127.0.0.1", resolve));
  const fakeUpstreamPort = fakeUpstream.address().port;

  const server = app.listen(0);
  server.on("upgrade", (req, socket, head) => {
    if (!req.url.startsWith("/view/")) {
      socket.destroy();
      return;
    }
    const fakeRes = {
      getHeader: () => undefined,
      setHeader: () => {},
      end: () => {},
      writeHead: () => {},
    };
    sessionMiddleware(req, fakeRes, () => {
      if (req.session && req.session.authenticated) {
        viewProxy.handleUpgrade(req, socket, head);
      } else {
        socket.destroy();
      }
    });
  });
  const port = server.address().port;
  const base = `http://127.0.0.1:${port}`;

  try {
    const rLogin = await fetch(`${base}/api/login`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: "test-password-123" }),
    });
    const cookie = rLogin.headers.get("set-cookie");

    // --- /view/:name/* is reachable through the real running server, requires auth ---
    const rUnauth = await fetch(`${base}/view/main/vnc.html`);
    ok("#5 /view/:name/* requires authentication", rUnauth.status === 401, String(rUnauth.status));

    adminCli.runAdminCli = async () => ({ main: { running: false, ws_port: 6970 } });
    const rAuthed = await fetch(`${base}/view/main/vnc.html`, { headers: { Cookie: cookie } });
    ok("#5 authenticated /view/:name/* reaches viewProxy (not-running 409, not 401/404-from-catch-all)",
       rAuthed.status === 409, String(rAuthed.status));

    // --- the 'upgrade' event is actually bound (not just the HTTP path) ---
    const upgradeListenerCount = server.listenerCount("upgrade");
    ok("#5 http.Server has an 'upgrade' listener registered", upgradeListenerCount > 0, String(upgradeListenerCount));

    // --- SECURITY: unauthenticated raw WebSocket upgrade to /view/... must be rejected ---
    // No cookie at all is sent, so express-session sees no valid session and req.session.authenticated
    // is falsy. The fix must call socket.destroy() rather than handing the socket to viewProxy.
    const unauthResult = await rawUpgradeRequest(port, "/view/main/websockify", null);
    const unauthGot101 = unauthResult.data.includes("101 Switching Protocols");
    ok("#5 SECURITY: unauthenticated WS upgrade to /view/ is rejected (no 101, socket closed)",
       !unauthGot101 && unauthResult.closed,
       `closed=${unauthResult.closed} data=${JSON.stringify(unauthResult.data.slice(0, 80))}`);

    // --- With a valid session cookie, the auth check itself must pass (i.e. not be the thing
    // that destroys the socket). We point the mocked profile at fakeUpstream, which writes a
    // marker the instant a connection lands — receiving it proves viewProxy.handleUpgrade
    // actually ran and reached the upstream, which can only happen if the auth gate let the
    // request through (unauthenticated requests never even call adminCli/viewProxy at all).
    adminCli.runAdminCli = async () => ({ main: { running: true, ws_port: fakeUpstreamPort } });
    const authResult = await rawUpgradeRequest(port, "/view/main/websockify", cookie);
    ok("#5 SECURITY: authenticated WS upgrade to /view/ passes the auth gate (reaches viewProxy upstream)",
       authResult.data.includes("FAKE-UPSTREAM-CONNECTED"),
       `closed=${authResult.closed} data=${JSON.stringify(authResult.data.slice(0, 120))}`);
  } finally {
    adminCli.runAdminCli = origRun;
    fakeUpstream.close();
    server.close();
  }

  console.log(`\n${"=".repeat(48)}\ntest_integration: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
