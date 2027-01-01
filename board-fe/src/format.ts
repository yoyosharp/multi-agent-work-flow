export function formatEpoch(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(numeric)) return String(value);
  const ms = numeric > 1e12 ? numeric : numeric * 1000;
  const date = new Date(ms);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString();
}

export function formatRelative(
  value: number | string | null | undefined,
  nowSeconds: number = Math.floor(Date.now() / 1000),
): string {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(numeric)) return String(value);
  const seconds = Math.floor((numeric > 1e12 ? numeric / 1000 : numeric));
  const delta = nowSeconds - seconds;
  if (delta < 0) return "in the future";
  if (delta < 60) return `${delta}s ago`;
  if (delta < 3600) return `${Math.floor(delta / 60)}m ago`;
  if (delta < 86400) return `${Math.floor(delta / 3600)}h ago`;
  return `${Math.floor(delta / 86400)}d ago`;
}

export function shortId(value: string | null | undefined, max = 28): string {
  if (!value) return "—";
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}

export function statusClass(status: string | null | undefined): string {
  const normalized = String(status ?? "").toUpperCase();
  if (normalized === "DONE" || normalized === "DELIVERED") return "pill pill-ok";
  if (normalized === "IN_PROGRESS") return "pill pill-active";
  if (normalized === "WAITING_FOR_REVIEW" || normalized === "IN_REVIEW") {
    return "pill pill-wait";
  }
  if (normalized === "ON_STALE" || normalized === "CANCEL") {
    return "pill pill-muted";
  }
  return "pill";
}