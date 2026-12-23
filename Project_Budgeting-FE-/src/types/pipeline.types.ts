/**
 * Pipeline Module Types
 * Defines all interfaces and types for the pipeline/opportunity management system
 */

export type PipelineStage =
  | 'oppurtunity'
  | 'scoping'
  | 'proposal'
  | 'confirmed'
  | 'rejected'
  | 'closed'
  | 'cancelled';

export interface Quote {
  quote_no: number;
  client_id: number;
  client_name: string;
  quote_name: string;
  date_of_issue: string;
  quote_value: string;
  status: string;
  /** The quote's own currency (quote_value is in it); stage totals are converted to INR. */
  currency?: string;
  has_project?: boolean;
}

export interface StageColumn {
  stage: PipelineStage;
  title: string;
  count: number;
  total_sum: number;
  quotes: Quote[];
}

export interface PipelineStats {
  total_quotes: number;
  average_quote: number;
  total_sum: number;
  total_margin: number;
  /** Margin as a % of quote value (backend: expected profit / revenue). */
  avg_margin_percentage?: number;
}

export interface PipelineData {
  stats: PipelineStats;
  stages: StageColumn[];
  /** Saved drafts the user can see - shown on the Drafts button; never part of stats/stages. */
  draft_count?: number;
}

export interface QuoteFormData {
  client_id: number;
  client_name: string;
  margin_percentage: number;
  probability: number;
  quote_value: number;
  stage: PipelineStage;
}

export interface PipelineFilters {
  search?: string;
  client_id?: number;
  stage?: PipelineStage;
  min_value?: number;
  max_value?: number;
}
