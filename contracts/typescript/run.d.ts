/**
 * One agent run. status is the only lifecycle field; see transitions.json.
 */
export interface Run {
  run_id: string;
  tenant: string;
  agent: string;
  version: string;
  package_digest: string;
  env: "sandbox" | "test" | "pilot" | "prod";
  status:
    | "queued"
    | "running"
    | "waiting_approval"
    | "waiting_input"
    | "completed"
    | "handed_off"
    | "cancelled"
    | "frozen"
    | "rejected"
    | "failed";
  /**
   * Same values as docket.
   */
  subject_type: "customer" | "employee" | "system";
  /**
   * Pseudonym. The real identity never leaves platform-api.
   */
  subject_hash: string;
  trigger: "api" | "webhook" | "flow" | "agent" | "schedule";
  parent_run_id?: string | null;
  /**
   * @minItems 1
   */
  chain: [string, ...string[]];
  trace_id: string;
  pilot_group?: string | null;
  cost_usd?: number;
  /**
   * Agent output. Any JSON value.
   */
  result?: {
    [k: string]: unknown;
  };
  error?: {} | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
}
