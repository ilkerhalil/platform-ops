/**
 * Append-only run event. Carries summaries and references, never message content.
 */
export interface RunEvent {
  run_id: string;
  seq: number;
  type: "status" | "step_started" | "step_finished" | "message_delta" | "approval_required" | "result";
  ts: string;
  data: {};
}
