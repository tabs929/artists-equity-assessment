export type Category =
  | "scene_heading"
  | "transition"
  | "location_shift"
  | "time_shift"
  | "subject_change"
  | "focus_change"
  | "other";

export type DetectionCue = "explicit" | "inferred";
export type ReviewStatus = "needs_review" | "confirmed";
export type VisualBeat = "arrival" | "departure" | "reveal" | "reaction" | "tone_shift" | "ensemble" | "action" | "quiet_dialogue";
export type CoverageMode = "cut" | "hold" | "move" | "tandem" | "transition";

export interface CoverageSuggestion {
  mode: CoverageMode | null;
  setup: string | null;
  timing: string | null;
  rationale: string | null;
}
export type JobStatus =
  | "queued"
  | "scanning"
  | "extracting"
  | "detecting"
  | "completed"
  | "partial"
  | "failed";

export interface SourceBlock {
  block_id: string;
  order: number;
  page: number;
  original_text: string;
  corrected_text: string | null;
  revision: number;
}

/** A half-open Unicode code point range in a block's named text revision. */
export interface SourceSpan {
  block_id: string;
  text_revision: number;
  start: number;
  end: number;
}

interface ChangeFields {
  category: Category;
  description: string;
  scene_label: string | null;
  scene_heading: string | null;
  subject: string | null;
  from_location: string | null;
  to_location: string | null;
  time_cue: string | null;
}

export interface Candidate extends ChangeFields {
  cue: DetectionCue;
  source_spans: SourceSpan[];
}

export interface CameraChange extends ChangeFields {
  row_id: string;
  cue: DetectionCue | "manual";
  primary_span?: SourceSpan | null;
  original_spans: SourceSpan[];
  original_excerpt: string | null;
  reviewed_spans: SourceSpan[];
  reviewed_primary_span?: SourceSpan | null;
  reviewed_excerpt: string | null;
  review_status: ReviewStatus;
  reviewer_notes: string | null;
  visual_beat?: VisualBeat | null;
  coverage?: CoverageSuggestion | null;
}

export function reviewAnchor(row: CameraChange): SourceSpan | undefined {
  return row.reviewed_primary_span ?? row.primary_span ?? row.reviewed_spans[0] ?? row.original_spans[0];
}

export interface DetectionConfig {
  live_enabled: boolean;
  live_ready: boolean;
  model?: string;
  access_code_required?: boolean;
}

export interface DetectionSummary {
  model: string;
  provider: string;
  total_windows: number;
  completed_windows: number;
  failed_windows: number;
  skipped_windows: number;
  unreviewed_pages?: number[];
  rejected_changes: number;
  duplicate_changes: number;
  input_tokens: number | null;
  output_tokens: number | null;
  reported_cost_usd: string | null;
  accounted_cost_usd?: string | null;
  run_limit_usd?: string | null;
  daily_limit_usd?: string | null;
  estimated_input_cost_usd: string | null;
  estimated_output_cost_usd: string | null;
  unreported_attempts: number;
  retries: number;
  recovery_attempts?: number;
  recovered_changes?: number;
  elapsed_ms: number;
  first_implicit_result_ms?: number | null;
}

export interface WorkspaceJob {
  job_id: string;
  revision: number;
  status: JobStatus;
  total: number;
  completed: number;
  failed: number;
  blocks: SourceBlock[];
  rows: CameraChange[];
  error_summary: string | null;
  error_code: string | null;
  error_page: number | null;
  detection_source: "sample" | "local" | "unavailable" | "openrouter" | null;
  detection_summary: DetectionSummary | null;
}
