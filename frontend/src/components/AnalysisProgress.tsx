import type { JobStatus, WorkspaceJob } from "../types";

const steps: Partial<Record<JobStatus, { label: string; value: number }>> = {
  queued: { label: "Preparing the PDF…", value: 10 },
  scanning: { label: "Checking the PDF…", value: 18 },
  extracting: { label: "Reading the screenplay…", value: 30 },
  detecting: { label: "Finding camera changes…", value: 42 },
};

export function AnalysisProgress({
  job, uploading, opening,
}: {
  job: WorkspaceJob | null;
  uploading: boolean;
  opening: boolean;
}) {
  const step = job ? steps[job.status] : undefined;
  const summary = job?.detection_summary;
  let label = uploading ? "Uploading the screenplay…" : step?.label ?? "Opening your workspace…";
  let value = step?.value ?? 5;
  if (job?.status === "detecting" && summary?.total_windows) {
    const processed = summary.completed_windows + summary.failed_windows + summary.skipped_windows;
    const fraction = Math.min(1, processed / summary.total_windows);
    value += Math.round(52 * fraction);
    if (fraction === 1) label = "Preparing your review…";
  }
  if (opening) {
    label = "Opening your review…";
    value = 100;
  }

  return (
    <section className="panel stage-card analysis-progress" aria-label="Screenplay analysis">
      <p role="status" className="analysis-progress__title">{label}</p>
      <div className="progress-track" role="progressbar" aria-label="Analysis progress"
        aria-valuenow={value} aria-valuetext={label}>
        <span className="progress-fill" style={{ width: `${value}%` }} />
      </div>
    </section>
  );
}
