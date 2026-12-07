import { useState } from "react";
import { Chip, OwnerDot } from "./Bits";
import { formatStamp, money, shortNeed, statusColor } from "../format";
import { STAGES, type Job } from "../types";

export function PowerTable({
  jobs,
  today,
  selectedId,
  onOpen,
  onPatch,
  readOnly = false,
}: {
  jobs: Job[];
  today: string;
  selectedId: string | null;
  onOpen: (id: string) => void;
  onPatch: (id: string, patch: Record<string, unknown>) => void;
  readOnly?: boolean;
}) {
  const red = jobs.filter((job) => job.status === "red").length;
  const quoted = jobs.filter((job) => job.stage === "Quoted").length;
  const drafts = jobs.filter((job) => job.has_draft).length;
  const waiting = jobs.filter((job) => job.waiting_on_suppliers).length;
  const priced = jobs.filter((job) => job.est_value != null);
  const pipeline = priced.reduce((sum, job) => sum + (job.est_value || 0), 0);
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="grid grid-cols-2 gap-2 px-3 pt-3 lg:grid-cols-5">
        <Metric label="Needs action" value={String(red)} hint="red jobs" />
        <Metric label="Open pipeline" value={money(pipeline, true)} hint={`${priced.length} priced`} />
        <Metric label="Quoted" value={String(quoted)} hint="waiting on PO" />
        <Metric label="Unsent drafts" value={String(drafts)} hint="Outlook only" />
        <Metric label="Waiting on suppliers" value={String(waiting)} hint="RFQ out" />
      </div>
      <div className="scroll-thin min-h-0 flex-1 overflow-auto px-3 py-3">
        <table className="w-full min-w-[860px] border-separate border-spacing-0 text-left">
          <thead className="sticky top-0 z-10 bg-bg">
            <tr className="text-[10px] font-semibold uppercase tracking-[0.08em] text-faint">
              <th className="px-2 py-2 font-semibold">Status / ID</th>
              <th className="px-2 py-2 font-semibold">Customer & request</th>
              <th className="px-2 py-2 font-semibold">Stage</th>
              <th className="px-2 py-2 text-right font-semibold">Est. value</th>
              <th className="px-2 py-2 font-semibold">Owner</th>
              <th className="px-2 py-2 font-semibold">Need by</th>
              <th className="px-2 py-2 font-semibold">Last activity</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((job) => {
              const overdue = Boolean(job.need_date && job.need_date < today);
              return (
                <tr
                  key={job.id}
                  data-job={job.id}
                  onClick={() => onOpen(job.id)}
                  className={`cursor-pointer border-t border-line ${job.id === selectedId ? "bg-[var(--blue-soft)]" : "hover:bg-surface"}`}
                >
                  <td className="rounded-l-lg px-2 py-2 align-top">
                    <div className="flex items-center gap-2">
                      <span className="h-2 w-2 rounded-full" style={{ background: statusColor(job.status) }} />
                      <span className="mono text-[12px] font-medium">{job.id}</span>
                    </div>
                  </td>
                  <td className="max-w-[420px] px-2 py-2 align-top">
                    <div className="text-[13px] font-semibold leading-5">{job.customer}</div>
                    <div className="line-clamp-1 text-[12px] text-muted">{job.ask}</div>
                    <div className="mt-1 flex flex-wrap gap-1">
                      {job.po_number && <Chip>PO {job.po_number}</Chip>}
                      {job.quote_number && <Chip>{job.quote_number}</Chip>}
                      {job.has_draft && <Chip tone="amber">Draft</Chip>}
                      {job.has_sms && <Chip>SMS</Chip>}
                    </div>
                  </td>
                  <td className="px-2 py-2 align-top" onClick={(event) => event.stopPropagation()}>
                    {readOnly ? (
                      <span className="inline-flex h-7 items-center rounded-full bg-surface2 px-2 text-[12px]">{job.stage}</span>
                    ) : (
                      <select
                        aria-label={`Stage for ${job.id}`}
                        className="h-7 rounded-full border border-line bg-surface px-2 text-[12px]"
                        value={job.stage}
                        onChange={(event) => onPatch(job.id, { stage: event.target.value })}
                      >
                        {STAGES.map((stage) => (
                          <option key={stage}>{stage}</option>
                        ))}
                      </select>
                    )}
                  </td>
                  <td className="num px-2 py-2 text-right align-top text-[13px] font-medium" onClick={(event) => event.stopPropagation()}>
                    <ValueCell job={job} onPatch={onPatch} readOnly={readOnly} />
                  </td>
                  <td className="px-2 py-2 align-top">
                    <OwnerDot owner={job.owner} />
                  </td>
                  <td className={`num px-2 py-2 align-top text-[12px] ${overdue ? "font-semibold text-danger" : "text-muted"}`}>
                    {job.need_date ? shortNeed(job.need_date, today) : "—"}
                    {overdue && <div className="text-[10px] uppercase tracking-wide">Overdue</div>}
                  </td>
                  <td className="rounded-r-lg px-2 py-2 align-top text-[12px] text-muted">{formatStamp(job.last_activity)}</td>
                </tr>
              );
            })}
            {jobs.length === 0 && (
              <tr>
                <td colSpan={7} className="px-2 py-16 text-center text-[13px] text-muted">
                  No jobs match these filters.
                </td>
              </tr>
            )}
          </tbody>
        </table>
        <p className="mt-2 text-[11px] text-faint">J / K to move · Enter to open</p>
      </div>
    </div>
  );
}

function ValueCell({
  job,
  onPatch,
  readOnly,
}: {
  job: Job;
  onPatch: (id: string, patch: Record<string, unknown>) => void;
  readOnly: boolean;
}) {
  const [editing, setEditing] = useState(false);
  if (readOnly) {
    return <span className="num">{money(job.est_value)}</span>;
  }
  const [draft, setDraft] = useState("");
  if (!editing) {
    return (
      <button
        type="button"
        aria-label={`Estimate for ${job.id}`}
        onClick={() => {
          setDraft(job.est_value == null ? "" : String(job.est_value));
          setEditing(true);
        }}
        className="num w-full rounded-md px-1 text-right hover:bg-surface2"
      >
        {money(job.est_value)}
      </button>
    );
  }
  return (
    <input
      autoFocus
      aria-label={`Estimate for ${job.id}`}
      value={draft}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => {
        const next = draft.trim().replace(/[$,]/g, "");
        const value = next === "" ? null : Number(next);
        setEditing(false);
        if (value != null && Number.isNaN(value)) return;
        if (value === job.est_value || (value == null && job.est_value == null)) return;
        onPatch(job.id, { est_value: value });
      }}
      onKeyDown={(event) => {
        if (event.key === "Enter") event.currentTarget.blur();
        if (event.key === "Escape") setEditing(false);
      }}
      className="num w-24 rounded-md border border-accent bg-surface px-1 text-right outline-none"
    />
  );
}

function Metric({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <div className="card-shadow rounded-xl bg-surface px-3 py-2">
      <div className="text-[10px] font-semibold uppercase tracking-[0.08em] text-faint">{label}</div>
      <div className="num mt-0.5 text-[18px] font-semibold leading-6">{value}</div>
      <div className="text-[11px] text-muted">{hint}</div>
    </div>
  );
}
