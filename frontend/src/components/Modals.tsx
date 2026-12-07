import { useEffect, useState } from "react";
import { Field, fieldClass } from "./Bits";
import { STAGES, type Job } from "../types";

export function DraftModal({
  job,
  seed,
  onClose,
  onQueue,
}: {
  job: Job;
  seed?: { draft_type?: string; to?: string; subject?: string; body?: string };
  onClose: () => void;
  onQueue: (payload: Record<string, string>) => Promise<void>;
}) {
  const [draftType, setDraftType] = useState(seed?.draft_type || "customer_reply");
  const [to, setTo] = useState(seed?.to || job.contact_email || "");
  const [subject, setSubject] = useState(seed?.subject || `Re: ${job.customer} — ${job.ask.slice(0, 80)}`);
  const [body, setBody] = useState(seed?.body || "");
  const [error, setError] = useState("");
  const supplier = draftType === "supplier_rfq";
  const mentionsCustomer = supplier && job.customer && body.toLowerCase().includes(job.customer.toLowerCase());
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-40 grid place-items-center bg-black/40 p-4" onMouseDown={onClose}>
      <form
        className="w-full max-w-lg rounded-2xl bg-surface p-4 shadow-xl"
        onMouseDown={(event) => event.stopPropagation()}
        onSubmit={async (event) => {
          event.preventDefault();
          try {
            await onQueue({ draft_type: draftType, to_recipients: to, subject, body });
            onClose();
          } catch (err) {
            setError(err instanceof Error ? err.message : "Could not queue the draft");
          }
        }}
      >
        <h2 className="text-[16px] font-semibold">Queue Outlook Draft</h2>
        <p className="mt-1 text-[12px] text-muted">Saves to Outlook Drafts only — never auto-sends.</p>
        <div className="mt-3 grid gap-2">
          <Field label="Draft type">
            <select className={fieldClass} value={draftType} onChange={(event) => setDraftType(event.target.value)}>
              <option value="customer_reply">Customer reply</option>
              <option value="supplier_rfq">Supplier RFQ</option>
              <option value="follow_up">Follow up</option>
              <option value="custom">Custom</option>
            </select>
          </Field>
          <Field label="To">
            <input className={fieldClass} value={to} onChange={(event) => setTo(event.target.value)} required />
          </Field>
          <Field label="Subject">
            <input className={fieldClass} value={subject} onChange={(event) => setSubject(event.target.value)} required />
          </Field>
          <Field label="Body">
            <textarea className={`${fieldClass} h-36 py-2`} value={body} onChange={(event) => setBody(event.target.value)} required />
          </Field>
        </div>
        {supplier && (
          <p className="mt-2 text-[11px] leading-snug text-faint">
            Do not include the end-customer name. Ask for reseller pricing and freight to the destination warehouse.
          </p>
        )}
        {mentionsCustomer && (
          <p className="mt-2 text-[12px] text-warn">This draft mentions the end customer. Remove that name before queuing.</p>
        )}
        {error && <p className="mt-2 text-[12px] text-danger">{error}</p>}
        <div className="mt-3 flex justify-end gap-2">
          <button type="button" onClick={onClose} className="h-9 rounded-lg border border-line px-3 text-[13px]">
            Cancel
          </button>
          <button type="submit" className="h-9 rounded-lg bg-accent px-3 text-[13px] font-semibold text-white">
            Queue draft
          </button>
        </div>
      </form>
    </div>
  );
}

export function NewJobModal({ onClose, onCreate }: { onClose: () => void; onCreate: (payload: Record<string, unknown>) => Promise<void> }) {
  const [customer, setCustomer] = useState("");
  const [ask, setAsk] = useState("");
  const [contact, setContact] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [stage, setStage] = useState("New / Intake");
  const [error, setError] = useState("");
  return (
    <div className="fixed inset-0 z-40 grid place-items-center bg-black/40 p-4" onMouseDown={onClose}>
      <form
        className="w-full max-w-lg rounded-2xl bg-surface p-4 shadow-xl"
        onMouseDown={(event) => event.stopPropagation()}
        onSubmit={async (event) => {
          event.preventDefault();
          try {
            await onCreate({
              customer,
              ask,
              contact,
              contact_email: email,
              contact_phone: phone,
              stage,
              owner: "Outside sales",
            });
            onClose();
          } catch (err) {
            setError(err instanceof Error ? err.message : "Could not open the job");
          }
        }}
      >
        <h2 className="text-[16px] font-semibold">New job</h2>
        <div className="mt-3 grid gap-2">
          <Field label="Customer">
            <input className={fieldClass} value={customer} onChange={(event) => setCustomer(event.target.value)} required />
          </Field>
          <Field label="Ask">
            <textarea className={`${fieldClass} h-20 py-2`} value={ask} onChange={(event) => setAsk(event.target.value)} required />
          </Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Contact">
              <input className={fieldClass} value={contact} onChange={(event) => setContact(event.target.value)} />
            </Field>
            <Field label="Stage">
              <select className={fieldClass} value={stage} onChange={(event) => setStage(event.target.value)}>
                {STAGES.map((item) => (
                  <option key={item}>{item}</option>
                ))}
              </select>
            </Field>
            <Field label="Email">
              <input className={fieldClass} value={email} onChange={(event) => setEmail(event.target.value)} />
            </Field>
            <Field label="Phone">
              <input className={fieldClass} value={phone} onChange={(event) => setPhone(event.target.value)} />
            </Field>
          </div>
        </div>
        {error && <p className="mt-2 text-[12px] text-danger">{error}</p>}
        <div className="mt-3 flex justify-end gap-2">
          <button type="button" onClick={onClose} className="h-9 rounded-lg border border-line px-3 text-[13px]">Cancel</button>
          <button type="submit" className="h-9 rounded-lg bg-accent px-3 text-[13px] font-semibold text-white">Open job</button>
        </div>
      </form>
    </div>
  );
}
