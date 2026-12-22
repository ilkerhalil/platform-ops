/**
 * docket policy context. Renaming a key silently disables rules 3, 4 and 7.
 */
export interface PolicyContext {
  tainted: boolean;
  batch_records: number;
  pilot_group: string | null;
  approval_ids: string[];
}
