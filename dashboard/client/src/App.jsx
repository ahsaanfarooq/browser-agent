import { useState, useEffect, useCallback } from "react";

const API = "";

const inputStyle = {
  width: "100%", padding: "11px 14px",
  background: "#0a0a0a", border: "1px solid #222",
  borderRadius: 7, color: "#e0e0e0",
  fontFamily: "'IBM Plex Mono', monospace",
  fontSize: 14, outline: "none", boxSizing: "border-box",
  transition: "border-color 0.2s",
};

const buttonStyle = (enabled) => ({
  padding: "8px 14px",
  background: enabled ? "#e2ff66" : "#141414",
  color: enabled ? "#000" : "#333",
  border: "none", borderRadius: 6,
  fontFamily: "'IBM Plex Mono', monospace",
  fontWeight: 700, fontSize: 13,
  cursor: enabled ? "pointer" : "not-allowed",
});

const statusDot = (running) => (
  <span style={{
    display: "inline-block", width: 8, height: 8, borderRadius: "50%",
    background: running ? "#00ff88" : "#666", marginRight: 8,
    boxShadow: running ? "0 0 6px #00ff88" : "none",
  }} />
);

// ── Login ─────────────────────────────────────────────────────────────────────

function LoginPage({ onLogin }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setError(""); setLoading(true);
    try {
      const r = await fetch(`${API}/api/login`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        credentials: "include", body: JSON.stringify({ password }),
      });
      const d = await r.json();
      if (r.ok) { onLogin(); } else { setError(d.error || "Login failed."); setLoading(false); }
    } catch { setError("Connection error."); setLoading(false); }
  };

  return (
    <div style={{
      minHeight: "100vh", background: "#050505",
      display: "flex", alignItems: "center", justifyContent: "center",
      fontFamily: "'IBM Plex Mono', monospace",
    }}>
      <div style={{
        width: "min(92vw, 380px)", background: "#0a0a0a",
        border: "1px solid #1c1c1c", borderRadius: 14, padding: "36px 32px",
      }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 32 }}>
          <div style={{
            width: 34, height: 34, background: "#e2ff66", borderRadius: 8,
            display: "flex", alignItems: "center", justifyContent: "center",
          }}>
            <span style={{ fontSize: 18, color: "#000", fontWeight: 900 }}>B</span>
          </div>
          <div>
            <div style={{ fontWeight: 700, fontSize: 16, color: "#e0e0e0" }}>browser-agent</div>
            <div style={{ fontSize: 11, color: "#333" }}>Sign in to continue</div>
          </div>
        </div>
        <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div>
            <label style={{ color: "#555", fontSize: 11, display: "block", marginBottom: 6 }}>PASSWORD</label>
            <input
              type="password" value={password} onChange={e => setPassword(e.target.value)}
              autoComplete="current-password" placeholder="••••••••" style={inputStyle}
            />
          </div>
          {error && (
            <div style={{
              background: "#1a0808", border: "1px solid #ff444433",
              borderRadius: 6, padding: "10px 14px", color: "#ff4444", fontSize: 12,
            }}>{error}</div>
          )}
          <button type="submit" disabled={loading || !password} style={{ ...buttonStyle(!loading && !!password), marginTop: 4, padding: "12px 0" }}>
            {loading ? "Signing in..." : "Sign In →"}
          </button>
        </form>
      </div>
    </div>
  );
}

// ── Modals ─────────────────────────────────────────────────────────────────────

function Modal({ title, onClose, children }) {
  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.8)",
      display: "flex", alignItems: "center", justifyContent: "center",
      zIndex: 1000, backdropFilter: "blur(4px)",
    }}>
      <div style={{
        background: "#0f0f0f", border: "1px solid #222", borderRadius: 12,
        width: "min(92vw, 480px)", fontFamily: "'IBM Plex Mono', monospace",
      }}>
        <div style={{
          display: "flex", justifyContent: "space-between", alignItems: "center",
          padding: "16px 20px", borderBottom: "1px solid #1e1e1e",
        }}>
          <span style={{ color: "#e0e0e0", fontWeight: 600 }}>{title}</span>
          <button onClick={onClose} style={{ background: "none", border: "none", color: "#666", fontSize: 20, cursor: "pointer", lineHeight: 1 }}>×</button>
        </div>
        <div style={{ padding: 20 }}>{children}</div>
      </div>
    </div>
  );
}

function CreateProfileModal({ onClose, onCreated }) {
  const [name, setName] = useState("");
  const [proxy, setProxy] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError("");
    const r = await fetch(`${API}/api/profiles`, {
      method: "POST", headers: { "Content-Type": "application/json" }, credentials: "include",
      body: JSON.stringify({ name, proxy: proxy || undefined }),
    });
    const d = await r.json();
    if (r.ok) { onCreated(); onClose(); } else { setError(d.error || "Create failed."); setBusy(false); }
  };

  return (
    <Modal title="Create profile" onClose={onClose}>
      <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <div>
          <label style={{ color: "#555", fontSize: 11, display: "block", marginBottom: 6 }}>NAME</label>
          <input value={name} onChange={e => setName(e.target.value)} style={inputStyle} placeholder="e.g. client-account" />
        </div>
        <div>
          <label style={{ color: "#555", fontSize: 11, display: "block", marginBottom: 6 }}>PROXY (optional)</label>
          <input value={proxy} onChange={e => setProxy(e.target.value)} style={inputStyle} placeholder="socks5://..." />
        </div>
        {error && <div style={{ background: "#1a0808", border: "1px solid #ff444433", borderRadius: 6, padding: "10px 14px", color: "#ff4444", fontSize: 12 }}>{error}</div>}
        <button type="submit" disabled={busy || !name} style={{ ...buttonStyle(!busy && !!name), marginTop: 4, padding: "10px 0" }}>
          {busy ? "Creating..." : "Create"}
        </button>
      </form>
    </Modal>
  );
}

function RenameProfileModal({ name, onClose, onRenamed }) {
  const [newName, setNewName] = useState(name);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError("");
    const r = await fetch(`${API}/api/profiles/${encodeURIComponent(name)}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, credentials: "include",
      body: JSON.stringify({ newName }),
    });
    const d = await r.json();
    if (r.ok) { onRenamed(); onClose(); } else { setError(d.error || "Rename failed."); setBusy(false); }
  };

  return (
    <Modal title={`Rename ${name}`} onClose={onClose}>
      <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <input value={newName} onChange={e => setNewName(e.target.value)} style={inputStyle} />
        {error && <div style={{ background: "#1a0808", border: "1px solid #ff444433", borderRadius: 6, padding: "10px 14px", color: "#ff4444", fontSize: 12 }}>{error}</div>}
        <button type="submit" disabled={busy || !newName} style={{ ...buttonStyle(!busy && !!newName), marginTop: 4, padding: "10px 0" }}>
          {busy ? "Renaming..." : "Rename"}
        </button>
      </form>
    </Modal>
  );
}

function DeleteConfirmModal({ name, onClose, onDeleted }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const confirm = async () => {
    setBusy(true); setError("");
    const r = await fetch(`${API}/api/profiles/${encodeURIComponent(name)}`, { method: "DELETE", credentials: "include" });
    const d = await r.json();
    if (r.ok) { onDeleted(); onClose(); } else { setError(d.error || "Delete failed."); setBusy(false); }
  };

  return (
    <Modal title={`Delete ${name}?`} onClose={onClose}>
      <p style={{ color: "#aaa", fontSize: 13, marginBottom: 16 }}>
        This permanently removes the profile's on-disk Chrome data (cookies, logins). This cannot be undone.
      </p>
      {error && <div style={{ background: "#1a0808", border: "1px solid #ff444433", borderRadius: 6, padding: "10px 14px", color: "#ff4444", fontSize: 12, marginBottom: 12 }}>{error}</div>}
      <div style={{ display: "flex", gap: 10 }}>
        <button onClick={onClose} style={{ ...buttonStyle(true), background: "#141414", color: "#aaa", flex: 1 }}>Cancel</button>
        <button onClick={confirm} disabled={busy} style={{ ...buttonStyle(!busy), background: "#ff4444", color: "#000", flex: 1 }}>
          {busy ? "Deleting..." : "Delete"}
        </button>
      </div>
    </Modal>
  );
}

function ViewerModal({ name, onClose }) {
  // noVNC's default UI builds its WebSocket URL as ws://<host>:<port>/<path>, where <path>
  // defaults to "websockify" — it has NO awareness of the page's own URL prefix, so without
  // this explicit override every profile's viewer would try to connect to /websockify at the
  // dashboard's ROOT instead of /view/<name>/websockify, which is the only path viewProxy
  // actually resolves per-profile. Confirmed via /usr/share/novnc/app/ui.js's connect() and
  // webutil.js's getQueryVar (reads the `path` query param, used verbatim in the ws:// URL).
  const wsPath = encodeURIComponent(`view/${name}/websockify`);
  const src = `/view/${encodeURIComponent(name)}/vnc.html?autoconnect=1&resize=scale&view_only=false&reconnect=true&path=${wsPath}`;
  return (
    <div style={{ position: "fixed", inset: 0, background: "#000", zIndex: 1000, display: "flex", flexDirection: "column" }}>
      <div style={{
        display: "flex", justifyContent: "space-between", alignItems: "center",
        padding: "10px 16px", background: "#0a0a0a", borderBottom: "1px solid #1c1c1c",
        fontFamily: "'IBM Plex Mono', monospace",
      }}>
        <span style={{ color: "#e0e0e0", fontSize: 13 }}>Viewing: {name}</span>
        <button onClick={onClose} style={{ background: "none", border: "none", color: "#666", fontSize: 22, cursor: "pointer", lineHeight: 1 }}>×</button>
      </div>
      <iframe src={src} style={{ flex: 1, border: 0, background: "#000" }} title={`live view of ${name}`} />
    </div>
  );
}

// ── Dashboard ────────────────────────────────────────────────────────────────

function Dashboard({ onLogout }) {
  const [profiles, setProfiles] = useState({});
  const [modal, setModal] = useState(null); // { type: 'create'|'rename'|'delete'|'view', name? }

  const refresh = useCallback(async () => {
    const r = await fetch(`${API}/api/profiles`, { credentials: "include" });
    if (r.status === 401) { onLogout(); return; }
    setProfiles(await r.json());
  }, [onLogout]);

  useEffect(() => {
    refresh();
    const iv = setInterval(refresh, 5000);
    return () => clearInterval(iv);
  }, [refresh]);

  const wake = async (name) => {
    await fetch(`${API}/api/profiles/${encodeURIComponent(name)}/wake`, { method: "POST", credentials: "include" });
    refresh();
  };
  const close = async (name) => {
    await fetch(`${API}/api/profiles/${encodeURIComponent(name)}/close`, { method: "POST", credentials: "include" });
    refresh();
  };

  return (
    <div style={{ minHeight: "100vh", background: "#050505", fontFamily: "'IBM Plex Mono', monospace", color: "#e0e0e0", padding: 32 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 24 }}>
        <div style={{ fontSize: 18, fontWeight: 700 }}>browser-agent — profiles</div>
        <div style={{ display: "flex", gap: 10 }}>
          <button onClick={() => setModal({ type: "create" })} style={buttonStyle(true)}>+ New profile</button>
          <button onClick={onLogout} style={{ ...buttonStyle(true), background: "#141414", color: "#aaa" }}>Log out</button>
        </div>
      </div>

      <div style={{ background: "#0a0a0a", border: "1px solid #1c1c1c", borderRadius: 12, overflow: "hidden" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
          <thead>
            <tr style={{ borderBottom: "1px solid #1c1c1c", textAlign: "left" }}>
              {["", "Name", "Index", "Status", "Actions"].map(h => (
                <th key={h} style={{ padding: "12px 16px", color: "#555", fontWeight: 600, fontSize: 11 }}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Object.entries(profiles).map(([name, info]) => (
              <tr key={name} style={{ borderBottom: "1px solid #141414" }}>
                <td style={{ padding: "12px 16px" }}>{statusDot(info.running)}</td>
                <td style={{ padding: "12px 16px", color: info.active ? "#e2ff66" : "#e0e0e0" }}>{name}</td>
                <td style={{ padding: "12px 16px", color: "#666" }}>{info.index}</td>
                <td style={{ padding: "12px 16px", color: info.running ? "#00ff88" : "#666" }}>{info.running ? "running" : "idle"}</td>
                <td style={{ padding: "12px 16px", display: "flex", gap: 8 }}>
                  {info.running
                    ? <button onClick={() => setModal({ type: "view", name })} style={{ ...buttonStyle(true), padding: "6px 10px", fontSize: 12 }}>View</button>
                    : <button onClick={() => wake(name)} style={{ ...buttonStyle(true), padding: "6px 10px", fontSize: 12 }}>Wake</button>}
                  {info.running && <button onClick={() => close(name)} style={{ ...buttonStyle(true), background: "#141414", color: "#aaa", padding: "6px 10px", fontSize: 12 }}>Close</button>}
                  <button onClick={() => setModal({ type: "rename", name })} style={{ ...buttonStyle(true), background: "#141414", color: "#aaa", padding: "6px 10px", fontSize: 12 }}>Rename</button>
                  <button onClick={() => setModal({ type: "delete", name })} style={{ ...buttonStyle(true), background: "#1a0808", color: "#ff4444", padding: "6px 10px", fontSize: 12 }}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {modal?.type === "create" && <CreateProfileModal onClose={() => setModal(null)} onCreated={refresh} />}
      {modal?.type === "rename" && <RenameProfileModal name={modal.name} onClose={() => setModal(null)} onRenamed={refresh} />}
      {modal?.type === "delete" && <DeleteConfirmModal name={modal.name} onClose={() => setModal(null)} onDeleted={refresh} />}
      {modal?.type === "view" && <ViewerModal name={modal.name} onClose={() => setModal(null)} />}
    </div>
  );
}

// ── App ──────────────────────────────────────────────────────────────────────

export default function App() {
  const [authed, setAuthed] = useState(null); // null = loading

  useEffect(() => {
    fetch(`${API}/api/session`, { credentials: "include" })
      .then(r => r.json()).then(d => setAuthed(!!d.authenticated))
      .catch(() => setAuthed(false));
  }, []);

  const logout = async () => {
    await fetch(`${API}/api/logout`, { method: "POST", credentials: "include" });
    setAuthed(false);
  };

  if (authed === null) return null;
  return authed ? <Dashboard onLogout={logout} /> : <LoginPage onLogin={() => setAuthed(true)} />;
}
