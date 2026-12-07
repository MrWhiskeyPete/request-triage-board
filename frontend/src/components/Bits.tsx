import type { ReactNode } from "react";
import type { Job } from "../types";
import { money, ownerInitial, shortNeed } from "../format";

const tones: Record<string, string> = {
  neutral: "bg-surface2 text-muted",
  red: "bg-[var(--red-soft)] text-danger",
  amber: "bg-[var(--amber-soft)] text-warn",
  green: "bg-[var(--green-soft)] text-ok",
  blue: "bg-[var(--blue-soft)] text-accent",
  outline: "bg-transparent text-accent ring-1 ring-inset ring-[color:var(--accent)]",
  greenline: "bg-transparent text-ok ring-1 ring-inset ring-[color:var(--green)]",
  amberline: "bg-transparent text-warn ring-1 ring-inset ring-[color:var(--amber)]",
};

export function Chip({ children, tone = "neutral" }: { children: ReactNode; tone?: keyof typeof tones }) {
  return (
    <span className={`inline-flex items-center gap-1 rounded-md px-1.5 py-[1px] text-[11px] font-medium leading-4 ${tones[tone]}`}>
      {children}
    </span>
  );
}

export function OwnerDot({ owner }: { owner: string | null | undefined }) {
  const name = owner || "Outside sales";
  const color =
    name === "Supplier" ? "var(--amber)" : name === "Inside" ? "var(--green)" : name === "Customer" ? "var(--slate)" : "var(--accent)";
  return (
    <span className="inline-flex items-center gap-1.5 text-[12px] text-ink">
      <span
        className="grid h-5 w-5 place-items-center rounded-full text-[10px] font-semibold text-white"
        style={{ background: color }}
      >
        {ownerInitial(name)}
      </span>
      <span className="hidden sm:inline">{name}</span>
    </span>
  );
}

export function JobBadges({ job, today }: { job: Job; today: string }) {
  const flags = job.flags || {};
  const need = shortNeed(job.need_date, today);
  const overdue = Boolean(job.need_date && job.need_date < today);
  const dueToday = job.need_date === today;
  const needTone = overdue || (dueToday && flags.ack_due) ? "red" : dueToday || (job.need_date && job.need_date > today) ? "amber" : "neutral";
  const drafts = Number(flags.drafts || 0) || (job.has_draft ? 1 : 0);
  return (
    <div className="mt-2 flex flex-wrap items-center gap-1">
      {Boolean(flags.asap) && <Chip tone="red">ASAP</Chip>}
      {need && <Chip tone={needTone === "red" ? "red" : needTone === "amber" ? "amber" : "neutral"}>{need}</Chip>}
      {(Boolean(flags.ack_due) || Boolean(flags.ack_required)) && <Chip tone="red">Ack due</Chip>}
      {job.rfq_count > 0 && <Chip>{job.rfq_count} RFQ{job.rfq_count === 1 ? "" : "s"}</Chip>}
      {drafts > 0 && <Chip tone="amberline">{drafts > 1 ? `${drafts} Drafts` : "Draft"}</Chip>}
      {job.has_sms && <Chip>SMS</Chip>}
      {Boolean(flags.your_move) && <Chip tone="outline">Your move</Chip>}
      {Boolean(flags.moving) && <Chip tone="greenline">Moving</Chip>}
      {Boolean(flags.customer_chasing_no_reply) && <Chip tone="red">Customer chasing</Chip>}
      {Boolean(flags.customer_chasing) && !flags.customer_chasing_no_reply && (
        <Chip tone="greenline">Customer chasing</Chip>
      )}
    </div>
  );
}

export function RefChips({ job }: { job: Job }) {
  const chips = [job.id];
  for (const ref of job.refs || []) {
    if (chips.length >= 4) break;
    if (!chips.some((chip) => chip.replace(/\s/g, "") === ref.replace(/\s/g, ""))) chips.push(ref);
  }
  if (job.po_number && !chips.some((chip) => chip.includes(job.po_number || "___"))) chips.splice(1, 0, `PO ${job.po_number}`);
  if (job.quote_number && !chips.some((chip) => chip.includes(job.quote_number || "___"))) chips.splice(1, 0, job.quote_number);
  return (
    <div className="mt-2 flex flex-wrap gap-1">
      {chips.slice(0, 4).map((chip) => (
        <span key={chip} className="mono rounded bg-surface2 px-1.5 py-0.5 text-[10.5px] tracking-tight text-muted">
          {chip}
        </span>
      ))}
    </div>
  );
}

export function Price({ value }: { value: number | null }) {
  return <span className="num shrink-0 text-[13px] font-semibold text-ink">{value == null ? "—" : money(value)}</span>;
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-[10px] font-semibold uppercase tracking-[0.08em] text-faint">{label}</span>
      {children}
    </label>
  );
}

export const fieldClass =
  "h-8 w-full rounded-lg border border-line bg-surface px-2 text-[13px] outline-none focus:border-accent";
