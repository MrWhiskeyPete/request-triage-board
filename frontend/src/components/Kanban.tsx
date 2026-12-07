import { useState } from "react";
import {
  DndContext,
  PointerSensor,
  pointerWithin,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
  type DragEndEvent,
} from "@dnd-kit/core";
import { JobBadges, Price, RefChips } from "./Bits";
import { money, statusColor } from "../format";
import { COLUMNS, type Job } from "../types";

const BALL_LABEL: Record<string, string> = {
  inside_sales: "Inside Sales",
  outside_sales: "Outside sales",
  vendor: "Vendor",
  customer: "Customer",
};

const COLUMN_DOT: Record<string, string> = {
  new: "#64748b",
  rfq_out: "#e11d48",
  quoted: "#d97706",
  po_fulfillment: "#059669",
};

export function Kanban({
  jobs,
  today,
  selectedId,
  onOpen,
  onMove,
  readOnly = false,
}: {
  jobs: Job[];
  today: string;
  selectedId: string | null;
  onOpen: (id: string) => void;
  onMove: (id: string, column: string) => void;
  readOnly?: boolean;
}) {
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }));
  function onDragEnd(event: DragEndEvent) {
    if (readOnly) return;
    const over = event.over?.id;
    if (!over) return;
    onMove(String(event.active.id), String(over));
  }
  return (
    <DndContext sensors={sensors} collisionDetection={pointerWithin} onDragEnd={onDragEnd}>
      <div className="grid h-full min-h-0 grid-cols-1 gap-3 overflow-hidden p-3 md:grid-cols-2 xl:grid-cols-4">
        {COLUMNS.map((column) => (
          <Column
            key={column.id}
            id={column.id}
            label={column.label}
            dot={COLUMN_DOT[column.id]}
            jobs={jobs.filter((job) => job.kanban_column === column.id)}
            today={today}
            selectedId={selectedId}
            onOpen={onOpen}
            readOnly={readOnly}
          />
        ))}
      </div>
    </DndContext>
  );
}

function Column({
  id,
  label,
  dot,
  jobs,
  today,
  selectedId,
  onOpen,
  readOnly,
}: {
  id: string;
  label: string;
  dot: string;
  jobs: Job[];
  today: string;
  selectedId: string | null;
  onOpen: (id: string) => void;
  readOnly: boolean;
}) {
  const { setNodeRef, isOver } = useDroppable({ id });
  const [expanded, setExpanded] = useState(false);
  const priced = jobs.filter((job) => job.est_value != null);
  const sum = priced.reduce((total, job) => total + (job.est_value || 0), 0);
  const limit = 8;
  const visible = expanded ? jobs : jobs.slice(0, limit);
  const hidden = jobs.length - visible.length;
  return (
    <section
      ref={setNodeRef}
      className={`flex min-h-0 flex-col overflow-hidden rounded-2xl ${isOver ? "bg-[var(--blue-soft)]" : ""}`}
    >
      <header className="flex items-center gap-2 px-1 pb-2">
        <span className="h-2 w-2 rounded-full" style={{ background: dot }} />
        <h2 className="text-[13px] font-semibold">{label}</h2>
        <span className="num rounded-full bg-surface2 px-1.5 text-[11px] font-medium text-muted">{jobs.length}</span>
        <span className="num ml-auto text-[12px] font-medium text-muted">{priced.length ? money(sum, true) : "—"}</span>
      </header>
      <div className="scroll-thin flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto pr-0.5">
        {visible.map((job) => (
          <Card key={job.id} job={job} today={today} selected={job.id === selectedId} onOpen={onOpen} readOnly={readOnly} />
        ))}
        {jobs.length === 0 && (
          <p className="rounded-xl border border-dashed border-line px-3 py-6 text-center text-[12px] text-faint">
            Nothing in this stage
          </p>
        )}
      </div>
      {jobs.length > limit && (
        <button
          type="button"
          onClick={() => setExpanded((open) => !open)}
          className="shrink-0 py-2 text-center text-[12px] font-medium text-muted hover:text-ink"
        >
          {expanded ? "Show less" : `+ ${hidden} more in ${label}`}
        </button>
      )}
    </section>
  );
}

function Card({
  job,
  today,
  selected,
  onOpen,
  readOnly,
}: {
  job: Job;
  today: string;
  selected: boolean;
  onOpen: (id: string) => void;
  readOnly: boolean;
}) {
  const { attributes, listeners, setNodeRef, transform, isDragging } = useDraggable({ id: job.id, disabled: readOnly });
  const style = transform
    ? { transform: `translate3d(${transform.x}px, ${transform.y}px, 0)`, zIndex: 20 }
    : undefined;
  return (
    <article
      ref={setNodeRef}
      style={style}
      {...(readOnly ? {} : listeners)}
      {...(readOnly ? {} : attributes)}
      onClick={() => {
        if (!isDragging) onOpen(job.id);
      }}
      className={`card-shadow relative cursor-pointer rounded-xl bg-surface py-2.5 pr-3 pl-3.5 text-left ${
        selected ? "ring-2 ring-accent" : ""
      } ${isDragging ? "opacity-70" : ""}`}
    >
      <span className="absolute inset-y-2 left-0 w-[3px] rounded-full" style={{ background: statusColor(job.status) }} />
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="text-[13px] font-semibold leading-5">{job.customer}</h3>
          {job.ball_in_court && job.ball_in_court !== "done" && (
            <span className="mt-0.5 inline-flex rounded-full bg-surface2 px-1.5 text-[10px] font-medium text-muted">
              {BALL_LABEL[job.ball_in_court] || job.ball_in_court}
            </span>
          )}
        </div>
        <Price value={job.est_value} />
      </div>
      <p className="mt-1 line-clamp-2 text-[12.5px] leading-snug text-muted">{job.ask}</p>
      <RefChips job={job} />
      <JobBadges job={job} today={today} />
    </article>
  );
}
