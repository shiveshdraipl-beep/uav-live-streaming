export function formatValue(value: number | null, digits = 1, suffix = "") {
  return value === null || !Number.isFinite(value) ? "N/A" : `${value.toFixed(digits)}${suffix}`;
}

export function formatAge(timestamp: number | null) {
  if (timestamp === null) return "N/A";
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - timestamp));
  if (seconds < 60) return `${seconds}s ago`;
  return `${Math.floor(seconds / 60)}m ago`;
}
