import { FormEvent, ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api, getCsrfToken, setCsrfToken, websocketUrl } from "./api";
import WebRtcPlayer from "./components/WebRtcPlayer";
import { formatValue } from "./format";
import type { DashboardConfig, StreamStatus, Telemetry, User, ViewerLease } from "./types";

const emptyTelemetry: Telemetry = {
  connection: "not_configured",
  last_message_at: null,
  latitude: null,
  longitude: null,
  altitude_m: null,
  relative_altitude_m: null,
  ground_speed_mps: null,
  heading_deg: null,
  battery_percent: null,
  flight_mode: null,
  armed: null,
  gps_fix: null,
  satellites: null,
  trail: [],
};

type AdminUser = { id: string; username: string; role: string; disabled: boolean };
type HistoryEvent = { id: number; event: string; detail: string; created_at: number; username: string | null };
type AdminSession = { id: string; user_id: string; username: string; role: string; created_at: number; expires_at: number; active_viewers: number };

function Badge({ children, tone = "neutral" }: { children: ReactNode; tone?: "neutral" | "good" | "warn" | "bad" }) {
  const tones = {
    neutral: "border-line text-muted",
    good: "border-signal/40 text-signal",
    warn: "border-amber-400/40 text-amber-300",
    bad: "border-rose-400/40 text-rose-300",
  };
  return <span className={`inline-flex items-center gap-2 border px-2 py-1 font-mono text-[10px] uppercase tracking-[0.16em] ${tones[tone]}`}>{children}</span>;
}

function Metric({ label, value, unit, accent = false, compact = false }: { label: string; value: string; unit?: string; accent?: boolean; compact?: boolean }) {
  return (
    <div className="min-w-0 border-l border-line pl-4">
      <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted">{label}</div>
      <div className={`mt-1 break-words font-display leading-tight ${compact ? "text-xl sm:text-2xl" : "text-3xl"} ${accent ? "text-signal" : "text-white"}`}>
        {value}<span className="ml-1 font-sans text-xs text-muted">{unit}</span>
      </div>
    </div>
  );
}

function Login({ onLogin }: { onLogin: (user: User, csrf: string) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const result = await api<{ user: User; csrf_token: string }>("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      });
      onLogin(result.user, result.csrf_token);
      setCsrfToken(result.csrf_token);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to sign in");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="grid min-h-screen place-items-center px-4 py-10">
      <div className="w-full max-w-md border border-line bg-panel p-8 shadow-2xl shadow-black/30">
        <div className="mb-8 flex items-center gap-3">
          <div className="grid h-10 w-10 place-items-center border border-signal/40 text-signal">◈</div>
          <div>
            <div className="font-display text-2xl uppercase tracking-wide text-white">UAV Live Monitor</div>
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted">Secure operator access</div>
          </div>
        </div>
        <form onSubmit={submit} className="space-y-5">
          <label className="block text-xs text-muted">
            Username
            <input autoComplete="username" required value={username} onChange={(event) => setUsername(event.target.value)} className="mt-2 w-full border border-line bg-ink px-3 py-3 text-white outline-none focus:border-signal" />
          </label>
          <label className="block text-xs text-muted">
            Password
            <input type="password" autoComplete="current-password" required value={password} onChange={(event) => setPassword(event.target.value)} className="mt-2 w-full border border-line bg-ink px-3 py-3 text-white outline-none focus:border-signal" />
          </label>
          {error && <p role="alert" className="border border-rose-400/30 bg-rose-950/30 p-3 text-sm text-rose-200">{error}</p>}
          <button disabled={busy} className="w-full bg-signal px-4 py-3 font-mono text-xs font-bold uppercase tracking-[0.16em] text-ink disabled:opacity-60">
            {busy ? "Authenticating…" : "Sign in"}
          </button>
        </form>
        <p className="mt-6 border-t border-line pt-4 text-xs leading-relaxed text-muted">Accounts are provisioned by a system administrator. Public registration is disabled.</p>
      </div>
    </main>
  );
}

function AdminPanel({ onClose }: { onClose: () => void }) {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [events, setEvents] = useState<HistoryEvent[]>([]);
  const [sessions, setSessions] = useState<AdminSession[]>([]);
  const [config, setConfig] = useState({ title: "UAV Live Monitor", city: "", state: "" });
  const [newUser, setNewUser] = useState({ username: "", password: "", role: "operator" });
  const [resetPasswords, setResetPasswords] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState("");

  const refresh = useCallback(async () => {
    const [userResult, eventResult, sessionResult, configResult] = await Promise.all([
      api<{ users: AdminUser[] }>("/api/admin/users"),
      api<{ events: HistoryEvent[] }>("/api/admin/history"),
      api<{ sessions: AdminSession[] }>("/api/admin/sessions"),
      api<typeof config & { video_path: string; video_configured: boolean; mediamtx_health_configured: boolean; mavlink_configured: boolean; notifications_configured: boolean; viewer_limit: number }>("/api/admin/config"),
    ]);
    setUsers(userResult.users);
    setEvents(eventResult.events);
    setSessions(sessionResult.sessions);
    setConfig({ title: configResult.title, city: configResult.city, state: configResult.state });
  }, []);

  useEffect(() => {
    refresh().catch((error: unknown) => setNotice(error instanceof Error ? error.message : "Unable to load admin data"));
  }, [refresh]);

  async function createUser(event: FormEvent) {
    event.preventDefault();
    setNotice("");
    try {
      await api("/api/admin/users", { method: "POST", body: JSON.stringify(newUser) });
      setNewUser({ username: "", password: "", role: "operator" });
      await refresh();
      setNotice("Account created.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Unable to create account");
    }
  }

  async function saveConfig(event: FormEvent) {
    event.preventDefault();
    try {
      await api("/api/admin/config", { method: "PUT", body: JSON.stringify(config) });
      setNotice("Dashboard settings saved.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Unable to save settings");
    }
  }

  async function toggleUser(user: AdminUser) {
    try {
      await api(`/api/admin/users/${user.id}`, { method: "PATCH", body: JSON.stringify({ disabled: !user.disabled }) });
      await refresh();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Unable to update account");
    }
  }

  async function resetPassword(user: AdminUser) {
    try {
      await api(`/api/admin/users/${user.id}/password`, {
        method: "PUT",
        body: JSON.stringify({ password: resetPasswords[user.id] }),
      });
      setResetPasswords((current) => ({ ...current, [user.id]: "" }));
      await refresh();
      setNotice(`Password reset; existing sessions for ${user.username} were revoked.`);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Unable to reset password");
    }
  }

  async function revokeSession(session: AdminSession) {
    try {
      await api(`/api/admin/sessions/${session.id}`, { method: "DELETE" });
      await refresh();
      setNotice(`Session for ${session.username} revoked.`);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Unable to revoke session");
    }
  }

  return (
    <div className="fixed inset-0 z-[1000] overflow-y-auto bg-ink/95 p-4 backdrop-blur sm:p-8">
      <div className="mx-auto max-w-5xl">
        <div className="mb-6 flex items-center justify-between border-b border-line pb-4">
          <div><p className="eyebrow">Control plane</p><h2 className="font-display text-3xl uppercase text-white">Administration</h2></div>
          <button onClick={onClose} className="border border-line px-4 py-2 font-mono text-xs uppercase text-muted hover:text-white">Close</button>
        </div>
        {notice && <p role="status" className="mb-4 border border-signal/30 bg-signal/5 p-3 text-sm text-signal">{notice}</p>}
        <div className="grid gap-6 lg:grid-cols-2">
          <section className="panel">
            <h3 className="section-title">Provision account</h3>
            <form onSubmit={createUser} className="space-y-3">
              <input required minLength={3} pattern="[A-Za-z0-9._-]+" placeholder="Username" value={newUser.username} onChange={(event) => setNewUser({ ...newUser, username: event.target.value })} className="form-field" />
              <input required minLength={12} type="password" placeholder="Temporary password (12+ characters)" value={newUser.password} onChange={(event) => setNewUser({ ...newUser, password: event.target.value })} className="form-field" />
              <select value={newUser.role} onChange={(event) => setNewUser({ ...newUser, role: event.target.value })} className="form-field"><option value="operator">Operator</option><option value="viewer">Viewer</option><option value="admin">Administrator</option></select>
              <button className="action-button">Create account</button>
            </form>
            <div className="mt-6 divide-y divide-line">
              {users.map((user) => <div key={user.id} className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm">
                <div><span className="text-white">{user.username}</span><span className="ml-2 font-mono text-[10px] uppercase text-muted">{user.role}</span>{user.disabled && <Badge tone="bad">Disabled</Badge>}</div>
                <button onClick={() => toggleUser(user)} className="text-xs text-muted hover:text-white">{user.disabled ? "Enable" : "Disable"}</button>
                <input type="password" autoComplete="new-password" minLength={12} placeholder="New password (12+)" value={resetPasswords[user.id] ?? ""} onChange={(event) => setResetPasswords((current) => ({ ...current, [user.id]: event.target.value }))} className="form-field max-w-56" />
                <button disabled={(resetPasswords[user.id] ?? "").length < 12} onClick={() => void resetPassword(user)} className="text-xs text-signal disabled:opacity-40">Reset password</button>
              </div>)}
            </div>
          </section>
          <section className="panel">
            <h3 className="section-title">Dashboard settings</h3>
            <form onSubmit={saveConfig} className="space-y-3">
              <label className="form-label">Dashboard title<input required maxLength={60} value={config.title} onChange={(event) => setConfig({ ...config, title: event.target.value })} className="form-field mt-2" /></label>
              <div className="grid grid-cols-2 gap-3">
                <label className="form-label">City<input maxLength={80} value={config.city} onChange={(event) => setConfig({ ...config, city: event.target.value })} className="form-field mt-2" /></label>
                <label className="form-label">State<input maxLength={80} value={config.state} onChange={(event) => setConfig({ ...config, state: event.target.value })} className="form-field mt-2" /></label>
              </div>
              <button className="action-button">Save settings</button>
            </form>
            <p className="mt-5 text-xs leading-relaxed text-muted">City and State are set manually here; aircraft coordinates are not sent to an external geocoding service. Video endpoints and MAVLink connection strings remain managed by the host environment. The viewer limit is fixed at five simultaneous viewers.</p>
          </section>
          <section className="panel lg:col-span-2">
            <h3 className="section-title">Active sessions</h3>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="font-mono uppercase tracking-widest text-muted"><tr><th className="py-2">User</th><th>Role</th><th>Started</th><th>Expires</th><th>Viewers</th></tr></thead>
                <tbody className="divide-y divide-line">{sessions.map((session) => <tr key={session.id}><td className="py-2">{session.username}</td><td>{session.role}</td><td className="font-mono text-muted">{new Date(session.created_at * 1000).toLocaleString()}</td><td className="font-mono text-muted">{new Date(session.expires_at * 1000).toLocaleString()}</td><td>{session.active_viewers}</td><td><button onClick={() => revokeSession(session)} className="text-xs text-rose-300 hover:text-rose-100">Revoke</button></td></tr>)}</tbody>
              </table>
            </div>
          </section>
          <section className="panel lg:col-span-2">
            <h3 className="section-title">Recent activity</h3>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="font-mono uppercase tracking-widest text-muted"><tr><th className="py-2">Time</th><th>User</th><th>Event</th><th>Detail</th></tr></thead>
                <tbody className="divide-y divide-line">{events.map((event) => <tr key={event.id}><td className="py-2 font-mono text-muted">{new Date(event.created_at * 1000).toLocaleString()}</td><td>{event.username ?? "Unknown"}</td><td>{event.event}</td><td className="text-muted">{event.detail}</td></tr>)}</tbody>
              </table>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [config, setConfig] = useState<DashboardConfig | null>(null);
  const [streamStatus, setStreamStatus] = useState<StreamStatus | null>(null);
  const [telemetry, setTelemetry] = useState<Telemetry>(emptyTelemetry);
  const [now, setNow] = useState(() => new Date());
  const [viewer, setViewer] = useState<ViewerLease | null>(null);
  const [videoError, setVideoError] = useState("");
  const [adminOpen, setAdminOpen] = useState(false);
  const [alerts, setAlerts] = useState<string[]>([]);
  const socketRef = useRef<WebSocket | null>(null);

  const signOut = useCallback(async () => {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } finally {
      setCsrfToken("");
      setUser(null);
      setViewer(null);
    }
  }, []);

  useEffect(() => {
    api<{ user: User; csrf_token: string }>("/api/auth/me")
      .then((result) => {
        setCsrfToken(result.csrf_token);
        setUser(result.user);
      })
      .catch(() => setUser(null))
      .finally(() => setAuthLoading(false));
  }, []);

  useEffect(() => {
    if (!user) return;
    let active = true;
    const load = () => {
      api<DashboardConfig>("/api/config")
        .then((nextConfig) => {
          if (!active) return;
          setConfig(nextConfig);
        })
        .catch((error: unknown) => {
          if (active) setAlerts((current) => [error instanceof Error ? error.message : "Dashboard status unavailable", ...current].slice(0, 3));
        });
    };
    load();
    const timer = window.setInterval(load, 15000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [user]);

  useEffect(() => {
    if (!user) return;
    let active = true;
    const loadStatus = () => {
      api<StreamStatus>("/api/stream-status")
        .then((status) => { if (active) setStreamStatus(status); })
        .catch((error: unknown) => {
          if (active) setAlerts((current) => [error instanceof Error ? error.message : "Stream status unavailable", ...current].slice(0, 3));
        });
    };
    loadStatus();
    const timer = window.setInterval(loadStatus, 10000);
    return () => { active = false; window.clearInterval(timer); };
  }, [user]);

  useEffect(() => {
    if (!user || streamStatus?.checked_at === null || streamStatus?.checked_at === undefined) return;
    if (streamStatus.stream_status === "offline") {
      setAlerts((current) => current.includes("UAV stream readiness checks are offline")
        ? current
        : ["UAV stream readiness checks are offline", ...current].slice(0, 3));
    } else if (streamStatus.stream_status === "online") {
      setAlerts((current) => current.includes("UAV stream readiness checks are offline")
        ? current.filter((alert) => alert !== "UAV stream readiness checks are offline")
        : current);
    }
  }, [user, streamStatus?.checked_at, streamStatus?.stream_status]);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!user) return;
    let retry = 0;
    let disposed = false;
    const connect = () => {
      if (disposed) return;
      const socket = new WebSocket(websocketUrl("/ws/telemetry"));
      socketRef.current = socket;
      socket.onmessage = (event) => {
        try {
          const next = JSON.parse(event.data) as Telemetry;
          setTelemetry(next);
          if (next.connection === "disconnected" || next.connection === "stale") {
            setAlerts((current) => current.includes("Telemetry connection unavailable") ? current : ["Telemetry connection unavailable", ...current].slice(0, 3));
          } else if (next.connection === "connected") {
            setAlerts((current) => current.includes("Telemetry connection unavailable") ? current.filter((alert) => alert !== "Telemetry connection unavailable") : current);
          }
        } catch {
          setAlerts((current) => ["Received invalid telemetry data", ...current].slice(0, 3));
        }
      };
      socket.onopen = () => { retry = 0; };
      socket.onclose = () => {
        if (disposed) return;
        setTelemetry((current) => ({ ...current, connection: "disconnected" }));
        setAlerts((current) => current.includes("Telemetry connection unavailable") ? current : ["Telemetry connection unavailable", ...current].slice(0, 3));
        window.setTimeout(connect, Math.min(1000 * 2 ** retry++, 15000));
      };
    };
    connect();
    return () => {
      disposed = true;
      socketRef.current?.close();
    };
  }, [user]);

  useEffect(() => {
    if (!user || !config?.video_configured || viewer) return;
    let active = true;
    api<ViewerLease>("/api/viewers", { method: "POST" })
      .then((lease) => {
        if (active) setViewer(lease);
        else void api(`/api/viewers/${lease.viewer_id}`, { method: "DELETE" }).catch(() => undefined);
      })
      .catch((error: unknown) => setVideoError(error instanceof Error ? error.message : "Video viewer unavailable"));
    return () => { active = false; };
  }, [user, config?.video_configured, viewer]);

  useEffect(() => {
    if (!viewer) return;
    const heartbeat = async () => {
      try {
        const updated = await api<ViewerLease>(`/api/viewers/${viewer.viewer_id}/heartbeat`, { method: "POST" });
        setViewer(updated);
      } catch {
        setVideoError("Viewer authorization expired. Reload the dashboard to reconnect.");
      }
    };
    const timer = window.setInterval(heartbeat, 30000);
    const release = () => {
      void fetch(`/api/viewers/${viewer.viewer_id}`, {
        method: "DELETE",
        credentials: "include",
        keepalive: true,
        headers: { "X-CSRF-Token": getCsrfToken() },
      });
    };
    window.addEventListener("pagehide", release);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("pagehide", release);
      release();
    };
  }, [viewer?.viewer_id]);

  async function copyDashboardLink() {
    try {
      await navigator.clipboard.writeText(streamStatus?.public_dashboard_url ?? `${window.location.origin}/`);
      setAlerts((current) => ["Login-required dashboard link copied", ...current].slice(0, 3));
    } catch {
      setAlerts((current) => ["Clipboard unavailable; copy the dashboard address from your browser", ...current].slice(0, 3));
    }
  }

  async function copyVideoLink() {
    if (!streamStatus?.video_player_url) {
      setAlerts((current) => ["Video player link is not currently available", ...current].slice(0, 3));
      return;
    }
    try {
      await navigator.clipboard.writeText(streamStatus.video_player_url);
      setAlerts((current) => ["Login-required video link copied", ...current].slice(0, 3));
    } catch {
      setAlerts((current) => ["Clipboard unavailable; copy the video link shown on screen", ...current].slice(0, 3));
    }
  }

  if (authLoading) return <div className="grid min-h-screen place-items-center font-mono text-sm text-muted">Checking session…</div>;
  if (!user) return <Login onLogin={(nextUser, csrf) => { setCsrfToken(csrf); setUser(nextUser); }} />;

  const gps = telemetry.gps_fix !== null && telemetry.gps_fix >= 3;
  const telemetryFresh = telemetry.connection === "connected";
  const streamTone = streamStatus?.stream_status === "online" ? "good" : streamStatus?.stream_status === "connecting" ? "warn" : "bad";

  return (
    <div className="min-h-screen bg-ink text-slate-200">
      {adminOpen && user.role === "admin" && <AdminPanel onClose={() => setAdminOpen(false)} />}
      <header className="border-b border-line bg-[#131b20]">
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-4 px-4 py-4 sm:px-7">
          <div className="flex items-center gap-3">
            <div className="grid h-9 w-9 place-items-center border border-signal/40 font-display text-xl text-signal">◈</div>
            <div><h1 className="font-display text-2xl uppercase tracking-wide text-white">{config?.title ?? "UAV Live Monitor"}</h1><p className="font-mono text-[9px] uppercase tracking-[0.2em] text-muted">Flight operations / live telemetry</p></div>
          </div>
          <div className="flex items-center gap-3">
            <span className="hidden text-xs text-muted sm:inline">{user.username} · {user.role}</span>
            {user.role === "admin" && <button onClick={() => setAdminOpen(true)} className="border border-line px-3 py-2 font-mono text-[10px] uppercase tracking-widest hover:border-signal hover:text-signal">Admin</button>}
            <button onClick={() => void signOut()} className="px-2 py-2 font-mono text-[10px] uppercase tracking-widest text-muted hover:text-white">Sign out</button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1600px] space-y-5 px-4 py-5 sm:px-7">
        {alerts.length > 0 && <div className="flex flex-wrap gap-2">{alerts.map((alert, index) => <div key={`${alert}-${index}`} role="status" className="flex items-center gap-3 border border-amber-400/30 bg-amber-950/20 px-3 py-2 text-xs text-amber-100"><span>!</span>{alert}<button aria-label="Dismiss alert" onClick={() => setAlerts((current) => current.filter((_, item) => item !== index))} className="text-amber-300">×</button></div>)}</div>}

        <section className="grid grid-cols-2 gap-4 border border-line bg-panel px-4 py-5 sm:grid-cols-3 lg:grid-cols-4 sm:px-6">
          <Metric label="Altitude" value={formatValue(telemetryFresh ? telemetry.relative_altitude_m : null)} unit="m AGL" accent />
          <Metric label="Latitude" value={formatValue(telemetryFresh && gps ? telemetry.latitude : null, 6)} compact />
          <Metric label="Longitude" value={formatValue(telemetryFresh && gps ? telemetry.longitude : null, 6)} compact />
          <Metric label="Current viewers" value={config ? String(config.viewer_count) : "N/A"} unit={config ? `/ ${config.viewer_limit}` : undefined} />
          <Metric label="Date" value={now.toLocaleDateString()} compact />
          <Metric label="Time" value={now.toLocaleTimeString()} compact />
          <Metric label="City" value={config?.city || "N/A"} compact />
          <Metric label="State" value={config?.state || "N/A"} compact />
        </section>

        <section className="panel">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3 sm:px-5">
            <div><p className="eyebrow">External access</p><h2 className="section-title mb-0 border-0 pb-0">Stream availability</h2></div>
            <Badge tone={streamTone}>{streamStatus?.stream_status ?? "offline"}</Badge>
          </div>
          <div className="grid gap-4 p-4 sm:grid-cols-2 sm:p-5">
            <div className="min-w-0">
              <p className="font-mono text-[10px] uppercase tracking-widest text-muted">Dashboard login URL</p>
              <p className="mt-1 break-all text-sm text-white">{streamStatus?.public_dashboard_url ?? "N/A"}</p>
              <button onClick={() => void copyDashboardLink()} className="mt-2 text-[10px] uppercase tracking-widest text-signal">Copy dashboard link</button>
            </div>
            <div className="min-w-0">
              <p className="font-mono text-[10px] uppercase tracking-widest text-muted">Authenticated video page URL</p>
              <p className="mt-1 break-all text-sm text-white">{streamStatus?.video_player_url ?? "N/A"}</p>
              <button onClick={() => void copyVideoLink()} className="mt-2 text-[10px] uppercase tracking-widest text-signal">Copy video link</button>
            </div>
            <div>
              <p className="font-mono text-[10px] uppercase tracking-widest text-muted">Last email notification</p>
              <p className="mt-1 text-sm text-white">{streamStatus?.last_notification_at ? new Date(streamStatus.last_notification_at * 1000).toLocaleString() : "N/A"}</p>
            </div>
            <div>
              <p className="font-mono text-[10px] uppercase tracking-widest text-muted">Email notifications</p>
              <p className="mt-1 text-sm text-white">{streamStatus?.notifications_configured ? "Configured" : "Not configured"}</p>
            </div>
          </div>
          <p className="border-t border-line px-4 py-3 text-xs leading-relaxed text-muted sm:px-5">Online confirms the public dashboard, video page, and H.264 stream checks. Remote WebRTC playback still depends on a working UDP or TURN media route.</p>
        </section>

        <section className="panel min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3 sm:px-5">
            <div><p className="eyebrow">EO / live feed</p><h2 className="section-title mb-0 border-0 pb-0">Camera stream</h2></div>
            <Badge tone={streamTone}>{streamStatus?.stream_status ?? "offline"}</Badge>
          </div>
          {viewer && viewer.whep_url && <WebRtcPlayer whepUrl={viewer.whep_url} path={viewer.video_path} playbackToken={viewer.playback_token} />}
          {!viewer && <div className="grid aspect-video place-items-center bg-black px-6 text-center">
            <div><div className="mb-3 text-3xl text-muted">◉</div><p className="font-display text-xl uppercase text-white">{videoError || (config?.video_configured ? "Requesting viewer slot…" : "Video source not configured")}</p><p className="mt-2 max-w-md text-xs leading-relaxed text-muted">Configure the browser-reachable WHEP URL and MediaMTX HTTP authorization. Camera RTSP credentials remain on the host.</p></div>
          </div>}
        </section>

        <section className="grid grid-cols-2 gap-4 border border-line bg-panel px-4 py-5 sm:grid-cols-3 lg:grid-cols-6 sm:px-6">
          <Metric label="Ground speed" value={formatValue(telemetryFresh ? telemetry.ground_speed_mps : null)} unit="m/s" compact />
          <Metric label="Heading" value={formatValue(telemetryFresh ? telemetry.heading_deg : null)} unit="°" compact />
          <Metric label="Battery" value={formatValue(telemetryFresh ? telemetry.battery_percent : null)} unit="%" compact />
          <Metric label="Flight mode" value={telemetryFresh ? telemetry.flight_mode ?? "N/A" : "N/A"} compact />
          <Metric label="Armed" value={telemetryFresh ? telemetry.armed === null ? "N/A" : telemetry.armed ? "Yes" : "No" : "N/A"} compact />
          <Metric label="GPS / satellites" value={telemetryFresh ? `${formatValue(telemetry.gps_fix)} / ${formatValue(telemetry.satellites)}` : "N/A"} compact />
        </section>
        <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-line py-4 font-mono text-[9px] uppercase tracking-[0.18em] text-muted"><span>UAV monitoring interface</span><span>Live values are sourced from the configured vehicle; N/A means unavailable</span></footer>
      </main>
    </div>
  );
}
