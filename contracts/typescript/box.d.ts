/**
 * runtime-controller view of one box.
 */
export interface Box {
  run_id: string;
  phase: "pending" | "running" | "succeeded" | "failed";
  reason?: string | null;
  created_at?: string | null;
}
