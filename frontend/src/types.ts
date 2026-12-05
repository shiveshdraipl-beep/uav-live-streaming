export type User = {
  id: string;
  username: string;
  role: "admin" | "operator" | "viewer";
};

export type Telemetry = {
  connection: "not_configured" | "connecting" | "connected" | "disconnected" | "stale";
  last_error?: string | null;
  last_message_at: number | null;
  latitude: number | null;
  longitude: number | null;
  altitude_m: number | null;
  relative_altitude_m: number | null;
  ground_speed_mps: number | null;
  heading_deg: number | null;
  battery_percent: number | null;
  flight_mode: string | null;
  armed: boolean | null;
  gps_fix: number | null;
  satellites: number | null;
  trail: Array<{ latitude: number; longitude: number }>;
};

export type DashboardConfig = {
  title: string;
  city: string;
  state: string;
  video_configured: boolean;
  viewer_limit: number;
  viewer_count: number;
};

export type StreamStatus = {
  stream_status: "online" | "connecting" | "offline";
  public_dashboard_url: string | null;
  video_player_url: string | null;
  last_notification_at: number | null;
  stream_started_at: number | null;
  notifications_configured: boolean;
  checked_at: number | null;
};

export type ViewerLease = {
  viewer_id: string;
  playback_token: string;
  token_expires_in: number;
  whep_url: string;
  video_path: string;
  lease_seconds: number;
};
