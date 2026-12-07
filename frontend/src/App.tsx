import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Moon, Plus, RefreshCw, Search, Sun } from "lucide-react";
import { request } from "./api";
import { Kanban } from "./components/Kanban";
import { InsideQueue, QueueSkeleton, salesCounts, type PartyFilter } from "./components/InsideSales";
import { DraftModal, NewJobModal } from "./components/Modals";
import { Drawer } from "./components/Drawer";
import { PowerTable } from "./components/PowerTable";
import { Unmatched } from "./components/Unmatched";
import { money, outlookHref, ptToday, sortJobs } from "./format";
import { excludedFromBranchView } from "./scope";
import type { Job, QuickFilter, Session, SortKey, SyncStatus, TimelineEvent, View } from "./types";

const COLUMN_STAGE: Record<string, string> = {
  new: "New / Intake",
  rfq_out: "RFQ Out",
  quoted: "Quoted",
  po_fulfillment: "Order/PO",
  closed: "Delivered/Closed",
  lost: "Lost",
};

interface Toast {
  id: number;
  text: string;
  undo?: () => void;
}

export default function App() {
  const [theme, setTheme] = useState(() => localStorage.getItem("triage-theme") || "light");
  const [jobs, setJobs] = useState<Job[]>([]);
  const [unmatched, setUnmatched] = useState<TimelineEvent[]>([]);
  const [sync, setSync] = useState<SyncStatus | null>(null);
  const [view, setView] = useState<View>(() => (window.location.pathname.includes("/view") ? "inside" : "kanban"));
  const [quick, setQuick] = useState<QuickFilter>("all");
  const [ballCourt, setBallCourt] = useState<"all" | "inside_sales" | "outside_sales" | "vendor" | "customer">("all");
  const [party, setParty] = useState<PartyFilter>("all");
  const [branchOnly, setBranchOnly] = useState(true);
  const [excludePatterns, setExcludePatterns] = useState<string[]>([]);
  const [includeClosed, setIncludeClosed] = useState(false);
  const [customer, setCustomer] = useState("");
  const [sort, setSort] = useState<SortKey>("urgency");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<Job | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [syncOpen, setSyncOpen] = useState(false);
  const [draftOpen, setDraftOpen] = useState(false);
  const [draftSeed, setDraftSeed] = useState<{ draft_type?: string; to?: string; subject?: string; body?: string }>();
  const [creating, setCreating] = useState(false);
  const [readOnly, setReadOnly] = useState(() => window.location.pathname.includes("/view"));
  const [toasts, setToasts] = useState<Toast[]>([]);
  const searchRef = useRef<HTMLInputElement>(null);
  const today = ptToday();

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    localStorage.setItem("triage-theme", theme);
  }, [theme]);

  const load = useCallback(async () => {
    const session = await request<Session>("/api/session");
    const readonlyNow = session.role === "readonly";
    setReadOnly(readonlyNow);
    setExcludePatterns(session.branch_exclude_patterns || []);
    const [board, syncStatus, loose] = await Promise.all([
      request<{ jobs: Job[] }>("/api/jobs?include_closed=true"),
      request<SyncStatus>("/api/sync/status"),
      readonlyNow
        ? Promise.resolve({ messages: [] as TimelineEvent[] })
        : request<{ messages: TimelineEvent[] }>("/api/unmatched"),
    ]);
    setJobs(board.jobs);
    setSync(syncStatus);
    setUnmatched(loose.messages);
    setError("");
  }, []);

  useEffect(() => {
    if (!readOnly) return;
    setView((current) => (current === "kanban" || current === "table" || current === "unmatched" ? "inside" : current));
  }, [readOnly]);

  useEffect(() => {
    load()
      .catch((err: Error) => setError(err.message))
      .finally(() => setLoading(false));
    const timer = window.setInterval(() => {
      load().catch(() => undefined);
    }, 60000);
    return () => window.clearInterval(timer);
  }, [load]);

  const openJob = useCallback(async (id: string) => {
    setSelected(id);
    const summary = jobs.find((job) => job.id === id);
    if (summary) setDetail(summary);
    try {
      const full = await request<Job>(`/api/jobs/${id}`);
      setDetail(full);
      setJobs((current) => current.map((job) => (job.id === id ? { ...job, ...full } : job)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not open the job");
    }
  }, [jobs]);

  const toast = useCallback((text: string, undo?: () => void) => {
    const id = Date.now();
    setToasts((current) => [...current, { id, text, undo }]);
    window.setTimeout(() => setToasts((current) => current.filter((item) => item.id !== id)), 6000);
  }, []);

  const patch = useCallback(async (id: string, body: Record<string, unknown>) => {
    const updated = await request<Job>(`/api/jobs/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    setJobs((current) => current.map((job) => (job.id === id ? { ...job, ...updated } : job)));
    setDetail((current) => (current?.id === id ? updated : current));
  }, []);

  const move = useCallback(async (id: string, column: string) => {
    const job = jobs.find((item) => item.id === id);
    if (!job || job.kanban_column === column) return;
    const stage = column === "po_fulfillment" && job.stage === "In fulfillment" ? job.stage : COLUMN_STAGE[column];
    const previous = job.stage;
    setJobs((current) => current.map((item) => (item.id === id ? { ...item, stage, kanban_column: column } : item)));
    try {
      await patch(id, { stage });
      toast(`Moved ${id} to ${stage}`, () => {
        patch(id, { stage: previous }).catch((err: Error) => setError(err.message));
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not move the job");
      load().catch(() => undefined);
    }
  }, [jobs, load, patch, toast]);

  const openJobs = useMemo(
    () => jobs.filter((job) => job.kanban_column !== "closed" && job.kanban_column !== "lost"),
    [jobs],
  );
  const customers = useMemo(() => {
    const source = !readOnly && view === "inside" && branchOnly
      ? jobs.filter((job) => !excludedFromBranchView(job, excludePatterns))
      : jobs;
    return [...new Set(source.map((job) => job.customer))].sort((a, b) => a.localeCompare(b));
  }, [branchOnly, excludePatterns, jobs, readOnly, view]);
  const visible = useMemo(() => {
    let rows = includeClosed ? jobs : openJobs;
    if (ballCourt !== "all") rows = rows.filter((job) => job.ball_in_court === ballCourt);
    if (quick === "red") rows = rows.filter((job) => job.status === "red");
    if (quick === "needs") rows = rows.filter((job) => job.needs_me);
    if (quick === "draft") rows = rows.filter((job) => job.has_draft);
    if (quick === "sms") rows = rows.filter((job) => job.has_sms);
    if (quick === "suppliers") rows = rows.filter((job) => job.waiting_on_suppliers);
    if (customer) rows = rows.filter((job) => job.customer === customer);
    const needle = search.trim().toLowerCase();
    if (needle) {
      rows = rows.filter((job) => {
        const blob = job.search_text || [job.id, job.customer, job.contact, job.ask, job.po_number, job.quote_number, job.so_number, job.tracking_number, ...(job.refs || [])].join(" ");
        return blob.toLowerCase().includes(needle);
      });
    }
    return sortJobs(rows, sort);
  }, [ballCourt, customer, includeClosed, jobs, openJobs, quick, search, sort]);

  const searched = useMemo(() => {
    let rows = jobs;
    if (customer) rows = rows.filter((job) => job.customer === customer);
    const needle = search.trim().toLowerCase();
    if (needle) {
      rows = rows.filter((job) => {
        const blob = job.search_text || [job.id, job.customer, job.contact, job.ask, job.po_number, job.quote_number, ...(job.refs || [])].join(" ");
        return blob.toLowerCase().includes(needle);
      });
    }
    if (!readOnly && branchOnly && (view === "inside" || view === "outside" || view === "waiting")) {
      rows = rows.filter((job) => !excludedFromBranchView(job, excludePatterns));
    }
    return rows;
  }, [branchOnly, customer, excludePatterns, jobs, readOnly, search, view]);
  const counts = salesCounts(searched);

  const priced = visible.filter((job) => job.kanban_column !== "closed" && job.kanban_column !== "lost" && job.est_value != null);
  const pipeline = priced.reduce((sum, job) => sum + (job.est_value || 0), 0);
  const selectedJob = detail && detail.id === selected ? detail : jobs.find((job) => job.id === selected) || null;

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null;
      const typing = Boolean(target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        searchRef.current?.focus();
        return;
      }
      if (typing) return;
      if (event.key === "Escape") {
        setSelected(null);
        setDraftOpen(false);
        return;
      }
      const ids = visible.map((job) => job.id);
      if (["j", "k", "ArrowDown", "ArrowUp"].includes(event.key) && ids.length) {
        event.preventDefault();
        const index = Math.max(0, ids.indexOf(selected || ids[0]));
        const delta = event.key === "j" || event.key === "ArrowDown" ? 1 : -1;
        const next = ids[Math.min(ids.length - 1, Math.max(0, index + delta))];
        if (next) openJob(next).catch(() => undefined);
        return;
      }
      if (!selected || readOnly) return;
      if (event.key.toLowerCase() === "q") patch(selected, { stage: "Quoted" }).catch((err: Error) => setError(err.message));
      if (event.key.toLowerCase() === "d") patch(selected, { stage: "Delivered/Closed" }).catch((err: Error) => setError(err.message));
      if (event.key.toLowerCase() === "g") setDraftOpen(true);
      if (event.key.toLowerCase() === "o" && selectedJob) window.open(outlookHref(selectedJob), "_blank", "noopener");
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [openJob, patch, readOnly, selected, selectedJob, visible]);

  async function refresh() {
    setRefreshing(true);
    try {
      await request("/api/sync/trigger", { method: "POST", body: JSON.stringify({ source: "all" }) });
      await load();
      toast("Refresh queued. Outlook will save drafts only — nothing is sent.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Refresh failed");
    } finally {
      setRefreshing(false);
    }
  }

  const outlook = sync?.sources.find((source) => source.source === "outlook");
  const phone = sync?.sources.find((source) => source.source === "phone_link");
  const pending = (sync?.pending_triggers.length || 0) > 0;
  const syncLabel = pending ? "Refresh queued" : outlook?.last_sync_at ? `Synced ${new Date(outlook.last_sync_at).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: "America/Los_Angeles" })} PT` : "Collector idle";

  const pills: { id: QuickFilter; label: string; count: number; dot?: string }[] = [
    { id: "all", label: "All Open", count: openJobs.length },
    { id: "red", label: "Red Only", count: openJobs.filter((job) => job.status === "red").length, dot: "var(--red)" },
    { id: "needs", label: "Needs Me", count: openJobs.filter((job) => job.needs_me).length },
    { id: "draft", label: "Has Unsent Draft", count: openJobs.filter((job) => job.has_draft).length },
    { id: "sms", label: "Has SMS", count: openJobs.filter((job) => job.has_sms).length },
    { id: "suppliers", label: "Waiting on Suppliers", count: openJobs.filter((job) => job.waiting_on_suppliers).length },
  ];

  return (
    <div className="flex h-full min-h-0 flex-col bg-bg text-ink">
      <header className="flex flex-wrap items-center gap-2 border-b border-line bg-surface px-4 py-2.5">
        <div className="grid h-8 w-8 place-items-center rounded-[8px] bg-[var(--solid)] text-[11px] font-semibold tracking-tight text-[var(--solid-text)]">
          BC
        </div>
        <div className="mr-1 leading-tight">
          <div className="text-[13px] font-semibold tracking-[-0.02em]">{readOnly ? "Inside Sales Board" : "Request Triage Board"}</div>
          <div className="text-[11px] text-faint">{readOnly ? "Inside-sales action queue" : "Request Triage"}</div>
        </div>
        <div className="flex flex-wrap rounded-[10px] bg-surface2 p-1 text-[12px] font-medium">
          {readOnly ? (
            <>
              <ViewButton active={view === "inside"} onClick={() => setView("inside")}>
                Inside Sales To-Do
                <Count n={counts.inside} />
              </ViewButton>
              <ViewButton active={view === "outside"} onClick={() => setView("outside")}>
                Waiting on outside sales
                <Count n={counts.outside} />
              </ViewButton>
              <ViewButton active={view === "waiting"} onClick={() => setView("waiting")}>
                Waiting on Vendor / Customer
                <Count n={counts.waiting} />
              </ViewButton>
              <ViewButton active={view === "pipeline"} onClick={() => setView("pipeline")}>Full Pipeline</ViewButton>
            </>
          ) : (
            <>
              <ViewButton active={view === "kanban"} onClick={() => setView("kanban")}>Kanban</ViewButton>
              <ViewButton active={view === "table"} onClick={() => setView("table")}>Power Table</ViewButton>
              <ViewButton active={view === "inside"} onClick={() => setView("inside")}>
                Inside Sales To-Do
                <Count n={counts.inside} />
              </ViewButton>
              <ViewButton active={view === "unmatched"} onClick={() => setView("unmatched")}>
                Unmatched
                {unmatched.length > 0 && <span className="num ml-1 rounded-full bg-danger px-1.5 text-[10px] text-white">{unmatched.length}</span>}
              </ViewButton>
              <a
                href={window.location.pathname.startsWith("/triage") ? "/triage/view/" : "/view/"}
                target="_blank"
                rel="noreferrer"
                className="flex h-7 items-center rounded-md px-2.5 text-muted"
              >
                Inside Sales View ↗
              </a>
            </>
          )}
        </div>
        {readOnly && (
          <span className="rounded-full border border-line bg-[var(--accent-soft)] px-2.5 py-1 text-[11px] font-medium tracking-[-0.01em] text-ink">
            Read-Only Live View
          </span>
        )}
        {readOnly && (
          <select aria-label="Customer" value={customer} onChange={(event) => setCustomer(event.target.value)} className="h-8 rounded-full border border-line bg-surface px-2 text-[12px]">
            <option value="">All customers</option>
            {customers.map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
        )}
        <label className="relative ml-auto min-w-[180px] flex-1 max-w-md">
          <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-faint" />
          <input
            ref={searchRef}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search jobs, POs, quotes, contacts…"
            className="h-9 w-full rounded-[10px] border border-line bg-bg pr-12 pl-8 text-[13px] outline-none focus:border-accent"
          />
          <span className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 rounded border border-line px-1 text-[10px] text-faint">⌘K</span>
        </label>
        {readOnly ? (
          <span className="text-[12px] text-muted">{syncLabel}</span>
        ) : (
        <div className="relative">
          <button onClick={() => setSyncOpen((open) => !open)} className="flex h-8 items-center gap-1.5 rounded-full border border-line px-2.5 text-[12px]">
            <span className="h-1.5 w-1.5 rounded-full" style={{ background: pending ? "var(--amber)" : outlook?.last_status === "error" ? "var(--red)" : outlook?.last_sync_at ? "var(--green)" : "var(--slate)" }} />
            {syncLabel}
          </button>
          {syncOpen && (
            <div className="absolute right-0 z-30 mt-1 w-72 rounded-xl border border-line bg-surface p-3 text-[12px] shadow-lg">
              <SyncLine label="Outlook" row={outlook} />
              <SyncLine label="Phone Link" row={phone} />
              <SyncLine label="Mac Messages" row={sync?.sources.find((source) => source.source === "mac_imessage")} />
              <p className="mt-2 text-[11px] leading-snug text-faint">Refresh asks the Pete-Work collector to read mail and texts. Drafts are saved in Outlook and never sent.</p>
            </div>
          )}
        </div>
        )}
        {!readOnly && (
          <button onClick={refresh} className="flex h-8 items-center gap-1 rounded-lg px-2 text-[12px] font-medium text-muted hover:bg-surface2">
            <RefreshCw size={14} className={refreshing ? "animate-spin" : ""} />
            Refresh
          </button>
        )}
        {!readOnly && (
          <button onClick={() => setCreating(true)} className="flex h-8 items-center gap-1 rounded-lg bg-accent px-2.5 text-[12px] font-semibold text-white">
            <Plus size={14} /> New job
          </button>
        )}
        <button
          aria-label="Toggle theme"
          onClick={() => setTheme((current) => (current === "dark" ? "light" : "dark"))}
          className="grid h-8 w-8 place-items-center rounded-lg border border-line"
        >
          {theme === "dark" ? <Sun size={14} /> : <Moon size={14} />}
        </button>
        {!readOnly && <span className="grid h-8 w-8 place-items-center rounded-full bg-surface2 text-[11px] font-semibold">PS</span>}
      </header>

      {readOnly && view === "waiting" && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-line bg-bg px-3 py-2">
          {(["all", "vendor", "customer"] as PartyFilter[]).map((id) => (
            <button
              key={id}
              onClick={() => setParty(id)}
              className={`h-7 rounded-full px-2.5 text-[12px] font-medium ${party === id ? "pill-on" : "border border-line bg-surface text-ink"}`}
            >
              {id === "all" ? "All" : id === "vendor" ? "Vendor" : "Customer"}
              <span className="num ml-1 opacity-70">{id === "all" ? counts.waiting : counts[id]}</span>
            </button>
          ))}
        </div>
      )}

      {!readOnly && view === "inside" && (
        <div className="flex flex-wrap items-center gap-2 border-b border-line bg-bg px-3 py-2 text-[12px]">
          <span className="rounded-full bg-surface2 px-2.5 py-1 font-medium text-muted">
            {branchOnly ? "Branch view — excluded accounts hidden" : "All accounts"}
          </span>
          <button
            type="button"
            onClick={() => setBranchOnly((value) => !value)}
            className="h-7 rounded-full border border-line bg-surface px-2.5 font-medium"
          >
            {branchOnly ? "Show all accounts" : "Branch view"}
          </button>
        </div>
      )}

      {!readOnly && view !== "unmatched" && view !== "inside" && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-line bg-bg px-3 py-2">
          {pills.map((pill) => (
            <button
              key={pill.id}
              onClick={() => setQuick(pill.id)}
              className={`flex h-7 items-center gap-1.5 rounded-full px-2.5 text-[12px] font-medium ${
                quick === pill.id ? "pill-on" : "border border-line bg-surface text-ink"
              }`}
            >
              {pill.dot && <span className="h-1.5 w-1.5 rounded-full" style={{ background: quick === pill.id ? "currentColor" : pill.dot }} />}
              {pill.label}
              <span className="num opacity-70">{pill.count}</span>
            </button>
          ))}
          <button
            onClick={() => setIncludeClosed((value) => !value)}
            className={`h-7 rounded-full px-2.5 text-[12px] font-medium ${includeClosed ? "pill-on" : "border border-line bg-surface text-ink"}`}
          >
            Closed / Lost
          </button>
          <select aria-label="Customer" value={customer} onChange={(event) => setCustomer(event.target.value)} className="h-7 rounded-full border border-line bg-surface px-2 text-[12px]">
            <option value="">All customers</option>
            {customers.map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
          {(view === "kanban" || view === "table") && (
            ["all", "inside_sales", "outside_sales", "vendor", "customer"].map((id) => (
              <button
                key={id}
                onClick={() => setBallCourt(id as typeof ballCourt)}
                className={`h-7 rounded-full px-2.5 text-[12px] font-medium ${ballCourt === id ? "pill-on" : "border border-line bg-surface text-ink"}`}
              >
                {id === "all" ? "All" : id === "inside_sales" ? "Inside Sales" : id === "outside_sales" ? "Outside sales" : id === "vendor" ? "Vendor" : "Customer"}
              </button>
            ))
          )}
          <select aria-label="Sort" value={sort} onChange={(event) => setSort(event.target.value as SortKey)} className="h-7 rounded-full border border-line bg-surface px-2 text-[12px]">
            <option value="urgency">Sort · Urgency</option>
            <option value="need">Sort · Need date</option>
            <option value="activity">Sort · Last activity</option>
            <option value="value">Sort · Est. value</option>
          </select>
          <div className="ml-auto text-[12px] text-muted">
            Pipeline <span className="num font-semibold text-ink">{priced.length ? money(pipeline, true) : "—"}</span>
            <span> est. · {priced.length} priced</span>
          </div>
        </div>
      )}

      {error && (
        <div className="flex items-center justify-between gap-3 bg-[var(--red-soft)] px-3 py-2 text-[12px] text-danger">
          <span>{error}</span>
          <button onClick={() => load().catch((err: Error) => setError(err.message))} className="font-semibold">Retry</button>
        </div>
      )}

      <div className="flex min-h-0 flex-1">
        <main className="min-w-0 flex-1">
          {loading ? (
            <QueueSkeleton />
          ) : view === "inside" || view === "outside" || view === "waiting" ? (
            <InsideQueue jobs={searched} today={today} selectedId={selected} onOpen={(id) => openJob(id).catch(() => undefined)} mode={view} party={party} />
          ) : view === "pipeline" ? (
            <div className="flex h-full min-h-0 flex-col">
              <div className="min-h-0 flex-1">
                <Kanban jobs={searched.filter((job) => job.kanban_column !== "closed" && job.kanban_column !== "lost")} today={today} selectedId={selected} readOnly onOpen={(id) => openJob(id).catch(() => undefined)} onMove={() => undefined} />
              </div>
              <ClosedStrip
                jobs={searched.filter((job) => job.kanban_column === "closed" || job.kanban_column === "lost")}
                onOpen={(id) => openJob(id).catch(() => undefined)}
              />
            </div>
          ) : view === "kanban" ? (
            <div className="flex h-full min-h-0 flex-col">
              <div className="min-h-0 flex-1">
                <Kanban jobs={visible.filter((job) => job.kanban_column !== "closed" && job.kanban_column !== "lost")} today={today} selectedId={selected} readOnly={readOnly} onOpen={(id) => openJob(id).catch(() => undefined)} onMove={(id, column) => move(id, column).catch(() => undefined)} />
              </div>
              {includeClosed && (
                <ClosedStrip
                  jobs={visible.filter((job) => job.kanban_column === "closed" || job.kanban_column === "lost")}
                  onOpen={(id) => openJob(id).catch(() => undefined)}
                />
              )}
            </div>
          ) : view === "table" ? (
            <PowerTable jobs={visible} today={today} selectedId={selected} readOnly={readOnly} onOpen={(id) => openJob(id).catch(() => undefined)} onPatch={(id, body) => patch(id, body).catch((err: Error) => setError(err.message))} />
          ) : (
            <Unmatched messages={unmatched} jobs={openJobs} onChanged={() => load().catch((err: Error) => setError(err.message))} />
          )}
        </main>
        {selectedJob && view !== "unmatched" && (
          <div className="fixed inset-0 z-20 bg-black/30 xl:static xl:z-auto xl:w-[400px] xl:shrink-0 xl:bg-transparent" onClick={() => setSelected(null)}>
            <div className="ml-auto h-full w-full max-w-[440px] xl:max-w-none" onClick={(event) => event.stopPropagation()}>
              <Drawer
                job={selectedJob}
                busy={!detail || detail.id !== selectedJob.id}
                onClose={() => setSelected(null)}
                onPatch={(body) => patch(selectedJob.id, body).catch((err: Error) => setError(err.message))}
                onAction={(action) =>
                  request<{ job: Job; undo: { stage: string } }>(`/api/jobs/${selectedJob.id}/action`, {
                    method: "POST",
                    body: JSON.stringify({ action }),
                  }).then((result) => {
                    setDetail(result.job);
                    setJobs((current) => current.map((job) => (job.id === result.job.id ? { ...job, ...result.job } : job)));
                    toast(`Marked ${selectedJob.id} ${action}`, () => {
                      patch(selectedJob.id, { stage: result.undo.stage }).catch((err: Error) => setError(err.message));
                    });
                  }).catch((err: Error) => setError(err.message))
                }
                readOnly={readOnly}
                onReload={() => openJob(selectedJob.id).catch(() => undefined)}
                onDraft={(seed) => {
                  setDraftSeed(seed);
                  setDraftOpen(true);
                }}
              />
            </div>
          </div>
        )}
      </div>

      <div className="pointer-events-none fixed bottom-3 left-1/2 z-30 flex -translate-x-1/2 flex-col gap-2">
        {toasts.map((item) => (
          <div key={item.id} className="pointer-events-auto flex items-center gap-3 rounded-full bg-[var(--solid)] px-3 py-2 text-[12px] text-[var(--solid-text)] shadow-lg">
            <span>{item.text}</span>
            {item.undo && (
              <button className="font-semibold underline" onClick={item.undo}>Undo</button>
            )}
          </div>
        ))}
      </div>

      {draftOpen && selectedJob && (
        <DraftModal
          job={selectedJob}
          seed={draftSeed}
          onClose={() => setDraftOpen(false)}
          onQueue={async (payload) => {
            await request(`/api/jobs/${selectedJob.id}/drafts`, { method: "POST", body: JSON.stringify(payload) });
            toast("Saved to the draft queue. Outlook will create an unsent draft.");
            await openJob(selectedJob.id);
          }}
        />
      )}
      {creating && (
        <NewJobModal
          onClose={() => setCreating(false)}
          onCreate={async (payload) => {
            const created = await request<Job>("/api/jobs", { method: "POST", body: JSON.stringify(payload) });
            await load();
            await openJob(created.id);
          }}
        />
      )}
    </div>
  );
}

function Count({ n }: { n: number }) {
  return <span className="num ml-1.5 inline-grid min-w-[1.25rem] place-items-center rounded-full bg-surface2 px-1.5 text-[10px] font-semibold text-muted">{n}</span>;
}

function ViewButton({ active, onClick, children }: { active: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button onClick={onClick} aria-current={active ? "page" : undefined} className={`flex h-8 items-center rounded-[8px] px-2.5 tracking-[-0.01em] ${active ? "bg-surface text-ink shadow-[var(--shadow)]" : "text-muted"}`}>
      {children}
    </button>
  );
}

function SyncLine({ label, row }: { label: string; row?: SyncStatus["sources"][number] }) {
  return (
    <div className="flex items-center justify-between py-1">
      <span>{label}</span>
      <span className="text-muted">{row?.last_status ? `${row.last_status} ${row.last_sync_at ? new Date(row.last_sync_at).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: "America/Los_Angeles" }) : ""}` : "not connected"}</span>
    </div>
  );
}

function ClosedStrip({ jobs, onOpen }: { jobs: Job[]; onOpen: (id: string) => void }) {
  return (
    <div className="border-t border-line bg-surface px-3 py-2">
      <div className="mb-1 text-[11px] font-semibold uppercase tracking-[0.08em] text-faint">Delivered / Closed & Lost · {jobs.length}</div>
      <div className="flex gap-2 overflow-x-auto">
        {jobs.map((job) => (
          <button key={job.id} onClick={() => onOpen(job.id)} className="shrink-0 rounded-lg border border-line px-2 py-1 text-left text-[12px]">
            <span className="mono text-muted">{job.id}</span> {job.customer}
          </button>
        ))}
        {jobs.length === 0 && <span className="text-[12px] text-faint">No closed or lost jobs in this filter.</span>}
      </div>
    </div>
  );
}
