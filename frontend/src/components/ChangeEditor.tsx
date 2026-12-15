import type { ChangeDraft } from "../api";
import type { Category, CoverageMode, CoverageSuggestion, VisualBeat } from "../types";

const categories: Record<Category, string> = {
  scene_heading: "Scene heading", transition: "Transition", location_shift: "Location shift",
  time_shift: "Time shift", subject_change: "Subject change", focus_change: "Focus change", other: "Other",
};
const visualBeats: Record<VisualBeat, string> = {
  arrival: "Arrival", departure: "Departure", reveal: "Reveal", reaction: "Reaction",
  tone_shift: "Tone shift", ensemble: "Ensemble", action: "Action", quiet_dialogue: "Quiet dialogue",
};
const coverageModes: Record<CoverageMode, string> = {
  cut: "Cut", hold: "Hold", move: "Move", tandem: "Tandem", transition: "Transition",
};
const textFields = [
  ["scene_label", "Scene label"], ["scene_heading", "Scene heading"], ["subject", "Subject or focus"],
  ["from_location", "From location"], ["to_location", "To location"], ["time_cue", "Time cue"],
] as const;
const coverageFields = [
  ["setup", "Camera setup"], ["timing", "Coverage timing"], ["rationale", "Coverage rationale"],
] as const;

type Props = {
  draft: ChangeDraft;
  dirty: boolean;
  busy: boolean;
  conflict: boolean;
  saved: boolean;
  onChange: (draft: ChangeDraft) => void;
  onSave: (confirm?: boolean) => void;
  onReset: () => void;
  onViewEvidence?: () => void;
  onRemove: () => void;
};

export function ChangeEditor({ draft, dirty, busy, conflict, saved, onChange, onSave, onReset, onViewEvidence, onRemove }: Props) {
  const canSubmit = !busy && !conflict && Boolean(draft.description.trim());
  const detailsDisabled = busy || conflict;
  function updateCoverage(update: Partial<CoverageSuggestion>) {
    const coverage = { mode: null, setup: null, timing: null, rationale: null, ...draft.coverage, ...update };
    onChange({ ...draft, coverage: Object.values(coverage).some(Boolean) ? coverage : null });
  }

  return (
    <section className="panel change-editor" aria-labelledby="editor-title">
      <h2 id="editor-title" className="visually-hidden">Edit camera change</h2>
      <form className="panel-body editor-form" onSubmit={(event) => {
        event.preventDefault();
        if (canSubmit && dirty) onSave();
      }}>
        <label>
          Camera change
          <textarea required maxLength={4000} rows={2} value={draft.description} disabled={busy}
            onChange={(event) => onChange({ ...draft, description: event.target.value })} />
        </label>
        {onViewEvidence ? (
          <button className="text-button editor-evidence" type="button" disabled={busy} onClick={onViewEvidence}>
            View evidence
          </button>
        ) : null}
        <details className="change-details">
          <summary>Change details</summary>
          <div className="editor-form">
            <label>Change type
              <select value={draft.category} disabled={detailsDisabled}
                onChange={(event) => onChange({ ...draft, category: event.target.value as Category })}>
                {Object.entries(categories).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            {textFields.map(([field, label]) => (
              <label key={field}>{label}
                <input value={draft[field] ?? ""} maxLength={4000} disabled={detailsDisabled}
                  onChange={(event) => onChange({ ...draft, [field]: event.target.value || null })} />
              </label>
            ))}
            <label>Visual beat
              <select value={draft.visual_beat ?? ""} disabled={detailsDisabled}
                onChange={(event) => onChange({ ...draft, visual_beat: (event.target.value || null) as VisualBeat | null })}>
                <option value="">Unspecified</option>
                {Object.entries(visualBeats).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            <label>Coverage mode
              <select value={draft.coverage?.mode ?? ""} disabled={detailsDisabled}
                onChange={(event) => updateCoverage({ mode: (event.target.value || null) as CoverageMode | null })}>
                <option value="">Unspecified</option>
                {Object.entries(coverageModes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            {coverageFields.map(([field, label]) => (
              <label key={field}>{label}
                <textarea rows={2} value={draft.coverage?.[field] ?? ""} maxLength={4000} disabled={detailsDisabled}
                  onChange={(event) => updateCoverage({ [field]: event.target.value || null })} />
              </label>
            ))}
            <label>Reviewed excerpt
              <textarea rows={3} value={draft.reviewed_excerpt} maxLength={4000} disabled={detailsDisabled}
                onChange={(event) => onChange({ ...draft, reviewed_excerpt: event.target.value })} />
            </label>
            <label>Reviewer notes
              <textarea rows={2} value={draft.reviewer_notes ?? ""} maxLength={4000} disabled={detailsDisabled}
                onChange={(event) => onChange({ ...draft, reviewer_notes: event.target.value || null })} />
            </label>
          </div>
        </details>
        <div className="actions">
          <button className="button button--primary" disabled={!canSubmit || !dirty}>
            {busy ? "Saving…" : "Save changes"}
          </button>
          {draft.review_status === "needs_review" ? (
            <button type="button" className="button button--secondary" disabled={!canSubmit}
              onClick={() => onSave(true)}>Save and confirm</button>
          ) : (
            <button type="button" className="button button--secondary" disabled={busy || conflict}
              onClick={() => onChange({ ...draft, review_status: "needs_review" })}>Mark unconfirmed</button>
          )}
          {dirty || conflict ? (
            <button className="text-button" type="button" disabled={busy} onClick={onReset}>Reset edits</button>
          ) : null}
          {saved && !dirty ? <span className="supporting" role="status">Changes saved.</span> : null}
          <button type="button" className="text-button remove-change" disabled={busy || dirty || conflict}
            onClick={onRemove}>Remove change</button>
        </div>
      </form>
    </section>
  );
}
