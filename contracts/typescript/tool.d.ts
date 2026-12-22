/**
 * tools/<tool>.yaml in agent-catalog. The gateway reads it; a tool without this file is closed.
 */
export type Tool = {
  [k: string]: unknown;
} & {
  name: string;
  description: string;
  kind: "read" | "write" | "egress";
  data_class: "public" | "internal" | "confidential" | "personal";
  required_scopes: string[];
  /**
   * True when the result contains external text. Taints the run.
   */
  untrusted_output: boolean;
  reversible: boolean;
  /**
   * @minItems 1
   */
  response_fields: [string, ...string[]];
  /**
   * Input field that holds the record count or the record list.
   */
  batch_field?: string | null;
  /**
   * Approval text, e.g. '{amount} TL, {count} taksit'. Required for write and egress.
   */
  summary_template?: string | null;
  max_response_chars?: number;
  timeout_seconds?: number;
  input_schema: {};
  /**
   * Whose rights the tool uses at its system. Required for write and egress.
   */
  acts_as?: "user" | "service";
};
