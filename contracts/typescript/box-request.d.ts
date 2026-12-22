/**
 * platform-api -> runtime-controller: POST /v1/boxes. Idempotent on run_id.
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
}
export interface BoxLimits {
  max_seconds: number;
  max_steps: number;
  budget_usd: number;
}
