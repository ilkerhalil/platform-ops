/**
 * platform-api -> runtime-controller: POST /v1/boxes. Idempotent on run_id and attempt.
 */
export interface BoxRequest {
  run_id: string;
  tenant: string;
  agent: string;
  version: string;
  env: "sandbox" | "test" | "pilot" | "prod";
  package_ref: string;
  package_digest: string;
  run_token: string;
  traceparent: string;
  limits: BoxLimits;
  /**
   * Grows by one each time a paused run continues in a new box.
   */
  attempt?: number;
}
export interface BoxLimits {
  max_seconds: number;
  max_steps: number;
  budget_usd: number;
}
