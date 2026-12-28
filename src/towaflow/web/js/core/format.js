// Formatting helpers without any DOM dependency (so that Node can test them).

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const pad = (n) => String(n).padStart(2, "0");

// Full local date-time to the minute: "YYYY-MM-DD HH:MM" ("—" for a missing or invalid time).
export const when = (iso) => {
  const d = iso ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return "—";
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

// A token is revoked, expired or active; the API sends only revoked_at and expires_at.
export const tokenState = (t, now = Date.now()) => t.revoked_at ? "revoked" : (t.expires_at && new Date(t.expires_at).getTime() <= now ? "expired" : "active");

// How long ago: "just now", "Nm ago", "Nh ago", "Nd ago" ("—" for a missing or invalid time).
export const ago = (iso, now = Date.now()) => {
  const time = iso ? new Date(iso).getTime() : NaN;
  if (Number.isNaN(time)) return "—";
  const seconds = Math.max(0, Math.floor((now - time) / 1000));
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
};

// Edited timestamp for editors and documents: "Edited HH:MM", "Edited Yesterday", "Edited Mon D", "Edited Mon D, YYYY".
export function formatEditedAt(iso, now = new Date(), { prefix = "Edited" } = {}) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const hhmm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const sameDay = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  if (sameDay(d, now)) return `${prefix} ${hhmm}`;
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (sameDay(d, yesterday)) return `${prefix} Yesterday`;
  const monthDay = `${MONTHS[d.getMonth()]} ${d.getDate()}`;
  return d.getFullYear() === now.getFullYear() ? `${prefix} ${monthDay}` : `${prefix} ${monthDay}, ${d.getFullYear()}`;
}
