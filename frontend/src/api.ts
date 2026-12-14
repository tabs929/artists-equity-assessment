import type { WorkspaceJob } from "./types";

export type ChangeDraft = {
  description: string;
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

export async function uploadScript(file: File): Promise<WorkspaceJob> {
  const form = new FormData();
  form.set("file", file);
  return (await request("/api/jobs", { method: "POST", body: form })).json();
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
): Promise<WorkspaceJob> {
  const path = `${jobPath(job.job_id)}/changes/${encodeURIComponent(rowId)}`;
  return (await request(path, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_revision: job.revision, ...draft }),
  })).json();
}

export function exportPath(jobId: string): string {
  return `${jobPath(jobId)}/export.xlsx`;
}
