# UAV Live Dashboard

A self-hosted dashboard for authenticated UAV live video and real MAVLink telemetry. The main page shows flight metrics and GPS coordinates, viewer count, location fields, and the current stream/public-link status. The repository does not contain a Raspberry Pi configuration, and this project cannot inspect the Pi: values in the examples are setup inputs, not verified live settings.

## What this repository does

- Keeps the existing camera pipeline intact: SIYI A8 Mini RTSP source → FFmpeg H.265-to-H.264 conversion → MediaMTX path `siyi_h264` → WebRTC. The dashboard reads from MediaMTX; it does not replace the camera, transcoder, or streaming service.
- Provides a responsive React/TypeScript dashboard and a FastAPI/SQLite API.
- Uses Argon2id password hashes, opaque server-side sessions, HttpOnly/SameSite cookies, CSRF checks, role-based access, login throttling, and administrator-managed accounts.
- Limits dashboard video viewer leases to five across the installation. Leases heartbeat and expire after 90 seconds without a heartbeat.
- Shows only telemetry received from a configured MAVLink connection. Missing values are shown as N/A.
- Does not publish the Pi's RTSP URL or credentials to browser code. Configure a browser-reachable HTTPS WHEP URL; the browser receives a short-lived playback credential after authenticating.
- Detects the current Quick Tunnel URL from the configured Cloudflare log, verifies the dashboard and H.264 MediaMTX path, and can send Gmail notifications without embedding credentials in source.
- Copies the dashboard or video-page URL; both still require a valid login. It does not create bearer/share links.
- Gives administrators account/password controls, live-session revocation, audit history, and non-secret dashboard configuration.

## Development

Requirements: Python 3.11+, Node.js 20.19+ (or 22.12+) and npm.

1. Copy `backend/.env.example` to `backend/.env` and set a long, unique `APP_SECRET` (at least 32 characters). Set `COOKIE_SECURE=false` for local HTTP development only.
2. In one terminal:

   ```powershell
   cd backend
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   python -m app.bootstrap_admin --username admin
   uvicorn app.main:app --reload
   ```

   For a loopback-only local development environment, the bootstrap command also supports `--allow-short-password-local` (8+ characters). It refuses that option if Secure cookies, non-local origins, video/telemetry endpoints, or host-service probes are configured. Production bootstrap and all other account creation still require 12+ characters.

3. In another terminal:

   ```powershell
   cd frontend
   npm install
   npm run dev
   ```

The Vite development server proxies `/api` and `/ws` to `http://127.0.0.1:8000`. Configure `APP_ORIGINS=http://localhost:5173` in the backend environment. The admin bootstrap command prompts for a password and never prints or stores it in shell history.

## Raspberry Pi deployment

Read [`docs/raspberry-pi.md`](docs/raspberry-pi.md) before deployment. In particular:

- Back up and inspect the Pi's current MediaMTX, FFmpeg, camera, firewall, and tunnel configuration yourself. Do not overwrite an existing MediaMTX config with the example.
- Keep the camera source and FFmpeg conversion unchanged. Add only the MediaMTX authentication integration needed for dashboard reads.
- Run the dashboard API and built frontend behind HTTPS. Configure the public, browser-reachable WHEP URL; never put the internal RTSP address in frontend environment variables.
- Configure the actual Pixhawk TELEM connection URI only after verifying the physical connection and baud rate. No telemetry values are synthesized.
- Configure Gmail and the existing tunnel log source as described in the deployment guide; the monitor never creates or replaces the Pi's camera, MediaMTX, FFmpeg, or Cloudflare services.
- Verify WebRTC connectivity, authentication, cookies, account roles, viewer limits, alerts, and service recovery on the target network.

Examples under `deploy/` are starting points, not discovered Pi settings or a drop-in replacement for the existing streaming configuration.

## Tests and checks

Backend: `cd backend; pip install -r requirements-dev.txt; pytest`

Frontend: `cd frontend; npm ci; npm test; npm run build`

Operational readiness and manual verification steps are in [`docs/raspberry-pi.md`](docs/raspberry-pi.md).
