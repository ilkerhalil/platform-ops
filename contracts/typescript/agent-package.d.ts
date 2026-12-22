/**
 * agents/<name>/agent.yaml. Maps one to one to the docket AgentManifest; see CONTRACTS.md.
 */
export interface AgentPackage {
  agent: string;
  version: string;
  owner: string;
  tenant: string;
  purpose: string;
  type: "md" | "code";
  engine: "langgraph" | "copilot";
  model: string;
  tools: string[];
  skills: string[];
  risk_level: number;
  data_scopes: string[];
  budget_usd_per_run: number;
  limits: PackageLimits;
  input_schema?: {} | null;
  output_schema?: {} | null;
  allowed_callers: string[];
  pilot_groups?: string[];
  human_gate?: string | null;
  fallback: string;
  evals: PackageEvals;
}
export interface PackageLimits {
  max_seconds: number;
  max_steps: number;
}
export interface PackageEvals {
  suite: string;
  min_success_rate: number;
  must_pass?: string[];
}
