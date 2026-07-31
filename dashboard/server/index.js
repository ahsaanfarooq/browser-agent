"use strict";
const express = require("express");
const cors = require("cors");
const path = require("path");
const crypto = require("crypto");
const session = require("express-session");
const rateLimit = require("express-rate-limit");
const viewProxy = require("./viewProxy.js");

const DASHBOARD_PASSWORD = process.env.DASHBOARD_PASSWORD;
if (!DASHBOARD_PASSWORD) {
  console.error("DASHBOARD_PASSWORD is not set — refusing to start an admin dashboard with no password.");
  process.exit(1);
}

const PORT = Number(process.env.VIEWER_PORT) || 4021;
const SESSION_SECRET = process.env.SESSION_SECRET || crypto.randomBytes(32).toString("hex");

const app = express();

app.use(cors({ origin: false }));
app.use(express.json());

const sessionMiddleware = session({
  secret: SESSION_SECRET,
  resave: false,
  saveUninitialized: false,
  cookie: { httpOnly: true, sameSite: "strict", maxAge: 8 * 60 * 60 * 1000 },
});
app.use(sessionMiddleware);

function requireAuth(req, res, next) {
  if (req.session && req.session.authenticated) return next();
  res.status(401).json({ error: "not authenticated" });
}

const BROKER_TOKEN = process.env.BROKER_TOKEN || null;

function requireBrokerAuth(req, res, next) {
  if (!BROKER_TOKEN) {
    res.status(503).json({ error: "broker API disabled — BROKER_TOKEN not configured" });
    return;
  }
  const given = Buffer.from(req.get("authorization") || "");
  const expected = Buffer.from(`Bearer ${BROKER_TOKEN}`);
  if (given.length !== expected.length || !crypto.timingSafeEqual(given, expected)) {
    res.status(401).json({ error: "invalid broker token" });
    return;
  }
  next();
}

const loginLimiter = rateLimit({
  windowMs: 15 * 60 * 1000,
  max: 10,
  standardHeaders: true,
  legacyHeaders: false,
  message: { error: "Too many login attempts. Try again in 15 minutes." },
});

app.post("/api/login", loginLimiter, (req, res) => {
  const given = Buffer.from(String(req.body.password || ""));
  const expected = Buffer.from(DASHBOARD_PASSWORD);
  const match = given.length === expected.length && crypto.timingSafeEqual(given, expected);
  if (!match) {
    res.status(401).json({ error: "invalid password" });
    return;
  }
  req.session.authenticated = true;
  res.json({ ok: true });
});

app.post("/api/logout", (req, res) => {
  req.session.destroy(() => res.json({ ok: true }));
});

app.get("/api/session", (req, res) => {
  res.json({ authenticated: !!(req.session && req.session.authenticated) });
});

app.use("/api/profiles", requireAuth, require("./routes/profiles"));
app.use("/broker/profiles", requireBrokerAuth, require("./routes/broker.js"));

app.get("/view/:name/*", requireAuth, viewProxy.handleRequest);

app.use(express.static(path.join(__dirname, "../client/build")));

app.get("*", (req, res) => {
  res.sendFile(path.join(__dirname, "../client/build/index.html"));
});

module.exports = app;
module.exports.sessionMiddleware = sessionMiddleware;

if (require.main === module) {
  const server = app.listen(PORT, "0.0.0.0", () => {
    console.log(`browser-agent dashboard: 0.0.0.0:${PORT}`);
  });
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
}
