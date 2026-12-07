import { useState, type ReactNode } from "react";
import { Mail, MessageSquare, StickyNote, X } from "lucide-react";
import { Chip, Field, fieldClass } from "./Bits";
import { formatStamp, money, outlookHref, statusColor } from "../format";
import { OWNERS, PRIORITIES, STAGES, type Job, type LineItem, type SupplierRfq, type TimelineEvent } from "../types";
import { request } from "../api";

type Tab = "all" | "email" | "sms" | "drafts";

export function Drawer({
  job,
  busy,
  onClose,
  onPatch,
  onAction,
  onReload,
  onDraft,
  readOnly = false,
}: {
  job: Job;
  busy: boolean;
  onClose: () => void;
  onPatch: (patch: Record<string, unknown>) => void;
  onAction: (action: "quoted" | "delivered" | "lost") => void;
  onReload: () => void;
  onDraft: (seed?: { draft_type?: string; to?: string; subject?: string; body?: string }) => void;
  readOnly?: boolean;
}) {
  const [tab, setTab] = useState<Tab>("all");
  const [note, setNote] = useState("");
  const [manual, setManual] = useState("");
  const [supplierName, setSupplierName] = useState("");
  const pending = (job.draft_queue || []).filter((draft) => draft.status === "pending");
  const events = (job.timeline_events || []).filter((event) => {
    if (tab === "email") return event.event_type.startsWith("email") && event.event_type !== "email_draft";
    if (tab === "sms") return event.event_type.startsWith("sms");
    if (tab === "drafts") return event.event_type === "email_draft";
    return true;
  });
  return (
    <aside className="flex h-full w-full flex-col border-l border-line bg-surface shadow-[var(--shadow)] xl:w-[420px]">
      <header className="border-b border-line px-5 py-4">
        <div className="flex items-start justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <span className="mono text-[12px] font-semibold">{job.id}</span>
              <span
                className="rounded-full px-2 py-0.5 text-[11px] font-medium"
                style={{ background: "var(--surface-2)", color: statusColor(job.status) }}
              >
                {job.status_reason}
              </span>
            </div>
            {readOnly ? (
              <h2 className="mt-1 text-[16px] font-semibold tracking-[-0.02em]">{job.customer}</h2>
            ) : (
              <input
                aria-label="Customer"
                defaultValue={job.customer}
                key={`${job.id}-customer-${job.customer}`}
                onBlur={(event) => event.target.value !== job.customer && onPatch({ customer: event.target.value })}
                className="mt-1 w-full bg-transparent text-[15px] font-semibold outline-none"
              />
            )}
          </div>
          <button aria-label="Close job" onClick={onClose} className="rounded-lg p-1 text-muted hover:bg-surface2">
            <X size={16} />
          </button>
        </div>
        {readOnly ? (
          <p className="mt-1 text-[12.5px] leading-snug text-muted">{job.ask}</p>
        ) : (
          <textarea
            aria-label="Ask"
            defaultValue={job.ask}
            key={`${job.id}-ask`}
            rows={2}
            onBlur={(event) => event.target.value !== job.ask && onPatch({ ask: event.target.value })}
            className="mt-1 w-full resize-none bg-transparent text-[12.5px] leading-snug text-muted outline-none"
          />
        )}
        <p className="mt-1 text-[12px] text-muted">
          {[job.contact, job.contact_email, job.contact_phone].filter(Boolean).join(" · ") || "No contact on file"}
        </p>
        {pending.length > 0 && !readOnly && (
          <p className="mt-2 rounded-lg bg-[var(--amber-soft)] px-2 py-1 text-[12px] text-warn">
            {pending.length} Outlook draft{pending.length === 1 ? "" : "s"} queued — not sent
          </p>
        )}
      </header>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-5 py-4">
        {!readOnly && (
          <HandoffCard
            key={`${job.id}:${job.ball_in_court}:${job.inside_action_type}:${job.inside_action}:${job.ball_in_court_locked}`}
            job={job}
            onPatch={onPatch}
          />
        )}
        {readOnly ? (
          <dl className="grid grid-cols-2 gap-x-4 gap-y-4 text-[13px]">
            <Static label="Next step" value={job.inside_action || job.next_action || "—"} wide />
            <Static label="Stage" value={job.stage} />
            <Static label="Owner" value={job.owner || "—"} />
            <Static label="Need date" value={job.need_date || "—"} />
            <Static label="Promise date" value={job.promise_date || "—"} />
            <Static label="Est. value" value={money(job.est_value)} />
            <Static label="Priority" value={job.priority || "—"} />
            <Static label="Quote #" value={job.quote_number || "—"} mono />
            <Static label="PO #" value={job.po_number || "—"} mono />
            <Static label="Sales order #" value={job.so_number || "—"} mono />
            <Static label="Tracking #" value={job.tracking_number || "—"} mono />
          </dl>
        ) : (
        <div className="grid grid-cols-2 gap-2">
          <Field label="Stage">
            <select className={fieldClass} value={job.stage} onChange={(event) => onPatch({ stage: event.target.value })}>
              {STAGES.map((stage) => (
                <option key={stage}>{stage}</option>
              ))}
            </select>
          </Field>
          <Field label="Owner">
            <select className={fieldClass} value={job.owner || "Outside sales"} onChange={(event) => onPatch({ owner: event.target.value })}>
              {[...OWNERS, ...(job.owner && !OWNERS.includes(job.owner as (typeof OWNERS)[number]) ? [job.owner] : [])].map((owner) => (
                <option key={owner}>{owner}</option>
              ))}
            </select>
          </Field>
          <Field label="Need date">
            <input className={fieldClass} type="date" value={job.need_date || ""} onChange={(event) => onPatch({ need_date: event.target.value || null })} />
          </Field>
          <Field label="Promise date">
            <input className={fieldClass} type="date" value={job.promise_date || ""} onChange={(event) => onPatch({ promise_date: event.target.value || null })} />
          </Field>
          <Field label="Est. value ($)">
            <input
              className={`${fieldClass} num`}
              defaultValue={job.est_value ?? ""}
              key={`${job.id}-value-${job.est_value ?? ""}`}
              onBlur={(event) => {
                const raw = event.target.value.trim();
                onPatch({ est_value: raw === "" ? null : Number(raw) });
              }}
            />
          </Field>
          <Field label="Priority">
            <select className={fieldClass} value={job.priority || ""} onChange={(event) => onPatch({ priority: event.target.value || null })}>
              <option value="">—</option>
              {PRIORITIES.map((priority) => (
                <option key={priority}>{priority}</option>
              ))}
            </select>
          </Field>
          <Field label="Quote #">
            <input className={`${fieldClass} mono`} defaultValue={job.quote_number || ""} key={`${job.id}-q`} onBlur={(event) => onPatch({ quote_number: event.target.value })} />
          </Field>
          <Field label="PO #">
            <input className={`${fieldClass} mono`} defaultValue={job.po_number || ""} key={`${job.id}-po`} onBlur={(event) => onPatch({ po_number: event.target.value })} />
          </Field>
          <Field label="Sales order #">
            <input className={`${fieldClass} mono`} defaultValue={job.so_number || ""} key={`${job.id}-so`} onBlur={(event) => onPatch({ so_number: event.target.value })} />
          </Field>
          <Field label="Tracking #">
            <input className={`${fieldClass} mono`} defaultValue={job.tracking_number || ""} key={`${job.id}-tr`} onBlur={(event) => onPatch({ tracking_number: event.target.value })} />
          </Field>
        </div>
        )}
        {!readOnly && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          <button className="h-8 rounded-lg border border-line px-2.5 text-[12px] font-medium" onClick={() => onAction("quoted")}>Quoted</button>
          <button className="h-8 rounded-lg border border-line px-2.5 text-[12px] font-medium" onClick={() => onAction("delivered")}>Delivered</button>
          <button className="h-8 rounded-lg border border-line px-2.5 text-[12px] font-medium" onClick={() => onAction("lost")}>Lost</button>
          <a className="inline-flex h-8 items-center rounded-lg border border-line px-2.5 text-[12px] font-medium" href={outlookHref(job)} target="_blank" rel="noreferrer">
            Open in Outlook
          </a>
          <button className="h-8 rounded-lg bg-accent px-2.5 text-[12px] font-semibold text-white" onClick={() => onDraft()}>
            Queue Outlook Draft
          </button>
        </div>
        )}
        <Section title="Line items">
          <LineItems job={job} onPatch={onPatch} readOnly={readOnly} />
        </Section>
        <Section
          title="Linked supplier RFQs & quotes"
        >
          <p className="mb-2 text-[11px] leading-snug text-faint">
            Do not include the end-customer name. Ask for reseller pricing and freight to the destination warehouse.
          </p>
          <div className="space-y-2">
            {(job.supplier_rfqs || []).map((rfq) => (
              <RfqRow key={rfq.id} rfq={rfq} customer={job.customer} ask={job.ask} onReload={onReload} onDraft={onDraft} readOnly={readOnly} />
            ))}
            {(job.supplier_rfqs || []).length === 0 && <p className="text-[12px] text-faint">No supplier RFQs yet.</p>}
          </div>
          {!readOnly && <div className="mt-2 flex gap-1">
            <input value={supplierName} onChange={(event) => setSupplierName(event.target.value)} placeholder="Add supplier" className={fieldClass} />
            <button
              className="h-8 shrink-0 rounded-lg border border-line px-2 text-[12px]"
              onClick={async () => {
                if (!supplierName.trim()) return;
                await request(`/api/jobs/${job.id}/rfqs`, {
                  method: "POST",
                  body: JSON.stringify({ supplier_name: supplierName.trim(), status: "draft", ship_to_branch: "Warehouse A" }),
                });
                setSupplierName("");
                onReload();
              }}
            >
              Add
            </button>
          </div>}
        </Section>
        <Section title="Email + SMS">
          <div className="mb-2 flex gap-1">
            {(["all", "email", "sms", "drafts"] as Tab[]).map((item) => (
              <button
                key={item}
                onClick={() => setTab(item)}
                className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${tab === item ? "bg-[var(--solid)] text-[var(--solid-text)]" : "text-muted"}`}
              >
                {item === "all" ? "All" : item === "email" ? "Emails" : item === "sms" ? "Texts" : "Drafts"}
              </button>
            ))}
          </div>
          <div className="space-y-2">
            {events.map((event) => (
              <TimelineRow key={event.id} event={event} />
            ))}
            {events.length === 0 && <p className="text-[12px] text-faint">{busy ? "Loading the timeline…" : "No messages in this view."}</p>}
          </div>
          {!readOnly && <div className="mt-2 flex gap-1">
            <input
              value={manual}
              onChange={(event) => setManual(event.target.value)}
              placeholder="Add a timeline note"
              className={fieldClass}
            />
            <button
              className="h-8 shrink-0 rounded-lg border border-line px-2 text-[12px]"
              onClick={async () => {
                if (!manual.trim()) return;
                await request(`/api/jobs/${job.id}/timeline`, {
                  method: "POST",
                  body: JSON.stringify({ event_type: "note", body: manual }),
                });
                setManual("");
                onReload();
              }}
            >
              Add
            </button>
          </div>}
        </Section>
        <Section title="Internal notes">
          <p className="mb-1 text-[11px] text-faint">Saved to job only — never emailed.</p>
          {(job.notes || []).map((item) => (
            <div key={item.id} className="mb-1 flex items-start justify-between gap-2 rounded-lg bg-surface2 px-2 py-1.5 text-[12px]">
              <span>{item.body}</span>
              {!readOnly && (
              <button
                className="text-faint"
                onClick={async () => {
                  await request(`/api/jobs/${job.id}/notes/${item.id}`, { method: "DELETE" });
                  onReload();
                }}
              >
                <X size={12} />
              </button>
              )}
            </div>
          ))}
          {!readOnly && <div className="mt-1 flex gap-1">
            <input value={note} onChange={(event) => setNote(event.target.value)} placeholder="Add a note" className={fieldClass} />
            <button
              className="h-8 shrink-0 rounded-lg border border-line px-2 text-[12px]"
              onClick={async () => {
                if (!note.trim()) return;
                await request(`/api/jobs/${job.id}/notes`, { method: "POST", body: JSON.stringify({ body: note }) });
                setNote("");
                onReload();
              }}
            >
              Save
            </button>
          </div>}
        </Section>
      </div>
    </aside>
  );
}

const COURTS = [
  ["inside_sales", "Inside Sales"],
  ["outside_sales", "Outside sales"],
  ["vendor", "Vendor"],
  ["customer", "Customer"],
  ["done", "Done"],
] as const;

const TASKS = [
  ["send_rfqs", "Send Vendor RFQs"],
  ["build_quote", "Build the customer quote"],
  ["chase_vendor", "Chase Vendor"],
  ["enter_order", "Enter Order / PO"],
  ["none", "None"],
] as const;

function HandoffCard({ job, onPatch }: { job: Job; onPatch: (patch: Record<string, unknown>) => void }) {
  const [court, setCourt] = useState(job.ball_in_court || "inside_sales");
  const [task, setTask] = useState(job.inside_action_type || "none");
  const [instruction, setInstruction] = useState(job.inside_action || "");
  const locked = Boolean(job.ball_in_court_locked);
  return (
    <section className="mb-4 rounded-xl border border-line bg-surface2 p-3">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h3 className="text-[12px] font-semibold">Handoff / Ball in Court</h3>
        {locked && (
          <span className="flex items-center gap-1 text-[11px] text-muted">
            Manual handoff
            <button type="button" className="font-semibold text-accent" onClick={() => onPatch({ ball_in_court_locked: 0 })}>
              Auto
            </button>
          </span>
        )}
      </div>
      <div className="flex flex-wrap gap-1">
        {COURTS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            onClick={() => setCourt(id)}
            className={`h-7 rounded-full px-2 text-[11px] font-medium ${court === id ? "pill-on" : "border border-line bg-surface text-ink"}`}
          >
            {label}
          </button>
        ))}
      </div>
      <label className="mt-2 block text-[11px] font-medium text-muted">
        Inside Sales Task
        <select
          aria-label="Inside Sales Task"
          value={task}
          onChange={(event) => setTask(event.target.value as (typeof TASKS)[number][0])}
          className="mt-1 h-8 w-full rounded-lg border border-line bg-surface px-2 text-[12px] text-ink"
        >
          {TASKS.map(([id, label]) => (
            <option key={id} value={id}>{label}</option>
          ))}
        </select>
      </label>
      <label className="mt-2 block text-[11px] font-medium text-muted">
        Instruction for Inside Sales
        <input
          aria-label="Instruction for Inside Sales"
          value={instruction}
          onChange={(event) => setInstruction(event.target.value)}
          className="mt-1 h-8 w-full rounded-lg border border-line bg-surface px-2 text-[12px] text-ink"
        />
      </label>
      <button
        type="button"
        className="mt-2 h-8 rounded-lg bg-accent px-3 text-[12px] font-semibold text-white"
        onClick={() => onPatch({ ball_in_court: court, inside_action_type: task, inside_action: instruction })}
      >
        Save handoff
      </button>
    </section>
  );
}

function Static({ label, value, mono = false, wide = false }: { label: string; value: string; mono?: boolean; wide?: boolean }) {
  return (
    <div className={wide ? "col-span-2" : undefined}>
      <dt className="text-[10px] font-semibold uppercase tracking-[0.08em] text-faint">{label}</dt>
      <dd className={`mt-1 leading-5 ${mono ? "mono" : ""}`}>{value}</dd>
    </div>
  );
}

function Section({ title, children, action }: { title: string; children: ReactNode; action?: ReactNode }) {
  return (
    <section className="mt-6 border-t border-line pt-4">
      <div className="mb-3 flex items-center justify-between">
        <h3 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-muted">{title}</h3>
        {action}
      </div>
      {children}
    </section>
  );
}

function LineItems({ job, onPatch, readOnly }: { job: Job; onPatch: (patch: Record<string, unknown>) => void; readOnly: boolean }) {
  const items = job.line_items || [];
  if (readOnly) {
    if (items.length === 0) return <p className="text-[12px] text-faint">No line items.</p>;
    return (
      <ul className="space-y-1 text-[12px]">
        {items.map((item, index) => (
          <li key={`${item.sku}-${index}`} className="flex justify-between gap-2">
            <span className="mono">{item.sku}</span>
            <span className="flex-1">{item.description}</span>
            <span className="num">{item.qty} {item.uom || ""}</span>
          </li>
        ))}
      </ul>
    );
  }
  function save(next: LineItem[]) {
    onPatch({ line_items: next.filter((item) => item.sku || item.description) });
  }
  return (
    <div className="space-y-1">
      {items.map((item, index) => (
        <div key={`${item.sku}-${index}`} className="grid grid-cols-[1fr_1.4fr_52px_28px] gap-1 text-[12px]">
          <input className={fieldClass} defaultValue={item.sku || ""} aria-label="SKU" onBlur={(event) => {
            const next = [...items];
            next[index] = { ...item, sku: event.target.value };
            save(next);
          }} />
          <input className={fieldClass} defaultValue={item.description || ""} aria-label="Description" onBlur={(event) => {
            const next = [...items];
            next[index] = { ...item, description: event.target.value };
            save(next);
          }} />
          <input className={`${fieldClass} num`} defaultValue={item.qty ?? ""} aria-label="Qty" onBlur={(event) => {
            const next = [...items];
            next[index] = { ...item, qty: event.target.value };
            save(next);
          }} />
          <button className="text-faint" aria-label="Remove line" onClick={() => save(items.filter((_, itemIndex) => itemIndex !== index))}>
            <X size={14} />
          </button>
        </div>
      ))}
      <button className="text-[12px] font-medium text-accent" onClick={() => onPatch({ line_items: [...items, { sku: "", description: "", qty: 1, uom: "EA" }] })}>
        + Add line
      </button>
    </div>
  );
}

function RfqRow({
  rfq,
  customer,
  ask,
  onReload,
  onDraft,
  readOnly,
}: {
  rfq: SupplierRfq;
  customer: string;
  ask: string;
  onReload: () => void;
  onDraft: (seed?: { draft_type?: string; to?: string; subject?: string; body?: string }) => void;
  readOnly: boolean;
}) {
  return (
    <div className="rounded-lg border border-line p-2">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="text-[13px] font-semibold">{rfq.supplier_name}</div>
          <div className="text-[11px] text-muted">{[rfq.contact_name, rfq.contact_email].filter(Boolean).join(" · ")}</div>
        </div>
        {!readOnly && <button
          className="text-faint"
          aria-label="Delete RFQ"
          onClick={async () => {
            await request(`/api/rfqs/${rfq.id}`, { method: "DELETE" });
            onReload();
          }}
        >
          <X size={14} />
        </button>}
      </div>
      {readOnly ? (
        <p className="mt-1 text-[12px] text-muted">{rfq.status}{rfq.ship_to_branch ? ` · ${rfq.ship_to_branch}` : ""}{rfq.quoted_price == null ? "" : ` · ${money(rfq.quoted_price)}`}</p>
      ) : (
      <>
      <div className="mt-2 grid grid-cols-2 gap-1">
        <select
          className={fieldClass}
          value={rfq.status}
          onChange={async (event) => {
            await request(`/api/rfqs/${rfq.id}`, { method: "PATCH", body: JSON.stringify({ status: event.target.value }) });
            onReload();
          }}
        >
          {["draft", "sent", "replied", "quoted", "declined", "ooo", "selected"].map((status) => (
            <option key={status}>{status}</option>
          ))}
        </select>
        <select
          className={fieldClass}
          value={rfq.ship_to_branch || "Warehouse A"}
          onChange={async (event) => {
            await request(`/api/rfqs/${rfq.id}`, { method: "PATCH", body: JSON.stringify({ ship_to_branch: event.target.value }) });
            onReload();
          }}
        >
          <option>Warehouse A</option>
          <option>Warehouse B</option>
        </select>
      </div>
      <div className="mt-1 flex items-center justify-between text-[12px]">
        <span className="num text-muted">{rfq.quoted_price == null ? "No price yet" : money(rfq.quoted_price)}</span>
        <span className="text-muted">{rfq.lead_time || ""}</span>
      </div>
      {rfq.notes && <p className="mt-1 text-[12px] text-muted">{rfq.notes}</p>}
      <button
        className="mt-1 text-[12px] font-medium text-accent"
        onClick={() =>
          onDraft({
            draft_type: "supplier_rfq",
            to: rfq.contact_email || "",
            subject: `Reseller pricing — ${rfq.supplier_name}`,
            body: supplierBody(ask, rfq.ship_to_branch || "Warehouse A", customer),
          })
        }
      >
        Queue RFQ Draft
      </button>
      </>
      )}
    </div>
  );
}

function supplierBody(ask: string, branch: string, customer: string) {
  const cleaned = ask.replace(new RegExp(customer.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "ig"), "").trim();
  return `Hello,\n\nPlease quote your best reseller pricing and lead time for:\n\n${cleaned}\n\nPlease quote freight to ${branch}.\n\nThank you,\nOutside sales`;
}

function TimelineRow({ event }: { event: TimelineEvent }) {
  const sms = event.event_type.startsWith("sms");
  const draft = event.event_type === "email_draft";
  const Icon = sms ? MessageSquare : draft ? StickyNote : Mail;
  return (
    <div className="flex gap-2">
      <span className="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-full bg-surface2 text-muted">
        <Icon size={12} />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline justify-between gap-2">
          <span className="truncate text-[12px] font-semibold">{event.sender || event.event_type}</span>
          <span className="num shrink-0 text-[10px] text-faint">{formatStamp(event.event_ts)}</span>
        </div>
        {event.subject && <div className="truncate text-[11px] text-muted">{event.subject}</div>}
        <p className="text-[12px] leading-snug">{event.snippet || event.body}</p>
        {draft && <Chip tone="amber">Unsent draft</Chip>}
      </div>
    </div>
  );
}
