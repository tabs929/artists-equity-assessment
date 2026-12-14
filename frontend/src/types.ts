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
  original_spans: SourceSpan[];
  original_excerpt: string | null;
  reviewed_spans: SourceSpan[];
  reviewed_excerpt: string | null;
  review_status: ReviewStatus;
  reviewer_notes: string | null;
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
  detection_source: "sample" | "unavailable" | null;
}
