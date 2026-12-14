import { useEffect, useMemo, useState } from "react";
import {
  ApiError,
  clearJob,
  exportPath,
  getJob,
  getSampleScript,
  getWorkbook,
  saveChange,
  uploadScript,
  type ChangeDraft,
} from "./api";
import { ChangeEditor } from "./components/ChangeEditor";
import { ChangesTable } from "./components/ChangesTable";
import { ScriptPanel } from "./components/ScriptPanel";
import { UploadPanel } from "./components/UploadPanel";
import type { CameraChange, JobStatus, SourceBlock, WorkspaceJob } from "./types";

const storageKey = "artists-equity.workspace";
const uploadLimit = 10 * 1024 * 1024;
const statusLabels: Record<JobStatus, string> = {
  queued: "Upload queued",
  scanning: "Scanning PDF",
  extracting: "Extracting script text",
  detecting: "Preparing camera changes",
  completed: "Ready to review",
  partial: "Review available results",
  failed: "Upload could not be processed",
};

function readWorkspace() {
  try {
    return window.sessionStorage.getItem(storageKey);
  } catch {
    return null;
  }
}

function rememberWorkspace(jobId: string | null) {
  try {
    if (jobId) window.sessionStorage.setItem(storageKey, jobId);
    else window.sessionStorage.removeItem(storageKey);
  } catch {
    // Review still works when browser storage is unavailable.
  }
}

function isProcessing(status: JobStatus) {
  return status === "queued" || status === "scanning" || status === "extracting" || status === "detecting";
}

function initialDraft(row: CameraChange): ChangeDraft {
  return {
    description: row.description,
    reviewed_excerpt: row.reviewed_excerpt ?? row.original_excerpt ?? "",
  };
}

function errorMessage(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.message : fallback;
}

function ConnectionStatus() {
  const [state, setState] = useState<"checking" | "connected" | "unavailable">("checking");

  useEffect(() => {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => {
      setState("unavailable");
      controller.abort();
    }, 5000);

    async function check() {
      try {
        const response = await fetch("/api/health", { cache: "no-store", signal: controller.signal });
        const payload = response.ok ? await response.json() : null;
        if (!controller.signal.aborted) setState(payload?.status === "ok" ? "connected" : "unavailable");
      } catch {
        if (!controller.signal.aborted) setState("unavailable");
      } finally {
        window.clearTimeout(timeout);
      }
    }

    void check();
    return () => {
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, []);

  const message = state === "connected" ? "API connected" : state === "checking" ? "Checking API…" : "API unavailable";
  return <span className="connection" data-state={state} role="status">{message}</span>;
}

export function App() {
  const [jobId, setJobId] = useState(readWorkspace);
  const [job, setJob] = useState<WorkspaceJob | null>(null);
  const [busy, setBusy] = useState<"upload" | "clear" | "save" | "reset" | "export" | null>(null);
  const [error, setError] = useState("");
  const [editError, setEditError] = useState("");
  const [pollError, setPollError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [draft, setDraft] = useState<ChangeDraft | null>(null);
  const [saved, setSaved] = useState(false);
  const [editConflict, setEditConflict] = useState(false);
  const [page, setPage] = useState<number | null>(null);
  const [target, setTarget] = useState<{ blockId: string } | null>(null);
  const clearing = busy === "clear";

  const blocks = job?.blocks;
  const blockById = useMemo(
    () => new Map((blocks ?? []).map((block) => [block.block_id, block])),
    [blocks],
  );
  const selectedRow = job?.rows.find((row) => row.row_id === selectedId);
  const savedDraft = selectedRow ? initialDraft(selectedRow) : null;
  const dirty = Boolean(draft && savedDraft && (
    draft.description !== savedDraft.description || draft.reviewed_excerpt !== savedDraft.reviewed_excerpt
  ));

  useEffect(() => {
    if (!jobId || clearing) return;
    const controller = new AbortController();
    let timeout: number | undefined;

    async function poll(id: string) {
      try {
        const next = await getJob(id, controller.signal);
        if (controller.signal.aborted) return;
        setJob(next);
        if (isProcessing(next.status)) timeout = window.setTimeout(() => void poll(id), 700);
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status === 404) {
          rememberWorkspace(null);
          setJobId(null);
          setJob(null);
          setError(error.message);
        } else {
          setPollError(errorMessage(error, "Could not refresh the upload status."));
        }
      }
    }

    void poll(jobId);
    return () => {
      controller.abort();
      if (timeout !== undefined) window.clearTimeout(timeout);
    };
  }, [jobId, refresh, clearing]);

  async function openScript(file?: File) {
    if (file && file.size > uploadLimit) {
      setError("Choose a PDF up to 10 MiB.");
      return;
    }
    setBusy("upload");
    setError("");
    setPollError("");
    try {
      const next = await uploadScript(file ?? await getSampleScript());
      rememberWorkspace(next.job_id);
      setJobId(next.job_id);
      setJob(next);
      setSelectedId(null);
      setDraft(null);
      setPage(null);
      setTarget(null);
      setSaved(false);
      setEditConflict(false);
      setEditError("");
    } catch (error) {
      setError(errorMessage(error, "The PDF could not be uploaded. Try again."));
    } finally {
      setBusy(null);
    }
  }

  async function discardWorkspace() {
    if (!jobId || dirty || busy) return;
    setBusy("clear");
    setError("");
    try {
      await clearJob(jobId);
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) {
        setError(errorMessage(error, "The script could not be cleared. Try again."));
        setBusy(null);
        return;
      }
    }
    rememberWorkspace(null);
    setJobId(null);
    setJob(null);
    setPollError("");
    setBusy(null);
  }

  function navigateTo(block: SourceBlock) {
    setPage(block.page);
    setTarget({ blockId: block.block_id });
  }

  function chooseRow(row: CameraChange) {
    if (row.row_id !== selectedId) {
      setSelectedId(row.row_id);
      setDraft(initialDraft(row));
      setSaved(false);
      setEditConflict(false);
      setEditError("");
    }
    const evidence = row.original_spans[0];
    const block = evidence ? blockById.get(evidence.block_id) : undefined;
    if (block) navigateTo(block);
  }

  async function submitEdit() {
    if (!job || !selectedRow || !draft || busy || editConflict) return;
    setBusy("save");
    setEditError("");
    setSaved(false);
    try {
      const next = await saveChange(job, selectedRow.row_id, draft);
      setJob(next);
      const updated = next.rows.find((row) => row.row_id === selectedRow.row_id);
      if (updated) setDraft(initialDraft(updated));
      setSaved(true);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setEditConflict(true);
        setEditError("The saved version changed. Reset edits to load the latest saved row.");
      } else {
        setEditError(errorMessage(error, "Your edits could not be saved. Try again."));
      }
    } finally {
      setBusy(null);
    }
  }

  async function resetEdits() {
    if (!job || !selectedRow || busy) return;
    if (!editConflict) {
      setDraft(initialDraft(selectedRow));
      setEditError("");
      return;
    }
    setBusy("reset");
    try {
      const latest = await getJob(job.job_id);
      const row = latest.rows.find((item) => item.row_id === selectedRow.row_id);
      setJob(latest);
      setSelectedId(row?.row_id ?? null);
      setDraft(row ? initialDraft(row) : null);
      setEditConflict(false);
      setEditError("");
    } catch (error) {
      setEditError(errorMessage(error, "Could not load the latest saved row. Try again."));
    } finally {
      setBusy(null);
    }
  }

  async function downloadWorkbook() {
    if (!jobId || dirty || busy) return;
    setBusy("export");
    setError("");
    try {
      const url = URL.createObjectURL(await getWorkbook(jobId));
      const link = document.createElement("a");
      link.href = url;
      link.download = "camera-changes.xlsx";
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      setError(errorMessage(error, "Could not download the workbook. Try again."));
    } finally {
      setBusy(null);
    }
  }

  const reviewable = job?.status === "completed" || job?.status === "partial";

  return (
    <>
      <header className="site-header">
        <div className="site-header__inner">
          <span className="brand">Artists Equity</span>
          <ConnectionStatus />
        </div>
      </header>
      <main className="workspace">
        <div className="workspace-heading">
          <h1>Camera Change Review</h1>
          {jobId ? (
            <div className="actions workspace-actions">
              {job?.status === "completed" ? (
                dirty || busy ? (
                  <button className="button button--primary" disabled>
                    {busy === "export" ? "Preparing Excel…" : "Download Excel"}
                  </button>
                ) : (
                  <a className="button button--primary" href={exportPath(jobId)} onClick={(event) => {
                    event.preventDefault();
                    void downloadWorkbook();
                  }}>Download Excel</a>
                )
              ) : null}
              <button className="button button--secondary" disabled={dirty || Boolean(busy)} onClick={() => void discardWorkspace()}>
                {busy === "clear" ? "Clearing…" : "Clear script"}
              </button>
            </div>
          ) : null}
        </div>
        {error ? <p className="message message--error" role="alert">{error}</p> : null}
        {!jobId ? (
          <>
            <p className="workspace-intro supporting">Review camera changes against the script, save edits, and export your notes to Excel.</p>
            <UploadPanel busy={busy === "upload"} onUpload={(file) => void openScript(file)} onSample={() => void openScript()} />
            {busy === "upload" ? <p className="supporting" role="status">Uploading PDF…</p> : null}
          </>
        ) : null}
        {jobId && !job && !pollError ? <p className="message" role="status">Opening your workspace…</p> : null}
        {pollError ? (
          <div className="message message--error">
            <p role="alert">{pollError}</p>
            <button className="text-button" onClick={() => {
              setPollError("");
              setRefresh((value) => value + 1);
            }}>Retry status check</button>
          </div>
        ) : null}
        {job && isProcessing(job.status) ? (
          <section className="panel processing" aria-label="Upload progress">
            <p role="status">{statusLabels[job.status]}</p>
            <progress value={job.completed} max={Math.max(1, job.total)} aria-label="Processing steps" />
          </section>
        ) : null}
        {job?.status === "failed" ? (
          <div className="message message--error" role="alert">
            <strong>{statusLabels.failed}</strong>
            <p>{job.error_summary ?? "Clear this script and try again."}{job.error_page ? ` (PDF page ${job.error_page})` : ""}</p>
          </div>
        ) : null}
        {job && reviewable ? (
          <>
            {dirty ? <p className="message" role="status">Save or reset your edits before exporting or changing rows.</p> : null}
            {job.status === "partial" ? <p className="message" role="status">{job.error_summary ?? statusLabels.partial}</p> : null}
            {job.detection_source === "sample" ? <p className="supporting workspace-mode">Sample screenplay · Demo suggestions</p> : null}
            {job.detection_source === "unavailable" ? (
              <p className="message">Script extracted. Demo suggestions are available for the sample screenplay.</p>
            ) : null}
            <div className="review-layout">
              <div className="review-main">
                <ChangesTable rows={job.rows} blockById={blockById} selectedId={selectedId} disabled={dirty || Boolean(busy)} onSelect={chooseRow} />
                {selectedRow && draft ? (
                  <>
                    {editError ? <p className="message message--error" role="alert">{editError}</p> : null}
                    <ChangeEditor
                      row={selectedRow}
                      draft={draft}
                      blockById={blockById}
                      dirty={dirty}
                      busy={busy === "save" || busy === "reset"}
                      conflict={editConflict}
                      saved={saved}
                      onChange={(value) => { setDraft(value); setSaved(false); }}
                      onNavigate={navigateTo}
                      onSave={() => void submitEdit()}
                      onReset={() => void resetEdits()}
                    />
                  </>
                ) : null}
              </div>
              <ScriptPanel
                blocks={job.blocks}
                page={page}
                target={target}
                spans={selectedRow?.original_spans ?? []}
                onPageChange={(nextPage) => { setPage(nextPage); setTarget(null); }}
              />
            </div>
          </>
        ) : null}
      </main>
    </>
  );
}
