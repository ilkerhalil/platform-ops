/**
 * Body of every non-2xx response.
 */
export interface ErrorResponse {
  error: ErrorDetail;
}
export interface ErrorDetail {
  code: string;
  message: string;
  status: number;
  rule?: number | null;
  run_id?: string | null;
  details?: {} | null;
}
