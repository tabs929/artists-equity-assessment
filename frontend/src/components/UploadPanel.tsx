import { useEffect, useState, type DragEvent } from "react";
import { getDetectionConfig, type LiveAnalysisOptions } from "../api";
import type { DetectionConfig } from "../types";

type Props = {
  busy: boolean;
  maxBytes: number;
  onUpload: (file: File, analysis: LiveAnalysisOptions) => void;
  onSample: () => void;
};

export function UploadPanel({ busy, maxBytes, onUpload, onSample }: Props) {
  const [file, setFile] = useState<File | null>(null);
  const [config, setConfig] = useState<DetectionConfig | null>();
  const [accessCode, setAccessCode] = useState("");
  const [selectionError, setSelectionError] = useState("");
  const [dragging, setDragging] = useState(false);
  const liveReady = config?.live_enabled === true && config.live_ready;
  const inviteRequired = liveReady && config.access_code_required === true;
  const canAnalyze = Boolean(file && liveReady && (!config?.access_code_required || accessCode.trim()) && !busy);

  function chooseFile(files: FileList | null) {
    if (!files?.length || busy) return;
    const next = files[0];
    if (files.length !== 1 || !/\.pdf$/i.test(next.name) || next.size === 0 || next.size > maxBytes) {
      setFile(null);
      setSelectionError(next.size > maxBytes ? "Choose a PDF up to 10 MiB." : "Choose one non-empty PDF.");
      return;
    }
    setFile(next);
    setSelectionError("");
  }

  function handleDragOver(event: DragEvent<HTMLLabelElement>) {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = busy ? "none" : "copy";
    if (!busy) setDragging(true);
  }

  useEffect(() => {
    const controller = new AbortController();

    async function loadOptions() {
      try {
        const next = await getDetectionConfig(controller.signal);
        if (!controller.signal.aborted) setConfig(next);
      } catch {
        if (!controller.signal.aborted) setConfig(null);
      }
    }

    void loadOptions();
    return () => controller.abort();
  }, []);

  return (
    <section className="upload-screen" aria-labelledby="upload-heading">
      <div className="upload-intro">
        <h1 id="upload-heading">Camera change review</h1>
        <p>Review camera changes against the source, then export your decisions to Excel.</p>
      </div>
      <div className="upload-panel upload">
        <h2 id="upload-title">Open a screenplay</h2>
        <form
          aria-labelledby="upload-title"
          onSubmit={(event) => {
            event.preventDefault();
            if (file && canAnalyze) onUpload(file, { accessCode: accessCode.trim() });
          }}
        >
          <label
            className="file-picker"
            data-dragging={dragging}
            data-selected={file !== null}
            onDragOver={handleDragOver}
            onDragLeave={() => setDragging(false)}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              chooseFile(event.dataTransfer.files);
            }}
          >
            <span className="file-icon" aria-hidden="true" />
            <span className="file-copy">
              <strong>{file?.name ?? "Drop a screenplay PDF"}</strong>
              <span id="pdf-requirements">Selectable text · Up to 10 MiB</span>
            </span>
            <span className="file-browse" aria-hidden="true">{file ? "Change PDF" : "Choose PDF"}</span>
            <input
              id="screenplay-pdf"
              className="file-control"
              type="file"
              accept=".pdf,application/pdf"
              aria-label="Screenplay PDF"
              aria-describedby="pdf-requirements selected-pdf"
              disabled={busy}
              onChange={(event) => {
                chooseFile(event.target.files);
                event.target.value = "";
              }}
            />
          </label>
          <span className="visually-hidden" id="selected-pdf" role="status">{file ? `Selected PDF: ${file.name}` : ""}</span>
          {selectionError ? <p className="upload-error" role="alert">{selectionError}</p> : null}
          {inviteRequired && file ? (
            <div className="access-field">
              <label htmlFor="analysis-code">Analysis access code</label>
              <input
                id="analysis-code"
                type="password"
                autoComplete="off"
                maxLength={256}
                value={accessCode}
                onChange={(event) => setAccessCode(event.target.value)}
                disabled={busy}
              />
            </div>
          ) : null}
          <div className="actions upload-actions">
            <button className="button button--primary" disabled={!canAnalyze}>
              Analyze PDF
            </button>
          </div>
        </form>
        <div className="sample-option">
          <div>
            <p>Explore the review workspace with an example.</p>
            {!liveReady && config !== undefined ? <p className="supporting" role="status">PDF analysis is unavailable.</p> : null}
          </div>
          <button className="button button--secondary" type="button" disabled={busy} onClick={onSample}>Try sample</button>
        </div>
      </div>
    </section>
  );
}
