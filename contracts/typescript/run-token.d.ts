/**
 * Claims of the ES256 JWT signed by platform-api for one run.
 */
export interface RunToken {
  iss: "platform-api";
  /**
   * @minItems 1
   */
  aud: ["agent-gateway" | "platform-api", ...("agent-gateway" | "platform-api")[]];
  /**
   * Same pseudonym as run.subject_hash.
   */
  sub: string;
  /**
   * Same values as docket.
   */
  subject_type: "customer" | "employee" | "system";
  tenant: string;
  agent: string;
  version: string;
  env: "sandbox" | "test" | "pilot" | "prod";
  run_id: string;
  /**
   * @minItems 1
   */
  chain: [string, ...string[]];
  pilot_group?: string | null;
  iat: number;
  exp: number;
  jti: string;
  /**
   * Child run: scopes of the calling agent's grant. The gateway allows only what is in both.
   */
  scope_ceiling?: string[] | null;
}
