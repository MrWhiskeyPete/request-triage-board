export type Status = "red" | "yellow" | "green" | "gray";
export type View = "kanban" | "table" | "unmatched" | "inside" | "outside" | "waiting" | "pipeline";
export type BallCourt = "inside_sales" | "outside_sales" | "vendor" | "customer" | "done" | "";
export type InsideActionType = "send_rfqs" | "build_quote" | "chase_vendor" | "enter_order" | "none";
export type QuickFilter = "all" | "red" | "needs" | "draft" | "sms" | "suppliers";
export type SortKey = "need" | "urgency" | "activity" | "value";

export interface LineItem {
  sku?: string;
  description?: string;
  qty?: number | string;
  uom?: string;
}

export interface Job {
  id: string;
  customer: string;
  contact: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  channel: string | null;
  ask: string;
  opened: string | null;
  last_activity: string | null;
  idle_business_days: number | null;
  stage: string;
  kanban_column: string;
  stalled: boolean;
  owner: string | null;
  next_action: string | null;
  need_date: string | null;
  promise_date: string | null;
  est_value: number | null;
  priority: string | null;
  quote_number: string | null;
  po_number: string | null;
  so_number: string | null;
  tracking_number: string | null;
  refs: string[];
  flags: Record<string, unknown>;
  status: Status;
  status_reason: string;
  outlook_web_link: string | null;
  outlook_conversation_id?: string | null;
  line_items: LineItem[];
  manual_overrides?: { locked?: string[]; status?: string; status_reason?: string };
  has_sms: boolean;
  has_draft: boolean;
  draft_count: number;
  rfq_count: number;
  rfq_open_count: number;
  sms_count: number;
  needs_me: boolean;
  waiting_on_suppliers: boolean;
  ball_in_court?: BallCourt;
  inside_action_type?: InsideActionType;
  inside_action?: string;
  ball_in_court_locked?: number | boolean;
  search_text?: string;
  supplier_rfqs?: SupplierRfq[];
  timeline_events?: TimelineEvent[];
  notes?: Note[];
  draft_queue?: DraftItem[];
}

export interface SupplierRfq {
  id: number;
  job_id: string;
  supplier_name: string;
  contact_name: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  status: string;
  quoted_price: number | null;
  lead_time: string | null;
  ship_to_branch: string | null;
  supplier_quote_ref: string | null;
  notes: string | null;
  sent_at: string | null;
  last_touch_at: string | null;
}

export interface TimelineEvent {
  id: number;
  job_id: string | null;
  event_type: string;
  source: string;
  external_id: string | null;
  sender: string | null;
  sender_address: string | null;
  recipients: string | null;
  subject: string | null;
  body: string | null;
  snippet: string | null;
  event_ts: string | null;
  outlook_web_link: string | null;
}

export interface Note {
  id: number;
  job_id: string;
  body: string;
  created_at: string;
  updated_at: string;
}

export interface DraftItem {
  id: number;
  job_id: string;
  draft_type: string;
  to_recipients: string | null;
  cc_recipients: string | null;
  subject: string | null;
  body: string | null;
  status: string;
  status_note: string | null;
  created_at: string;
}

export interface SyncStatus {
  sources: { source: string; last_sync_at: string | null; last_status: string | null; error_message: string | null; counts: Record<string, number> }[];
  pending_triggers: { id: number; source: string; requested_at: string; status: string }[];
  server_time: string;
}

export const COLUMNS = [
  { id: "new", label: "New / Intake", stage: "New / Intake" },
  { id: "rfq_out", label: "RFQ Out", stage: "RFQ Out" },
  { id: "quoted", label: "Quoted", stage: "Quoted" },
  { id: "po_fulfillment", label: "PO & Fulfillment", stage: "Order/PO" },
] as const;

export const STAGES = [
  "New / Intake",
  "Needs Quote",
  "RFQ Out",
  "Waiting on Supplier",
  "Quoted",
  "Order/PO",
  "In fulfillment",
  "Delivered/Closed",
  "Lost",
] as const;

export const OWNERS = ["Outside sales", "Inside sales", "Vendor", "Customer"] as const;
export const PRIORITIES = ["P1", "P2", "P3", "P4"] as const;

export interface Session {
  role: "admin" | "readonly";
  email: string | null;
  can_edit: boolean;
  can_queue_drafts: boolean;
  can_trigger_sync: boolean;
  show_unmatched: boolean;
  branch_exclude_patterns?: string[];
}
