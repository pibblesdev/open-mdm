export type QueueItem = {
  read_date: string; meter_id: string; channel: string; held: number; intervals: number; fail_bits: number;
};
export type Queue = { from: string | null; to: string | null; items: QueueItem[] };
export type Read = {
  read_date: string; meter_id: string; channel: string; unit: string; run_id: number; interval_min: number;
  start_reg: number | null; end_reg: number | null; register_use: number | null; tolerance: number;
  values: (number | null)[]; status: string[]; fail: number[]; typical: number[] | null;
  history: { run_id: number; created_at: string; author: string; reason: string; held: number; estimated: number }[];
};

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new ApiError(response.status, typeof data?.detail === "string" ? data.detail : "Something went wrong. Try again.");
  }
  return data;
}

export const readPath = (r: { read_date: string; meter_id: string; channel: string }) =>
  `/reads/${r.read_date}/${encodeURIComponent(r.meter_id)}/${encodeURIComponent(r.channel)}`;

const CHANNELS: Record<string, string> = {
  KWH_DEL: "Energy used", KWH_REC: "Energy sent to grid", KVARH_DEL: "Reactive energy used", KVARH_REC: "Reactive energy sent",
};
export const channelName = (c: string) => CHANNELS[c] ?? c;
export const unitName = (u: string) => ({ KWH: "kWh", KVARH: "kVARh" })[u] ?? u;

// Matches the fail bits described in openmdm/clickhouse.sql.
export function reasonHeld(bits: number): string {
  if (bits & 4) return "Missing, can't be estimated";
  if (bits & 8) return "Negative value";
  if (bits & 1) return bits & 2 ? "Spike" : "Spike the register agrees with";
  if (bits & 64) return "Above the meter's maximum demand";
  if (bits & 16) return "Zeros while the register moved";
  if (bits & 2) return "Doesn't match the register";
  return "Needs a check";
}
