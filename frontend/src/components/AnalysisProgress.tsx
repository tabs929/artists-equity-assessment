import type { JobStatus, WorkspaceJob } from "../types";

const steps: Partial<Record<JobStatus, string>> = {
  queued: "Preparing the PDF…",
  scanning: "Checking the PDF…",
  extracting: "Reading the screenplay…",
  detecting: "Finding camera changes…",
};

export function AnalysisProgress({
  job,
  uploading,
  opening,
}: {
  job: WorkspaceJob | null;
  uploading: boolean;
  opening: boolean;
}) {
  const step = job ? steps[job.status] : undefined;
  const summary = job?.detection_summary;
  let label = uploading ? "Uploading the screenplay…" : step ?? "Opening your workspace…";
  let value: number | undefined;
  let coverage: string | undefined;
  if (job?.status === "detecting" && summary?.total_windows) {
    const processed = summary.completed_windows + summary.failed_windows + summary.skipped_windows;
    const fraction = Math.min(1, processed / summary.total_windows);
    value = Math.round(100 * fraction);
    coverage = `${processed} of ${summary.total_windows} sections processed`;
    if (fraction === 1) label = "Preparing your review…";
  }
  if (opening) {
    label = "Opening your review…";
    value = 100;
  }

  return (
    <section className="analysis-progress" aria-label="Screenplay analysis">
      <p role="status" className="analysis-progress__title">{label}</p>
      <div
        className="progress-track"
        role="progressbar"
        aria-label="Analysis progress"
        aria-valuenow={value}
        aria-valuetext={coverage}
      >
        <span
          className={value === undefined ? "progress-fill progress-fill--indeterminate" : "progress-fill"}
          style={value === undefined ? undefined : { width: `${value}%` }}
        />
      </div>
      {coverage && !opening ? <p className="supporting">{coverage}</p> : null}
    </section>
  );
}
