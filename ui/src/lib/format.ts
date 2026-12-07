/** Times always show their zone. */
export function formatTime(iso: string | null, timeZone: string, compact = false): string {
  if (!iso) return "—";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone,
    ...(compact ? {} : { day: "2-digit", month: "short", second: "2-digit", timeZoneName: "short" }),
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(iso));
}

export function formatDuration(start: string | null, end: string | null, now = Date.now()): string {
  if (!start) return "—";
  return formatSeconds(((end ? new Date(end).getTime() : now) - new Date(start).getTime()) / 1000);
}

/**
 * How long a pipeline run worked: the time at least one of its attempts ran, as the server measures it, so parallel
 * tasks count once and the hours between a failure and its recovery do not count. A view without that measure falls
 * back to start to end (or now), less the time it waited for event deliveries.
 */
export function runSeconds(run: { start_date?: string | null; end_date?: string | null; waited_seconds?: number; active_seconds?: number | null }, now = Date.now()): number | null {
  if (!run.start_date) return null;
  if (run.active_seconds !== undefined && run.active_seconds !== null) return run.active_seconds;
  return elapsedSeconds(run, now) - (run.waited_seconds ?? 0);
}

/** The run's span on the clock, from start to end (or now). */
export function elapsedSeconds(run: { start_date?: string | null; end_date?: string | null }, now = Date.now()): number {
  if (!run.start_date) return 0;
  return Math.max(0, ((run.end_date ? Date.parse(run.end_date) : now) - Date.parse(run.start_date)) / 1000);
}

export const runDuration = (run: Parameters<typeof runSeconds>[0], now = Date.now()): string => {
  const value = runSeconds(run, now);
  return value === null ? "—" : formatSeconds(value);
};

/** A length of time the way every duration is written: 6.4s, 45s, 2m 06s, 1h 05m. */
export function formatSeconds(value: number): string {
  if (value < 9.95) return `${Math.max(0, Math.round(value * 10) / 10)}s`;
  const seconds = Math.max(0, Math.round(value));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${String(seconds % 60).padStart(2, "0")}s`;
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${String(minutes % 60).padStart(2, "0")}m`;
}

/** A measured duration in the one duration format, or a dash when nothing finished. */
export const seconds = (value: number | null): string => (value === null ? "—" : formatSeconds(value));
export const percent = (value: number | null): string => (value === null ? "No finished runs" : `${Math.round(value * 100)}%`);
export const measured = (value: number | null): string => (value === null ? "Not measured" : value.toLocaleString("en-GB"));

const hours = (field: string): Set<number> | null => {
  const found = new Set<number>();
  for (const part of field.split(",")) {
    const range = /^(\d{1,2})(?:-(\d{1,2}))?$/.exec(part);
    if (!range) return null;
    const from = Number(range[1]);
    const to = range[2] === undefined ? from : Number(range[2]);
    if (from > 23 || to > 23 || to < from) return null;
    for (let h = from; h <= to; h++) found.add(h);
  }
  return found;
};

const two = (n: number) => String(n).padStart(2, "0");

/** A schedule in words for the common cron shapes, or null: the expression itself is then the only honest description. */
export function describeCron(expression: string | null): string | null {
  const parts = expression?.trim().split(/\s+/) ?? [];
  if (parts.length !== 5) return null;
  const [minute, hour, day, month, weekday] = parts as [string, string, string, string, string];
  if (day !== "*" || month !== "*" || weekday !== "*") return null;
  const every = /^\*\/(\d+)$/.exec(minute);
  if (every && hour === "*") return `Every ${every[1]} minutes`;
  if (every) {
    const on = hours(hour);
    if (!on) return null;
    const off = [...Array(24).keys()].filter((h) => !on.has(h));
    if (off.length === 0) return `Every ${every[1]} minutes`;
    return off.length <= 4 ? `Every ${every[1]} minutes, except hour${off.length === 1 ? "" : "s"} ${off.map(two).join(", ")}` : `Every ${every[1]} minutes during hours ${[...on].map(two).join(", ")}`;
  }
  if (/^\d+$/.test(minute)) {
    if (hour === "*") return minute === "0" ? "Every hour" : `Every hour at minute ${minute}`;
    const step = /^\*\/(\d+)$/.exec(hour);
    if (step) return `Every ${step[1]} hours${minute === "0" ? "" : ` at minute ${minute}`}`;
    if (/^\d{1,2}$/.test(hour)) return `Daily at ${two(Number(hour))}:${two(Number(minute))}`;
  }
  return null;
}

/** How far a time is from now, as "in 2 h" or "3 min ago": the exact time stays in a tooltip. */
export function relative(iso: string | null, now: number): string {
  if (!iso) return "—";
  const seconds = Math.round((new Date(iso).getTime() - now) / 1000);
  const abs = Math.abs(seconds);
  const [n, unit] = abs < 60 ? [abs, "s"] : abs < 3600 ? [Math.round(abs / 60), "min"] : abs < 86_400 ? [Math.round(abs / 3600), "h"] : [Math.round(abs / 86_400), "d"];
  return seconds >= 0 ? `in ${n} ${unit}` : `${n} ${unit} ago`;
}

/** A UTC calendar day on the dashboard axis, tooltip and numeric readout. */
export const dayLabel = (iso: string) => new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
