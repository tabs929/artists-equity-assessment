import type { ChangeDraft } from "../api";
import type { CameraChange, SourceBlock } from "../types";

type Props = {
  row: CameraChange;
  draft: ChangeDraft;
  blockById: ReadonlyMap<string, SourceBlock>;
  dirty: boolean;
  busy: boolean;
  conflict: boolean;
  saved: boolean;
  onChange: (draft: ChangeDraft) => void;
  onNavigate: (block: SourceBlock) => void;
  onSave: () => void;
  onReset: () => void;
};

export function ChangeEditor({
  row, draft, blockById, dirty, busy, conflict, saved, onChange, onNavigate, onSave, onReset,
}: Props) {
  const sourceByPage = new Map<number, SourceBlock>();
  for (const span of row.original_spans) {
    const block = blockById.get(span.block_id);
    if (block && !sourceByPage.has(block.page)) sourceByPage.set(block.page, block);
  }
  const details = [
    ["Scene heading", row.scene_heading],
    ["Subject", row.subject],
    ["From", row.from_location],
    ["To", row.to_location],
    ["Time", row.time_cue],
    ["Cue", row.cue === "manual" ? "Manual" : row.cue === "explicit" ? "Explicit" : "Inferred"],
    ["Notes", row.reviewer_notes],
  ];

  return (
    <section className="panel" aria-labelledby="editor-title">
      <div className="panel-heading"><h2 id="editor-title">Edit change</h2></div>
      <div className="panel-body">
        <div className="evidence-heading">
          <h3>Original evidence</h3>
          <div className="evidence-pages">
            {[...sourceByPage.values()].map((block) => (
              <button key={block.page} type="button" className="text-button" onClick={() => onNavigate(block)}>
                PDF page {block.page}
              </button>
            ))}
          </div>
        </div>
        <blockquote>{row.original_excerpt ?? "No source passage."}</blockquote>
        <dl className="change-details">
          {details.map(([label, value]) => value ? (
            <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
          ) : null)}
        </dl>
        <form className="editor-form" onSubmit={(event) => {
          event.preventDefault();
          if (dirty && !busy && !conflict && draft.description.trim()) onSave();
        }}>
          <label>
            Description
            <textarea
              required
              maxLength={4000}
              rows={2}
              value={draft.description}
              disabled={busy}
              onChange={(event) => onChange({ ...draft, description: event.target.value })}
            />
          </label>
          <label>
            Reviewed excerpt
            <textarea
              rows={3}
              maxLength={4000}
              value={draft.reviewed_excerpt}
              disabled={busy}
              onChange={(event) => onChange({ ...draft, reviewed_excerpt: event.target.value })}
            />
          </label>
          <div className="actions">
            <button className="button button--primary" disabled={busy || conflict || !dirty || !draft.description.trim()}>
              {busy ? "Saving…" : "Save changes"}
            </button>
            {dirty || conflict ? (
              <button className="button button--secondary" type="button" disabled={busy} onClick={onReset}>
                Reset edits
              </button>
            ) : null}
            {saved && !dirty ? <span className="supporting" role="status">Changes saved.</span> : null}
          </div>
        </form>
      </div>
    </section>
  );
}
