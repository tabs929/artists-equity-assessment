import { useState } from "react";

type Props = {
  busy: boolean;
  onUpload: (file: File) => void;
  onSample: () => void;
};

export function UploadPanel({ busy, onUpload, onSample }: Props) {
  const [file, setFile] = useState<File | null>(null);

  return (
    <section className="upload panel" aria-labelledby="upload-title">
      <h2 id="upload-title">Open a screenplay</h2>
      <p className="supporting">Text-based PDFs up to 10 MiB.</p>
      <form onSubmit={(event) => {
        event.preventDefault();
        if (file && !busy) onUpload(file);
      }}>
        <div className="file-picker">
          <label htmlFor="screenplay-pdf">Screenplay PDF</label>
          <input
            id="screenplay-pdf"
            type="file"
            accept=".pdf,application/pdf"
            disabled={busy}
            onChange={(event) => setFile(event.target.files?.[0] ?? null)}
          />
        </div>
        <div className="actions">
          <button className="button button--primary" disabled={!file || busy}>
            Upload PDF
          </button>
          <button className="button button--secondary" type="button" disabled={busy} onClick={onSample}>
            Try sample
          </button>
        </div>
      </form>
    </section>
  );
}
