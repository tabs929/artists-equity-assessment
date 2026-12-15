import { useEffect, useState } from "react";
import { getDetectionConfig, type LiveAnalysisOptions } from "../api";
import type { DetectionConfig } from "../types";

type Props = {
  busy: boolean;
  onUpload: (file: File, analysis: LiveAnalysisOptions) => void;
  onSample: () => void;
};

export function UploadPanel({ busy, onUpload, onSample }: Props) {
  const [file, setFile] = useState<File | null>(null);
  const [config, setConfig] = useState<DetectionConfig | null>();
  const [accessCode, setAccessCode] = useState("");
  const [fresh, setFresh] = useState(false);
  const liveReady = config?.live_enabled === true && config.live_ready;
  const canAnalyze = Boolean(file && liveReady && (!config?.access_code_required || accessCode.trim()) && !busy);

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
    <section className="upload panel stage-card" aria-labelledby="upload-title">
      <h2 id="upload-title">Open a screenplay</h2>
      <form onSubmit={(event) => {
        event.preventDefault();
        if (file && canAnalyze) onUpload(file, { accessCode: accessCode.trim(), fresh });
      }}>
        <div className="file-picker">
          <label htmlFor="screenplay-pdf">Screenplay PDF</label>
          <input
            id="screenplay-pdf"
            type="file"
            accept=".pdf,application/pdf"
            disabled={busy}
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null);
              setFresh(false);
            }}
          />
          <p className="supporting">PDFs with selectable text, up to 10 MiB.</p>
        </div>
        {liveReady && config?.access_code_required ? (
          <div className="file-picker">
            <label htmlFor="analysis-code">Analysis access code</label>
            <input id="analysis-code" type="password" autoComplete="off" maxLength={256}
              value={accessCode} onChange={(event) => setAccessCode(event.target.value)} disabled={busy} />
          </div>
        ) : null}
        {liveReady && file ? (
          <details className="analysis-settings">
            <summary>Analysis settings</summary>
            <label className="actions">
              <input type="checkbox" checked={fresh} disabled={busy} onChange={(event) => setFresh(event.target.checked)} />
              Start a new paid analysis if results already exist
            </label>
          </details>
        ) : null}
        {liveReady ? (
          <p className="supporting" id="live-upload-disclosure">
            Qwen4 analysis sends extracted text to OpenRouter. Continue only if you have permission to share it.
          </p>
        ) : config !== undefined ? (
          <p className="supporting" role="status">
            PDF analysis is unavailable. You can still try the sample.
          </p>
        ) : null}
        <div className="actions">
          <button
            className="button button--primary"
            disabled={!canAnalyze}
            aria-describedby={liveReady ? "live-upload-disclosure" : undefined}
          >
            Analyze PDF
          </button>
          <button className="button button--secondary" type="button" disabled={busy} onClick={onSample}>
            Try sample
          </button>
        </div>
      </form>
    </section>
  );
}
