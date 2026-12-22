/**
 * Single-use approval bound to one run, one tool and the exact arguments.
 */
export interface Approval {
  approval_id: string;
  run_id: string;
  tool: string;
  args_digest: string;
  /**
   * Rendered from the tool definition, never written by the model.
   */
  summary: string;
  status: "pending" | "approved" | "denied" | "expired" | "used";
  requested_by: string;
  decided_by?: string | null;
  reason?: string | null;
  expires_at: string;
  used_at?: string | null;
}
