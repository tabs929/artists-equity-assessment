import { useEffect, useMemo, useState } from "react";
import {
  addChange,
  ApiError,
  clearJob,
  exportPath,
  getJob,
  getWorkbook,
  openSample,
  removeChange,
  restoreChange,
  saveBlock,
  saveChange,
  uploadScript,
  type ChangeDraft,
  type LiveAnalysisOptions,
} from "./api";
import { AnalysisProgress } from "./components/AnalysisProgress";
import { ChangeEditor } from "./components/ChangeEditor";
import { ChangesTable } from "./components/ChangesTable";
import { DetectionRunSummary } from "./components/DetectionRunSummary";
import { ScriptPanel, type PassageEdit } from "./components/ScriptPanel";
import { UploadPanel } from "./components/UploadPanel";
import {
  reviewAnchor,
  type CameraChange,
  type JobStatus,
  type SourceBlock,
  type WorkspaceJob,
} from "./types";

const storageKey = "artists-equity.workspace";
const uploadLimit = 10 * 1024 * 1024;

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

function initialDraft(row?: CameraChange): ChangeDraft {
  return {
    description: row?.description ?? "",
    reviewed_excerpt: row?.reviewed_excerpt ?? row?.original_excerpt ?? "",
    review_status: row?.review_status ?? "needs_review",
    category: row?.category ?? "other",
    scene_label: row?.scene_label ?? null,
    scene_heading: row?.scene_heading ?? null,
    subject: row?.subject ?? null,
    from_location: row?.from_location ?? null,
    to_location: row?.to_location ?? null,
    time_cue: row?.time_cue ?? null,
    reviewer_notes: row?.reviewer_notes ?? null,
    visual_beat: row?.visual_beat ?? null,
    coverage: row?.coverage ?? null,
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

  if (state !== "unavailable") return null;
  return <span className="connection" role="status">Service unavailable</span>;
}

export function App() {
  const [jobId, setJobId] = useState(readWorkspace);
  const [job, setJob] = useState<WorkspaceJob | null>(null);
  const [processingJobId, setProcessingJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState<
    "upload" | "clear" | "save" | "reset" | "export" | "remove" | "restore" | "passage" | null
  >(null);
  const [error, setError] = useState("");
  const [editError, setEditError] = useState("");
  const [pollError, setPollError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [draft, setDraft] = useState<ChangeDraft | null>(null);
  const [draftRevision, setDraftRevision] = useState<number | null>(null);
  const [newSource, setNewSource] = useState<SourceBlock | null>(null);
  const [passageEdit, setPassageEdit] = useState<(PassageEdit & { workspaceRevision: number }) | null>(null);
  const [passageError, setPassageError] = useState("");
  const [passageConflict, setPassageConflict] = useState(false);
  const [passageNotice, setPassageNotice] = useState("");
  const [removedId, setRemovedId] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [editConflict, setEditConflict] = useState(false);
  const [screenplayName, setScreenplayName] = useState("");
  const [page, setPage] = useState<number | null>(null);
  const [target, setTarget] = useState<{ blockId: string } | null>(null);
  const clearing = busy === "clear";
  const uploading = busy === "upload";
  const ready = job?.status === "completed" || job?.status === "partial";
  const openingReview = ready && processingJobId === job?.job_id;
  const reviewable = ready && !openingReview;
  const showProgress = uploading || openingReview || (
    job ? isProcessing(job.status) : jobId !== null && !pollError
  );

  useEffect(() => {
    if (!openingReview) return;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const timer = window.setTimeout(() => setProcessingJobId(null), reduceMotion ? 0 : 460);
    return () => window.clearTimeout(timer);
  }, [jobId, openingReview]);

  const blocks = job?.blocks;
  const pageCount = useMemo(() => new Set((blocks ?? []).map((block) => block.page)).size, [blocks]);
  const blockById = useMemo(
    () => new Map((blocks ?? []).map((block) => [block.block_id, block])),
    [blocks],
  );
  const selectedRow = job?.rows.find((row) => row.row_id === selectedId);
  const savedDraft = selectedRow ? initialDraft(selectedRow) : null;
  const adding = newSource !== null;
  const rowDirty = Boolean(draft && savedDraft && JSON.stringify(draft) !== JSON.stringify(savedDraft));
  const dirty = adding || passageEdit !== null || rowDirty;
  const selectedAnchor = selectedRow ? reviewAnchor(selectedRow) : undefined;
  const activeSpans = useMemo(() => selectedAnchor ? [selectedAnchor] : [], [selectedAnchor]);
  const evidenceBlock = selectedAnchor ? blockById.get(selectedAnchor.block_id) : undefined;

  useEffect(() => {
    if (!jobId || clearing) return;
    const controller = new AbortController();
    let timeout: number | undefined;

    async function poll(id: string) {
      try {
        const next = await getJob(id, controller.signal);
        if (controller.signal.aborted) return;
        setJob(next);
        if (isProcessing(next.status)) {
          setProcessingJobId(id);
          timeout = window.setTimeout(() => void poll(id), 700);
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status === 404) {
          rememberWorkspace(null);
          setJobId(null);
          setJob(null);
          setScreenplayName("");
          setProcessingJobId(null);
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

  async function openScript(file?: File, analysis?: LiveAnalysisOptions) {
    if (file && file.size > uploadLimit) {
      setError("Choose a PDF up to 10 MiB.");
      return;
    }
    setBusy("upload");
    setError("");
    setPollError("");
    try {
      const next = file ? await uploadScript(file, analysis) : await openSample();
      rememberWorkspace(next.job_id);
      setJobId(next.job_id);
      setJob(next);
      setScreenplayName(file?.name.replace(/\.pdf$/i, "").trim() || "");
      setProcessingJobId(next.job_id);
      setSelectedId(null);
      setDraft(null);
      setDraftRevision(null);
      setNewSource(null);
      setPassageEdit(null);
      setPassageNotice("");
      setRemovedId(null);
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
    setScreenplayName("");
    setProcessingJobId(null);
    setPollError("");
    setPassageNotice("");
    setBusy(null);
  }

  function navigateTo(block: SourceBlock) {
    setPage(block.page);
    setTarget({ blockId: block.block_id });
  }

  function viewEvidence(block: SourceBlock) {
    navigateTo(block);
    focusScreenplay(true);
  }

  function focusScreenplay(showEvidence = false) {
    window.requestAnimationFrame(() => {
      const panel = document.getElementById("screenplay-pane");
      const evidence = showEvidence ? panel?.querySelector("mark") : null;
      (evidence ?? panel)?.scrollIntoView({ block: evidence ? "center" : "start" });
      panel?.focus({ preventScroll: true });
    });
  }

  function chooseRow(row: CameraChange, revision = job?.revision ?? null) {
    if (row.row_id !== selectedId) {
      setSelectedId(row.row_id);
      setDraft(initialDraft(row));
      setDraftRevision(revision);
      setSaved(false);
      setEditConflict(false);
      setEditError("");
    }
    const evidence = reviewAnchor(row);
    const block = evidence ? blockById.get(evidence.block_id) : undefined;
    if (block) navigateTo(block);
  }

  function startAdd(source: SourceBlock) {
    if (dirty || busy) return;
    setSelectedId(null);
    setNewSource(source);
    setDraft(initialDraft());
    setEditError("");
    setEditConflict(false);
    setSaved(false);
    setPassageNotice("");
    navigateTo(source);
  }

  function startPassageEdit(block: SourceBlock, kind: PassageEdit["kind"]) {
    if (!job || dirty || busy || (kind === "anchor" && !selectedRow)) return;
    const context = { block, workspaceRevision: job.revision };
    setPassageEdit(
      kind === "anchor"
        ? { kind, ...context }
        : { kind, ...context, text: block.corrected_text ?? block.original_text },
    );
    setPassageError("");
    setPassageConflict(false);
    setPassageNotice("");
    navigateTo(block);
  }

  async function submitPassage(change: { correctedText: string | null } | { start: number; end: number }) {
    if (!job || !passageEdit || busy || passageConflict) return;
    const { block } = passageEdit;
    setBusy("passage");
    setPassageError("");
    try {
      const editedJob = { ...job, revision: passageEdit.workspaceRevision };
      const next = "correctedText" in change
        ? await saveBlock(editedJob, block.block_id, change.correctedText)
        : await saveEvidence(editedJob, block, change);
      setJob(next);
      const latest = next.rows.find((row) => row.row_id === selectedId);
      setSelectedId(latest?.row_id ?? null);
      setDraft(latest ? initialDraft(latest) : null);
      setDraftRevision(latest ? next.revision : null);
      setSaved(false);
      setPassageNotice("correctedText" in change ? "Script text saved." : "Reviewed evidence moved.");
      setPassageEdit(null);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setRefresh((value) => value + 1);
        setPassageConflict(true);
        setPassageError("The saved review changed. Cancel and reopen the passage to use the latest version.");
      } else {
        setPassageError(errorMessage(error, "Could not save the passage. Try again."));
      }
    } finally {
      setBusy(null);
    }
  }

  function saveEvidence(job: WorkspaceJob, block: SourceBlock, range: { start: number; end: number }) {
    if (!selectedRow) throw new Error("Select a camera change before moving its evidence.");
    return saveChange(job, selectedRow.row_id, { ...initialDraft(selectedRow), review_status: "needs_review" }, {
      ...range, block_id: block.block_id, text_revision: block.revision,
    });
  }

  async function submitEdit(confirm = false) {
    if (!job || (!selectedRow && !adding) || !draft || busy || editConflict || passageEdit) return;
    setBusy("save");
    setEditError("");
    setSaved(false);
    try {
      if (newSource) {
        setJob(await addChange(job, draft.description, newSource.block_id));
        setNewSource(null);
        setDraft(null);
      } else if (selectedRow && draftRevision !== null) {
        const changes = confirm ? { ...draft, review_status: "confirmed" as const } : draft;
        const next = await saveChange({ ...job, revision: draftRevision }, selectedRow.row_id, changes);
        setJob(next);
        const updated = next.rows.find((row) => row.row_id === selectedRow.row_id);
        setDraft(updated ? initialDraft(updated) : null);
        setDraftRevision(updated ? next.revision : null);
      }
      setSaved(true);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        if (adding) {
          setRefresh((value) => value + 1);
          setEditError("The review changed. Your text is still here. Try adding the change again.");
        } else {
          setEditConflict(true);
          setEditError("The saved version changed. Reset edits to load the latest saved row.");
        }
      } else {
        setEditError(errorMessage(error, "Your edits could not be saved. Try again."));
      }
    } finally {
      setBusy(null);
    }
  }

  async function resetEdits() {
    if (adding && !busy) {
      setNewSource(null);
      setDraft(null);
      setEditConflict(false);
      setEditError("");
      return;
    }
    if (!job || !selectedRow || busy) return;
    if (!editConflict && draftRevision === job.revision) {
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
      setDraftRevision(row ? latest.revision : null);
      setEditConflict(false);
      setEditError("");
    } catch (error) {
      setEditError(errorMessage(error, "Could not load the latest saved row. Try again."));
    } finally {
      setBusy(null);
    }
  }

  async function changeRemoval(rowId: string, action: "remove" | "restore") {
    if (!job || dirty || busy) return;
    const restoring = action === "restore";
    setBusy(action);
    setError("");
    try {
      const next = await (restoring ? restoreChange(job, rowId) : removeChange(job, rowId));
      setJob(next);
      setRemovedId(restoring ? null : rowId);
      setSaved(false);
      if (!restoring && selectedId === rowId) {
        setSelectedId(null);
        setDraft(null);
        setDraftRevision(null);
        setEditConflict(false);
        setEditError("");
      } else if (restoring && !selectedId) {
        const restored = next.rows.find((row) => row.row_id === rowId);
        if (restored) chooseRow(restored, next.revision);
      } else if (selectedId) {
        const selected = next.rows.find((row) => row.row_id === selectedId);
        setSelectedId(selected?.row_id ?? null);
        setDraft(selected ? initialDraft(selected) : null);
        setDraftRevision(selected ? next.revision : null);
      }
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) setRefresh((value) => value + 1);
      setError(errorMessage(error, restoring ? "Could not restore the change." : "Could not remove the change."));
    } finally {
      setBusy(null);
    }
  }

  async function downloadWorkbook() {
    if (!jobId || busy || dirty) return;
    setBusy("export");
    setError("");
    try {
      const url = URL.createObjectURL(await getWorkbook(jobId));
      const link = document.createElement("a");
      link.href = url;
      link.download = "screenplay.xlsx";
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      setError(errorMessage(error, "Could not download the workbook. Try again."));
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <header className="site-header">
        <div className="site-header__inner">
          <span className="brand">Artists Equity</span>
          {jobId || uploading ? <span className="site-header__title">Camera Change Review</span> : null}
          <ConnectionStatus />
          {jobId ? (
            <button
              className="button button--quiet site-header__action"
              disabled={dirty || Boolean(busy)}
              onClick={() => void discardWorkspace()}
            >
              {busy === "clear" ? "Clearing…" : "Clear screenplay"}
            </button>
          ) : null}
        </div>
      </header>
      <main className={showProgress ? "workspace workspace--analyzing" : "workspace"}>
        <div className="workspace-content">
          {reviewable && jobId && job ? (
            <div className="workspace-heading">
              <div className="workspace-heading__title">
                <h1>{screenplayName || (job.detection_source === "sample" ? "Sample screenplay" : "Screenplay review")}</h1>
                <p className="supporting">{pageCount} {pageCount === 1 ? "page" : "pages"} with text · {job.rows.length} camera {job.rows.length === 1 ? "change" : "changes"}</p>
              </div>
              <div className="actions workspace-actions">
                {busy || dirty ? (
                  <>
                    <button className="button button--accent" disabled>
                      {busy === "export" ? "Preparing Excel…" : "Download Excel"}
                    </button>
                    {dirty ? <span className="supporting">Save or cancel edits to download Excel.</span> : null}
                  </>
                ) : (
                  <a
                    className="button button--accent"
                    href={exportPath(jobId)}
                    onClick={(event) => {
                      event.preventDefault();
                      void downloadWorkbook();
                    }}
                  >
                    Download Excel
                  </a>
                )}
              </div>
            </div>
          ) : null}
          {error ? <p className="message message--error" role="alert">{error}</p> : null}
          {passageNotice ? <p className="message" role="status">{passageNotice}</p> : null}
          {!jobId ? (
            <div className="landing-content" hidden={uploading}>
              <UploadPanel
                busy={uploading}
                maxBytes={uploadLimit}
                onUpload={(file, analysis) => void openScript(file, analysis)}
                onSample={() => void openScript()}
              />
            </div>
          ) : null}
          {showProgress ? <AnalysisProgress job={job} uploading={uploading} opening={openingReview} /> : null}
          {pollError ? (
            <div className="message message--error">
              <p role="alert">{pollError}</p>
              <button
                className="text-button"
                onClick={() => {
                  setPollError("");
                  setRefresh((value) => value + 1);
                }}
              >
                Retry status check
              </button>
            </div>
          ) : null}
          {job?.status === "failed" ? (
            <div className="message message--error" role="alert">
              <strong>Couldn’t open the screenplay</strong>
              <p>{job.error_summary ?? "Open a new screenplay to try again."}{job.error_page ? ` (PDF page ${job.error_page})` : ""}</p>
            </div>
          ) : null}
          {job && reviewable ? (
            <div className="review-content">
              {job.status === "partial" ? (
                <DetectionRunSummary
                  pages={job.detection_summary?.unreviewed_pages ?? []}
                  note={job.error_code === "UNVERIFIED_EVIDENCE" ? null : job.error_summary}
                  onPage={(nextPage) => {
                    if (!adding && !passageEdit) {
                      setPage(nextPage);
                      setTarget(null);
                      focusScreenplay();
                    }
                  }}
                />
              ) : null}
              <nav className="mobile-review-nav" aria-label="Review panels">
                <a href="#screenplay-pane">Screenplay</a>
                <a href="#camera-changes-pane">Camera changes</a>
              </nav>
              <div className="review-layout">
                <ScriptPanel
                  blocks={job.blocks}
                  page={page}
                  target={target}
                  spans={activeSpans}
                  onPageChange={(nextPage) => {
                    setPage(nextPage);
                    setTarget(null);
                  }}
                  onAdd={startAdd}
                  addDisabled={dirty || Boolean(busy)}
                  changeAdded={saved && !selectedRow && !adding}
                  passageEdit={passageEdit}
                  passageError={passageError}
                  passageBusy={busy === "passage"}
                  passageConflict={passageConflict}
                  canAnchor={Boolean(selectedRow)}
                  onEditPassage={startPassageEdit}
                  onCorrectionText={(text) => setPassageEdit((current) =>
                    current?.kind === "correction" ? { ...current, text } : current
                  )}
                  onSaveCorrection={(correctedText) => void submitPassage({ correctedText })}
                  onSaveAnchor={(start, end) => void submitPassage({ start, end })}
                  onCancelPassage={() => {
                    setPassageEdit(null);
                    setPassageError("");
                  }}
                  pendingChange={newSource && draft ? {
                    blockId: newSource.block_id,
                    description: draft.description,
                    error: editError,
                    busy: busy === "save",
                    onChange: (description) => setDraft({ ...draft, description }),
                    onSave: () => void submitEdit(),
                    onCancel: () => void resetEdits(),
                  } : null}
                />
                <div className="review-main" id="camera-changes-pane" tabIndex={-1}>
                  <ChangesTable
                    rows={job.rows}
                    blockById={blockById}
                    selectedId={selectedId}
                    disabled={dirty || Boolean(busy)}
                    removed={removedId !== null}
                    onSelect={chooseRow}
                    onUndo={() => { if (removedId) void changeRemoval(removedId, "restore"); }}
                  />
                  {selectedRow && draft ? (
                    <>
                      {editError ? <p className="message message--error" role="alert">{editError}</p> : null}
                      <ChangeEditor
                        draft={draft}
                        dirty={rowDirty}
                        busy={Boolean(busy) || passageEdit !== null}
                        conflict={editConflict}
                        saved={saved}
                        onChange={(value) => { setDraft(value); setSaved(false); }}
                        onSave={(confirm) => void submitEdit(confirm)}
                        onReset={() => void resetEdits()}
                        onViewEvidence={evidenceBlock ? () => viewEvidence(evidenceBlock) : undefined}
                        onRemove={() => void changeRemoval(selectedRow.row_id, "remove")}
                      />
                    </>
                  ) : null}
                </div>
              </div>
            </div>
          ) : null}
        </div>
      </main>
    </>
  );
}
