import type { Job, SortKey, Status } from "./types";

export function money(value: number | null | undefined, compact = false): string {
  if (value == null || Number.isNaN(value)) return "—";
  if (compact && Math.abs(value) >= 10000) {
    const thousands = value / 1000;
    const digits = thousands >= 100 || Number.isInteger(thousands) ? 1 : 1;
    const text = thousands.toFixed(digits).replace(/\.0$/, "");
    return `$${text}K`;
  }
  if (compact && Math.abs(value) >= 1000) {
    const thousands = value / 1000;
    return `$${thousands.toFixed(1).replace(/\.0$/, "")}K`;
  }
  const cents = Math.round(value * 100) % 100 !== 0;
  return value.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: cents ? 2 : 0,
    maximumFractionDigits: 2,
  });
}

export function ptToday(now = new Date()): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/Los_Angeles",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(now);
}

export function shortNeed(value: string | null, today = ptToday()): string {
  if (!value) return "";
  if (value === today) return "Today";
  const [, month, day] = value.split("-");
  return `${Number(month)}/${Number(day)}`;
}

export function formatStamp(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Los_Angeles",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
}

export function formatClock(value: string | null | undefined): string {
  if (!value) return "not yet";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Los_Angeles",
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
}

const RANK: Record<Status, number> = { red: 0, yellow: 1, green: 2, gray: 3 };

export function sortJobs(jobs: Job[], sort: SortKey): Job[] {
  const copy = [...jobs];
  copy.sort((a, b) => {
    if (sort === "value") return (b.est_value || 0) - (a.est_value || 0);
    if (sort === "activity") return (b.last_activity || "").localeCompare(a.last_activity || "");
    if (sort === "need") {
      const ad = a.need_date || "9999-99-99";
      const bd = b.need_date || "9999-99-99";
      if (ad !== bd) return ad < bd ? -1 : 1;
    }
    const status = RANK[a.status] - RANK[b.status];
    if (status) return status;
    const ap = a.flags?.ack_due || a.flags?.asap ? 0 : 1;
    const bp = b.flags?.ack_due || b.flags?.asap ? 0 : 1;
    if (ap !== bp) return ap - bp;
    const ad = a.need_date || "9999-99-99";
    const bd = b.need_date || "9999-99-99";
    if (ad !== bd) return ad < bd ? -1 : 1;
    return (b.est_value || 0) - (a.est_value || 0) || a.id.localeCompare(b.id);
  });
  return copy;
}

export function outlookHref(job: Job): string {
  if (job.outlook_web_link) return job.outlook_web_link;
  const query = [job.po_number, job.quote_number, job.customer, job.id].filter(Boolean).join(" ");
  return `https://outlook.office.com/mail/search?q=${encodeURIComponent(query)}`;
}

export function statusColor(status: Status): string {
  if (status === "red") return "var(--red)";
  if (status === "yellow") return "var(--amber)";
  if (status === "green") return "var(--green)";
  return "var(--slate)";
}

export function ownerInitial(owner: string | null | undefined): string {
  const name = (owner || "Outside sales").trim();
  if (name === "Inside sales" || name === "Inside") return "I";
  if (name === "Supplier") return "S";
  if (name === "Customer") return "C";
  return name.slice(0, 1).toUpperCase();
}
