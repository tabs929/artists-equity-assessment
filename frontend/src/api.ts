import type { CameraChange, DetectionConfig, SourceSpan, WorkspaceJob } from "./types";

export type LiveAnalysisOptions = { accessCode: string; fresh: boolean };

export type ChangeDraft = Pick<CameraChange,
  "description" | "review_status" | "category" | "scene_label" | "scene_heading" |
  "subject" | "from_location" | "to_location" | "time_cue" | "reviewer_notes" |
  "visual_beat" | "coverage"
> & {
  reviewed_excerpt: string;
};

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

function jobPath(jobId: string) {
  return `/api/jobs/${encodeURIComponent(jobId)}`;
}

async function request(path: string, options?: RequestInit): Promise<Response> {
  const response = await fetch(path, { cache: "no-store", ...options });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    const message = typeof error?.message === "string"
      ? error.message
      : "The workspace request could not be completed. Try again.";
    throw new ApiError(response.status, message);
  }
  return response;
}

export async function getDetectionConfig(signal?: AbortSignal): Promise<DetectionConfig> {
  return (await request("/api/detection-config", { signal })).json();
}

export async function uploadScript(
  file: File,
  analysis?: LiveAnalysisOptions,
): Promise<WorkspaceJob> {
  const form = new FormData();
  form.set("file", file);
  const headers = new Headers();
  if (analysis) {
    headers.set("X-Analyze-Screenplay", "true");
    if (analysis.accessCode) headers.set("X-Analysis-Access-Code", analysis.accessCode);
    if (analysis.fresh) headers.set("X-Refresh-Analysis", "true");
  }
  return (await request("/api/jobs", {
    method: "POST",
    body: form,
    headers,
  })).json();
}

export async function getSampleScript(): Promise<File> {
  const response = await request("/api/sample.pdf");
  return new File([await response.blob()], "Sample screenplay.pdf", {
    type: "application/pdf",
  });
}

export async function getJob(jobId: string, signal?: AbortSignal): Promise<WorkspaceJob> {
  return (await request(jobPath(jobId), { signal })).json();
}

export async function clearJob(jobId: string): Promise<void> {
  await request(jobPath(jobId), { method: "DELETE" });
}

export async function getWorkbook(jobId: string): Promise<Blob> {
  return (await request(exportPath(jobId))).blob();
}

export async function saveChange(
  job: WorkspaceJob,
  rowId: string,
  draft: ChangeDraft,
  reviewedAnchor?: SourceSpan,
): Promise<WorkspaceJob> {
  return mutateChange(job, `/changes/${encodeURIComponent(rowId)}`, "PATCH", {
    ...draft, reviewed_anchor: reviewedAnchor,
  });
}

export function saveBlock(job: WorkspaceJob, blockId: string, correctedText: string | null) {
  return mutateChange(job, `/blocks/${encodeURIComponent(blockId)}`, "PATCH", {
    corrected_text: correctedText,
  });
}

export function addChange(job: WorkspaceJob, description: string, sourceBlockId: string) {
  return mutateChange(job, "/changes", "POST", {
    description,
    category: "other",
    reviewed_excerpt: "",
    source_block_id: sourceBlockId,
  });
}

export function removeChange(job: WorkspaceJob, rowId: string) {
  return mutateChange(job, `/changes/${encodeURIComponent(rowId)}`, "DELETE");
}

export function restoreChange(job: WorkspaceJob, rowId: string) {
  return mutateChange(job, `/changes/${encodeURIComponent(rowId)}/restore`, "POST");
}

async function mutateChange(
  job: WorkspaceJob, route: string, method: string, fields?: object,
): Promise<WorkspaceJob> {
  const path = jobPath(job.job_id) + route;
  return (await request(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_revision: job.revision, ...fields }),
  })).json();
}

export function exportPath(jobId: string): string {
  return `${jobPath(jobId)}/export.xlsx`;
}
