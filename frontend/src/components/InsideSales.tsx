import { useState, type MouseEvent } from "react";
import type { Job, Status } from "../types";
import { money, shortNeed } from "../format";

export type SalesView = "inside" | "outside_sales" | "waiting" | "pipeline";
export type PartyFilter = "all" | "vendor" | "customer";

const SECTIONS: {
  type: "send_rfqs" | "build_quote" | "chase_vendor" | "enter_order";
  title: string;
  subtitle: string;
  action: string;
  dot: string;
}[] = [
  {
    type: "send_rfqs",
    title: "Send Vendor RFQs",
    subtitle: "Customer needs pricing — send supplier RFQs",
    action: "Send vendor RFQs",
    dot: "var(--accent)",
  },
  {
    type: "build_quote",
    title: "Build the customer quote",
    subtitle: "Vendor quotes are in — ready to build customer quote",
    action: "Build quote",
    dot: "#3b6dcc",
  },
  {
    type: "chase_vendor",
    title: "Chase Vendor",
    subtitle: "Follow up with supplier for overdue pricing or tracking",
    action: "Chase vendor",
    dot: "var(--amber)",
  },
  {
    type: "enter_order",
    title: "Enter Order / PO",
    subtitle: "Customer PO received — enter order in the ERP",
    action: "Enter order",
    dot: "#6254b5",
  },
];

const RANK: Record<Status, number> = { red: 0, yellow: 1, green: 2, gray: 3 };

export function sortAction(jobs: Job[]): Job[] {
  return [...jobs].sort((a, b) => {
    const status = (RANK[a.status] ?? 9) - (RANK[b.status] ?? 9);
    if (status) return status;
    const opened = (a.opened || a.last_activity || "9999").localeCompare(b.opened || b.last_activity || "9999");
    if (opened) return opened;
    return a.id.localeCompare(b.id);
  });
}

function urgency(status: Status): { label: string; color: string } {
  if (status === "red") return { label: "Urgent", color: "var(--red)" };
  if (status === "yellow") return { label: "Needs Attention", color: "var(--amber)" };
  if (status === "gray") return { label: "Closed", color: "var(--faint)" };
  return { label: "On Track", color: "var(--green)" };
}

function ageBits(job: Job, today: string): string[] {
  const bits: string[] = [];
  if (job.idle_business_days != null) bits.push(`${job.idle_business_days}d idle`);
  const need = shortNeed(job.need_date, today);
  if (need) bits.push(job.need_date && job.need_date < today ? `Need ${need}` : `Need ${need}`);
  if (bits.length === 0 && job.stage) bits.push(job.stage);
  return bits;
}

function fallbackAction(job: Job): string {
  if (job.inside_action_type === "send_rfqs") return `Send supplier RFQs for ${job.ask}`;
  if (job.inside_action_type === "build_quote") return `Build the customer quote in the ERP for ${job.ask}`;
  if (job.inside_action_type === "chase_vendor") return `Follow up with the supplier on ${job.ask}`;
  if (job.inside_action_type === "enter_order") {
    return `Enter the order in the ERP for PO ${job.po_number || "the customer PO"} — ${job.ask}`;
  }
  return job.next_action || job.ask;
}

function instructionFor(job: Job, section?: (typeof SECTIONS)[number]): string {
  if (section) return job.inside_action || fallbackAction(job);
  return job.next_action || job.inside_action || job.ask;
}

async function copyText(value: string) {
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    const area = document.createElement("textarea");
    area.value = value;
    area.setAttribute("readonly", "");
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
}

export function ActionCard({
  job,
  today,
  selected,
  onOpen,
  section,
}: {
  job: Job;
  today: string;
  selected: boolean;
  onOpen: (id: string) => void;
  section?: (typeof SECTIONS)[number];
}) {
  const urge = urgency(job.status);
  const refs = job.refs || [];
  const instruction = instructionFor(job, section);
  const action = section?.action || "Open job";
  const [copied, setCopied] = useState(false);
  const moneyBits = [
    job.quote_number ? `Quote ${job.quote_number}` : "",
    job.po_number ? `PO ${job.po_number}` : "",
    job.est_value != null ? money(job.est_value) : "",
  ].filter(Boolean);

  function open() {
    onOpen(job.id);
  }

  async function copy(event: MouseEvent) {
    event.stopPropagation();
    const payload = [job.id, job.customer, instruction, job.contact || "", refs.join(", "), ...moneyBits].filter(Boolean).join("\n");
    await copyText(payload);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1600);
  }

  return (
    <article
      className="queue-card"
      data-selected={selected ? "true" : "false"}
      tabIndex={0}
      aria-label={`${job.customer}, ${job.id}, ${urge.label}`}
      onClick={open}
      onKeyDown={(event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        if ((event.target as HTMLElement).closest("button")) return;
        event.preventDefault();
        open();
      }}
    >
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
            <h3 className="text-[15px] font-semibold tracking-[-0.02em] text-ink">{job.customer}</h3>
            <span className="mono text-[12px] text-muted">{job.id}</span>
          </div>
          <p className="mt-1 text-[13px] leading-5 text-muted">{job.ask}</p>
        </div>
        <div className="flex shrink-0 flex-col items-end gap-1">
          <span className="status-idle" style={{ ["--status" as string]: urge.color }}>
            <i />
            <span style={{ color: urge.color }} className="font-medium">{urge.label}</span>
          </span>
          <span className="status-idle text-faint">{ageBits(job, today).join(" · ")}</span>
        </div>
      </div>
      <div className="mt-4 flex flex-wrap items-start gap-3">
        <button type="button" className="queue-action" onClick={open}>
          {action}
        </button>
        <p className="min-w-[12rem] flex-1 pt-1 text-[13.5px] font-medium leading-5 tracking-[-0.01em] text-ink">{instruction}</p>
        <button type="button" className="queue-copy" onClick={copy}>
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <div className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line pt-3 text-[12px] text-muted">
        <span>{job.contact || "No contact"}</span>
        {job.contact_email && <span>{job.contact_email}</span>}
        {job.contact_phone && <span className="num">{job.contact_phone}</span>}
        {refs.map((ref) => (
          <span key={ref} className="mono text-[11.5px] text-faint">{ref}</span>
        ))}
        {moneyBits.map((bit) => (
          <span key={bit} className="num">{bit}</span>
        ))}
      </div>
    </article>
  );
}

export function InsideQueue({
  jobs,
  today,
  selectedId,
  onOpen,
  mode,
  party,
}: {
  jobs: Job[];
  today: string;
  selectedId: string | null;
  onOpen: (id: string) => void;
  mode: SalesView;
  party: PartyFilter;
}) {
  if (jobs.length === 0) {
    return <Empty title="No matching jobs" body="Try another customer, or clear the search." />;
  }
  if (mode === "inside") {
    const groups = SECTIONS.map((section) => ({
      section,
      jobs: sortAction(jobs.filter((job) => job.ball_in_court === "inside_sales" && job.inside_action_type === section.type)),
    }));
    const any = groups.some((group) => group.jobs.length > 0);
    if (!any) {
      return (
        <Empty
          title="Inside sales is clear"
          body="Nothing is waiting on you. Vendor, customer, and outside-sales queues are on the other tabs."
        />
      );
    }
    return (
      <div className="scroll-thin h-full overflow-y-auto px-4 py-6 sm:px-6">
        <div className="mx-auto flex max-w-3xl flex-col gap-8">
          {groups.map(({ section, jobs: rows }) => (
            <section key={section.type} aria-label={section.title}>
              <header className="mb-3 flex items-end justify-between gap-3">
                <div>
                  <h2 className="flex items-center gap-2 text-[16px] font-semibold tracking-[-0.02em]">
                    <span className="h-1.5 w-1.5 rounded-full" style={{ background: section.dot }} />
                    {section.title}
                    <span className="section-count">{rows.length}</span>
                  </h2>
                  <p className="mt-1 pl-3.5 text-[12.5px] text-faint">{section.subtitle}</p>
                </div>
              </header>
              {rows.length === 0 ? (
                <p className="rounded-[12px] border border-dashed border-line px-4 py-5 text-[13px] text-muted">
                  Nothing in {section.title} right now.
                </p>
              ) : (
                <div className="flex flex-col gap-3">
                  {rows.map((job) => (
                    <ActionCard key={job.id} job={job} today={today} selected={job.id === selectedId} onOpen={onOpen} section={section} />
                  ))}
                </div>
              )}
            </section>
          ))}
        </div>
      </div>
    );
  }

  const rows = sortAction(
    jobs.filter((job) => {
      if (mode === "outside_sales") return job.ball_in_court === "outside_sales";
      if (party === "vendor") return job.ball_in_court === "vendor";
      if (party === "customer") return job.ball_in_court === "customer";
      return job.ball_in_court === "vendor" || job.ball_in_court === "customer";
    }),
  );
  const title = mode === "outside_sales" ? "Waiting on outside sales" : party === "vendor" ? "Waiting on Vendor" : party === "customer" ? "Waiting on Customer" : "Waiting on Vendor / Customer";
  if (rows.length === 0) {
    return <Empty title="Nothing in this queue" body="Try another tab, or clear the search." />;
  }
  return (
    <div className="scroll-thin h-full overflow-y-auto px-4 py-6 sm:px-6">
      <div className="mx-auto flex max-w-3xl flex-col gap-3">
        <h2 className="mb-1 text-[16px] font-semibold tracking-[-0.02em]">
          {title}
          <span className="section-count ml-2">{rows.length}</span>
        </h2>
        {rows.map((job) => (
          <ActionCard key={job.id} job={job} today={today} selected={job.id === selectedId} onOpen={onOpen} />
        ))}
      </div>
    </div>
  );
}

function Empty({ title, body }: { title: string; body: string }) {
  return (
    <div className="grid h-full place-items-center px-6 text-center">
      <div className="max-w-sm rounded-[12px] border border-dashed border-line bg-surface px-8 py-10 shadow-[var(--shadow)]">
        <div className="mx-auto mb-3 h-8 w-8 rounded-full border border-line bg-surface2" />
        <p className="text-[15px] font-semibold tracking-[-0.02em]">{title}</p>
        <p className="mt-1 text-[13px] leading-5 text-muted">{body}</p>
      </div>
    </div>
  );
}

export function QueueSkeleton() {
  return (
    <div className="scroll-thin h-full overflow-y-auto px-4 py-6 sm:px-6" aria-busy="true" aria-label="Loading the action queue">
      <div className="mx-auto flex max-w-3xl flex-col gap-8">
        {[0, 1, 2].map((section) => (
          <div key={section}>
            <div className="skel mb-3 h-4 w-48" />
            <div className="skel mb-3 h-3 w-72" />
            <div className="flex flex-col gap-3">
              {[0, 1].map((card) => (
                <div key={card} className="rounded-[12px] border border-line bg-surface p-4">
                  <div className="skel h-4 w-2/3" />
                  <div className="skel mt-3 h-3 w-full" />
                  <div className="skel mt-4 h-8 w-40" />
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function salesCounts(jobs: Job[]) {
  const inside = jobs.filter((job) => job.ball_in_court === "inside_sales");
  return {
    inside: inside.length,
    send_rfqs: inside.filter((job) => job.inside_action_type === "send_rfqs").length,
    build_quote: inside.filter((job) => job.inside_action_type === "build_quote").length,
    chase_vendor: inside.filter((job) => job.inside_action_type === "chase_vendor").length,
    enter_order: inside.filter((job) => job.inside_action_type === "enter_order").length,
    outside: jobs.filter((job) => job.ball_in_court === "outside_sales").length,
    waiting: jobs.filter((job) => job.ball_in_court === "vendor" || job.ball_in_court === "customer").length,
    vendor: jobs.filter((job) => job.ball_in_court === "vendor").length,
    customer: jobs.filter((job) => job.ball_in_court === "customer").length,
  };
}
