# Raspberry Pi installation and verification

This guide integrates the dashboard with a Pi's existing stream. It does not configure or inspect a live device. Adapt paths, service names, network rules, camera credentials, and MAVLink connection details only after confirming the actual installation.

## Architecture and trust boundaries

```text
SIYI A8 Mini ─RTSP H.265→ existing FFmpeg transcode ─H.264→ MediaMTX path: siyi_h264
                                                       ├─ WHEP/HTTPS signaling (8889)
                                                       └─ WebRTC media (UDP 8189 or TURN)

Browser ─HTTPS dashboard/API + authenticated WebSocket→ FastAPI ─MAVLink→ Pixhawk TELEM
          └─authenticated WHEP using short-lived credentials→ MediaMTX
```

The private camera RTSP URL is user-provided, not verified by this project. Keep the actual value only in the existing Pi/MediaMTX or FFmpeg configuration. Do not copy it to Vite variables, browser responses, tickets, public logs, or the dashboard link. Keep Cloudflare Quick Tunnel configuration as-is unless the operator chooses a network redesign; a Quick Tunnel can publish HTTP dashboard/signaling, but it does not carry arbitrary WebRTC UDP media. Cloudflare documents Quick Tunnels as temporary testing/development endpoints with changing hostnames and no uptime guarantee ([Quick Tunnel limitations](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)); use a stable, production-managed tunnel for production availability when feasible. For remote video, independently provide reachable UDP media on the existing WebRTC port or a TURN service. Do not claim a browser video path works until verified from the intended client networks.

## Prepare the host

1. Back up the current MediaMTX config, FFmpeg/transcode scripts, systemd units, firewall rules, tunnel config, and application data. Record their current service names and ports.
2. Verify the camera RTSP source, H.265 decode/H.264 encode, and MediaMTX `siyi_h264` publication already work before changing anything.
3. Install Python 3.11+, Node.js 20.19+ (or 22.12+), npm, and a reverse proxy with TLS. Create a dedicated unprivileged `uav-dashboard` account and a private application directory. Create `/var/lib/uav-dashboard` owned by that account for the SQLite database; keep it outside the web root with owner-only permissions.
4. Build the React app (`cd frontend && npm ci && npm run build`) and install the backend in a virtual environment (`cd backend && python -m venv ../venv && ../venv/bin/pip install -r requirements.txt`).
5. Configure `/etc/uav-dashboard.env` with `APP_SECRET` (at least 32 random characters), `DATABASE_PATH=/var/lib/uav-dashboard/dashboard.sqlite3`, `COOKIE_SECURE=true`, `APP_ORIGINS=https://dashboard.example.invalid`, and `VIDEO_PATH=siyi_h264`. `VIDEO_WHEP_URL` is an optional browser-reachable HTTPS fallback; when a Cloudflare Quick Tunnel URL is detected, the dashboard uses that current origin for WHEP. Protect the environment file as root-owned and readable only by the service account. Do not put the camera RTSP URL in this environment file unless a separately reviewed server-side integration requires it.
6. Configure `MAVLINK_CONNECTION_URI` only after physically verifying the Pi-to-Pixhawk TELEM wiring, UART permissions/baud rate, or actual UDP/TCP transport. Supported values depend on pymavlink; examples include `serial:///dev/ttyAMA0:57600` and `udp:127.0.0.1:14550`. Grant the service account only the verified device permissions (for example, the platform's serial-device group); do not guess the port, baud rate, or message route.
7. Create the first admin interactively using the production environment:

   ```sh
   set -a
   . /etc/uav-dashboard.env
   set +a
   cd /opt/uav-dashboard/backend
   ../venv/bin/python -m app.bootstrap_admin --username admin
   ```

   Choose a unique password of at least 12 characters. Do not put passwords on the command line.

## Preserve and protect the MediaMTX pipeline

1. Merge the reviewed settings from [`../deploy/mediamtx-auth-snippet.yml`](../deploy/mediamtx-auth-snippet.yml) into the existing MediaMTX YAML; do not replace the file. Preserve its RTSP source, existing FFmpeg conversion, `siyi_h264` path, tunnel, and unrelated listeners/paths.
2. The external auth callback is local to the Pi. It accepts only `read` requests for the configured path with an unexpired dashboard-issued credential. The example excludes publishing to `siyi_h264` to avoid breaking the existing publisher. This is safe only when the publisher is trusted and the MediaMTX listener is not exposed to untrusted clients; otherwise configure authenticated publishing as a separate, verified change.
3. Reload/restart MediaMTX only using the host's existing operational procedure and only after checking the merged configuration with the installed MediaMTX version. Verify that FFmpeg still publishes H.264 to `siyi_h264` and that no camera secret or raw RTSP endpoint is sent to browsers.
4. Keep MediaMTX's WebRTC signaling bound to loopback behind the TLS reverse proxy. Preserve the existing UDP `8189`/ICE settings if they differ; test the actual `webrtcLocalUDPAddress` and advertised candidate addresses. A public HTTPS page alone does not make UDP media reachable.

The configuration snippet is a starting point, not verified syntax for an unknown MediaMTX version. Check it against the version installed on the Pi before applying it.

## API, frontend, TLS, and services

1. Install the API unit from [`../deploy/systemd/uav-dashboard.service`](../deploy/systemd/uav-dashboard.service), adjusting its filesystem paths, user/group, environment file, and permissions for the host. It binds to loopback and uses one worker so the telemetry reader is not duplicated. Use a single application instance for SQLite viewer leases.
2. Build the frontend and serve `frontend/dist` behind the TLS reverse proxy. Start from [`../deploy/nginx-uav-dashboard.conf.example`](../deploy/nginx-uav-dashboard.conf.example), replace the reserved example hostname and certificate settings, and verify proxy paths and headers. Do not trust arbitrary forwarded client-IP headers.
3. Set `VIDEO_WHEP_URL` to a browser-reachable HTTPS origin, never an internal IP or RTSP address. If WHEP uses a separate host, ensure that host supports CORS/preflight, Basic auth over HTTPS, and the required WHEP methods. Keep `APP_ORIGINS` restricted to the dashboard origin.
4. Enable only required firewall ingress: dashboard HTTPS plus the verified WebRTC UDP/TURN path. Do not expose the RTSP source, the MediaMTX admin/API, SQLite, or the FastAPI port publicly. Cloudflare Quick Tunnel provides HTTP transport; it cannot tunnel the UDP media flow by itself.
5. Optionally enable the MediaMTX API bound strictly to loopback (for example `apiAddress: 127.0.0.1:9997`) and set `MEDIAMTX_HEALTH_URL=http://127.0.0.1:9997/v3/paths/list` after confirming the endpoint for the installed version. If protected, set its username/password in the root-owned environment file. The API rejects non-loopback health URLs; credentials never go to the browser. Without this optional probe, the dashboard reports MediaMTX reachability as not configured.
6. If systemd unit names are verified on the Pi, configure up to ten exact units in `MONITORED_SYSTEMD_SERVICES` (comma-separated, for example the verified MediaMTX unit). The dashboard runs only read-only `systemctl is-active` checks with a timeout. No service names or states are assumed when the setting is empty.
7. Start and inspect the API/reverse-proxy services using the OS service manager. `/api/healthz` reports only API/database readiness. The integrated stream monitor reports Online only after its configured H.264 path, public dashboard URL, and both public HTML-page checks pass; that still does not prove remote WebRTC media is reachable.

## Automatic URL detection and Gmail notifications

The API starts a background monitor as part of its existing systemd service. It does not create duplicate MediaMTX, FFmpeg, or `cloudflared` units. Identify the actual existing service names and startup behavior on the Pi first; enable/reuse those existing units using their verified names and configs. Keep the existing camera → FFmpeg → `siyi_h264` pipeline unchanged.

1. Configure the existing Cloudflare process to write its normal Quick Tunnel startup logs to a file readable by `uav-dashboard`. Inspect the actual command first with `sudo systemctl cat <verified-cloudflared-unit>`. Cloudflare's `cloudflared tunnel` supports `--logfile /var/log/cloudflared/quick-tunnel.log`; add that option to the existing invocation (or use the equivalent `logfile:` config setting) while preserving every existing argument, tunnel ingress, and credential. Do not copy a token into this project or replace the existing unit with an example. Ensure the log file is readable by `uav-dashboard` without making it world-readable. Set `CLOUDFLARED_LOG_FILE` to that verified log path in `/etc/uav-dashboard.env`. The monitor reads the most recent `https://*.trycloudflare.com` URL from the end of the log and atomically writes it to `/run/uav-dashboard/public-url.txt`; a later URL replaces the old one.
2. Set `MEDIAMTX_HEALTH_URL=http://127.0.0.1:9997/v3/paths/list` only after enabling the installed MediaMTX version's API on loopback. Configure its optional API credentials with `MEDIAMTX_HEALTH_USERNAME` and `MEDIAMTX_HEALTH_PASSWORD`. Confirm the response lists `siyi_h264` as ready and includes an H.264 track. The monitor will not mark the stream online or email recipients if the path is missing, unready, or does not report H.264.
3. Configure `GMAIL_SENDER`, `GMAIL_RECIPIENTS` (comma-separated), `GMAIL_APP_PASSWORD`, and optionally `UAV_NAME` and `NOTIFY_ON_RECOVERY=true`. Create a Google App Password for the sending Google account after enabling 2-Step Verification. Use the App Password, not the normal Google account password. Do not send credentials in chat, commit them, or put them in the frontend.
4. Put real values only in `/etc/uav-dashboard.env`. For example, from a root shell, set its owner to `root:uav-dashboard` and mode to `0640` so only root and the service group can read it. Keep the Gmail credential and recipient configuration out of the repository. The sample `backend/.env.example` contains placeholders only.
5. Do not send the email until all checks pass: the dashboard backend health endpoint, the ready H.264 MediaMTX path, current detected public URL, public dashboard HTML, and the `/siyi_h264/` dashboard/player page. A changed public URL or a newly detected MediaMTX source session triggers one new message after verification. Normal health polls do not repeat emails. Failed SMTP sends retry with bounded exponential delay; notification deduplication state is kept in `/var/lib/uav-dashboard/notification-state.json`. Recovery messages after a confirmed outage are optional and disabled by default.
6. Email contains the aircraft name, online status, dashboard login link, video page link with its required trailing slash, stream start time, and login instructions. It never contains a password. Both links require normal dashboard authentication; the video page URL is not a bearer credential.

Example environment entries (replace placeholders locally; never commit live values):

```dotenv
CLOUDFLARED_LOG_FILE=/var/log/cloudflared/quick-tunnel.log
PUBLIC_URL_FILE=/run/uav-dashboard/public-url.txt
NOTIFICATION_STATE_FILE=/var/lib/uav-dashboard/notification-state.json
STREAM_MONITOR_INTERVAL_SECONDS=10
UAV_NAME=Aircraft 7
GMAIL_SENDER=your_sender@gmail.com
GMAIL_RECIPIENTS=recipient1@gmail.com,recipient2@gmail.com
GMAIL_APP_PASSWORD=use-a-Google-App-Password
NOTIFY_ON_RECOVERY=false
```

### Install, enable, inspect, and diagnose

After confirming paths, existing pipeline units, tunnel log permissions, and reverse-proxy config on the Pi:

```sh
sudo install -o root -g root -m 0644 deploy/systemd/uav-dashboard.service /etc/systemd/system/uav-dashboard.service
sudo chown root:uav-dashboard /etc/uav-dashboard.env
sudo chmod 0640 /etc/uav-dashboard.env
sudo systemctl daemon-reload
sudo systemctl enable --now uav-dashboard.service
sudo systemctl status uav-dashboard.service
sudo journalctl -u uav-dashboard.service -f
curl -fsS http://127.0.0.1:8000/api/healthz
sudo nginx -t
sudo systemctl reload nginx
```

The unit waits for `network-online.target`, restarts on failure, creates the runtime URL directory and persistent state directory, and starts the integrated monitor with the API. Enable the already-existing MediaMTX, FFmpeg, and Cloudflare services only by their locally verified unit names; do not install duplicate units. Confirm their boot ordering and dependencies with `systemctl cat <verified-unit>` and `systemctl list-dependencies <verified-unit>`. The monitor retries health checks while those services start or recover.

Inspect the current public URL file and service output locally:

```sh
sudo cat /run/uav-dashboard/public-url.txt
sudo journalctl -u uav-dashboard.service --since "30 minutes ago"
sudo systemctl is-active <verified-mediamtx-unit>
sudo systemctl is-active <verified-ffmpeg-unit>
sudo systemctl is-active <verified-cloudflared-unit>
```

Do not run the final three commands until replacing each placeholder with an actual unit name found on the Pi. The dashboard's authenticated `GET /api/stream-status` endpoint shows only the online/connecting/offline state, public links, and last notification time; it does not expose SMTP credentials, internal host details, or the MediaMTX API response.

## Authenticated video link and WebRTC

The Nginx example deliberately serves `/siyi_h264/` from the dashboard SPA rather than proxying the whole path to MediaMTX. The dashboard/video page therefore requires login. Only `/siyi_h264/whep` and its WHEP resource paths are proxied to MediaMTX, where the existing authorization callback validates a short-lived dashboard playback token. Keep the `VIDEO_PATH` and Nginx WHEP locations aligned if changing the stream path.

Quick Tunnel supports HTTP dashboard/API and WHEP signaling, but it does not provide the UDP WebRTC media path. HTTP success and a reachable player page do not prove remote playback. For a compatible low-cost remote media route, retain the dashboard's existing HTTP tunnel and configure a public TURN relay (for example, `coturn` on a small VPS) or another independently reachable WebRTC UDP/TURN endpoint supported by the installed MediaMTX version. Validate its advertised ICE candidates, authentication, and firewall rules; do not expose the RTSP source or MediaMTX admin API. Do not report remote playback as working until tested from an external network such as mobile data.

## Security and operations

- Accounts are created, disabled, re-enabled, role-managed, and password-reset by an admin. Password resets revoke the target's active sessions; an admin must use another administrator to reset their own password. Bootstrap refuses if an admin already exists; preserve the database and back it up securely.
- Passwords use Argon2id; session cookies are opaque, HttpOnly, SameSite=Strict, and Secure when `COOKIE_SECURE=true`. Unsafe authenticated API requests require a CSRF header. Login attempts are throttled per account/client pair and per client address. The sample Nginx proxy overwrites forwarded-client headers, and Uvicorn trusts them only from loopback.
- Admin actions and sign-in events are recorded in SQLite history for 180 days. No passwords, raw session cookies, or playback credentials are stored in the audit log.
- Five viewer leases are enforced globally across one API instance. Browser clients heartbeat every 30 seconds; leases expire after 90 seconds of lost contact. Test browser-close and network-loss cleanup on the target. For a multi-worker/multi-instance API, keep one instance unless lease counting is moved to a shared transactional store.
- Playback credentials are short-lived and released with the viewer lease. The copied URL is the dashboard URL and still requires sign-in.
- Service status distinguishes configured, connected, disconnected, and unavailable states. No sensor/flight values are fabricated. Confirm that stale telemetry triggers an alert and that a reconnect recovers without stale GPS being presented as current.
- Set up regular encrypted backups of the SQLite database, restrictive log retention, OS updates, and monitoring of disk space, temperature, and service restarts.
- When using a tunnel, verify which client address the local reverse proxy sees. If the tunnel agent makes all requests appear to originate locally, per-IP login throttling is shared by those users; do not trust tunnel-supplied forwarding headers without restricting the proxy to trusted tunnel ingress.

## Acceptance and field verification

Run automated checks first:

```sh
cd backend && pip install -r requirements-dev.txt && pytest
cd frontend && npm ci && npm test && npm run build
```

### Manual acceptance steps

The following checks are intended for the actual Pi after configuration. The API health check verifies only backend/database readiness; it does not prove that the camera, public tunnel, or WebRTC media is available.

```sh
curl -fsS http://127.0.0.1:8000/api/healthz
curl -fsS https://<verified-dashboard-host>/ | grep -q 'id="root"'
curl -fsS https://<verified-dashboard-host>/siyi_h264/ | grep -q 'id="root"'
cat /run/uav-dashboard/public-url.txt
```

Then verify in a browser using an assigned account:

1. The original camera → FFmpeg → `siyi_h264` stream remains intact after the auth change.
2. The dashboard landing page and `/siyi_h264/` video-page link both show the existing sign-in screen when logged out. After login, the player receives a short-lived WHEP credential; direct WHEP access without that credential is rejected.
3. Video plays on the Pi's local network. Inspect the browser's network requests to confirm RTSP URLs, credentials, and MediaMTX admin endpoints are not exposed.
4. Five concurrent authenticated viewers receive leases and the sixth is denied; closing a tab releases capacity, and an abandoned lease expires after its heartbeat deadline.
5. Viewer/operator/admin roles behave as intended; disabled users lose access; the last active admin cannot be demoted or disabled.
6. Real Pixhawk telemetry populates coordinates and flight state. Disconnecting TELEM yields stale/unavailable states and a visible reconnect/alert, never simulated readings.
7. Test email delivery with only intended test recipients configured. Verify no password is included, the links use the current Quick Tunnel URL, and normal health checks do not send duplicates.
8. Reboot the Pi and confirm the API and existing pipeline/tunnel units start. Confirm the new public URL is written after the tunnel starts and the notification is sent only after all readiness probes pass.
9. Trigger a Quick Tunnel restart and confirm the latest URL replaces the old URL file value, the dashboard updates its links, and only one new notification is sent.
10. Interrupt the camera/FFmpeg stream and the tunnel separately. Confirm online → connecting → offline transitions, service recovery, and one optional recovery message only if `NOTIFY_ON_RECOVERY=true`.
11. Test WebRTC from mobile data. The Quick Tunnel supports the HTTP dashboard/signaling but does not carry UDP media; remote playback requires the independently verified UDP/TURN route. Do not claim remote video is working unless this test succeeds.

Local dashboard/API behavior and offline unit tests can be checked in development; real Pi startup, camera/MediaMTX readiness, public URL changes, Gmail delivery, reboot recovery, and external mobile-data playback cannot be tested from this Windows worktree.
