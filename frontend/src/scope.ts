import type { Job } from "./types";

// Defaults are empty. The server session can supply extra patterns.
const DEFAULT_PATTERNS: string[] = [];
const DEFAULT_DOMAINS: string[] = [];

export function excludedFromBranchView(job: Job, extra: string[] = []): boolean {
  const refs = (job.refs || []).join(" ");
  const blob = [job.customer, job.contact_email, job.ask, refs].join(" ").toLowerCase();
  const patterns = [...DEFAULT_PATTERNS, ...extra.map((item) => item.toLowerCase())];
  if (patterns.some((pattern) => pattern && blob.includes(pattern))) return true;
  const email = (job.contact_email || "").toLowerCase();
  return DEFAULT_DOMAINS.some((domain) => email.includes(`@${domain}`));
}
