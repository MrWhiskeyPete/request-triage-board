import { useState } from "react";
import { formatStamp } from "../format";
import type { Job, TimelineEvent } from "../types";
import { request } from "../api";

export function Unmatched({
  messages,
  jobs,
  onChanged,
}: {
  messages: TimelineEvent[];
  jobs: Job[];
  onChanged: () => void;
}) {
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const choices = jobs
    .filter((job) => !query || `${job.id} ${job.customer}`.toLowerCase().includes(query.toLowerCase()))
    .slice(0, 8);
  async function link(eventId: number, jobId: string) {
    setError("");
    try {
      await request(`/api/unmatched/${eventId}/link`, { method: "POST", body: JSON.stringify({ job_id: jobId }) });
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not link");
    }
  }
  async function spawn(event: TimelineEvent) {
    setError("");
    try {
      await request(`/api/unmatched/${event.id}/link`, {
        method: "POST",
        body: JSON.stringify({ spawn: true, customer: event.sender || "Unknown" }),
      });
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create the job");
    }
  }
  async function dismiss(eventId: number) {
    await request(`/api/unmatched/${eventId}/dismiss`, { method: "POST" });
    onChanged();
  }
  if (messages.length === 0) {
    return (
      <div className="grid h-full place-items-center px-6 text-center">
        <div>
          <h2 className="text-[16px] font-semibold">Inbox is matched</h2>
          <p className="mt-1 max-w-sm text-[13px] text-muted">
            Texts and emails that don’t match a job land here so you can link them in one click.
          </p>
        </div>
      </div>
    );
  }
  return (
    <div className="scroll-thin h-full overflow-auto p-4">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-[15px] font-semibold">{messages.length} unmatched</h2>
        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Find a job to link"
          className="h-8 w-56 rounded-lg border border-line bg-surface px-2 text-[13px]"
        />
      </div>
      {error && <p className="mb-2 text-[12px] text-danger">{error}</p>}
      <div className="space-y-2">
        {messages.map((message) => (
          <article key={message.id} className="card-shadow rounded-xl bg-surface p-3">
            <div className="flex items-baseline justify-between gap-3">
              <div className="text-[13px] font-semibold">{message.sender || "Unknown"}</div>
              <div className="num text-[11px] text-faint">{formatStamp(message.event_ts)}</div>
            </div>
            <p className="mt-1 text-[13px] leading-snug">{message.body || message.snippet}</p>
            <div className="mt-2 flex flex-wrap items-center gap-1">
              {choices.map((job) => (
                <button key={job.id} onClick={() => link(message.id, job.id)} className="rounded-full bg-surface2 px-2 py-1 text-[11px] font-medium">
                  {job.id} {job.customer}
                </button>
              ))}
              <button onClick={() => spawn(message)} className="rounded-full bg-accent px-2 py-1 text-[11px] font-semibold text-white">
                New job
              </button>
              <button onClick={() => dismiss(message.id)} className="rounded-full px-2 py-1 text-[11px] text-muted">
                Dismiss
              </button>
            </div>
          </article>
        ))}
      </div>
    </div>
  );
}
