import { useEffect, useMemo, useRef } from "react";
import type { SourceBlock, SourceSpan } from "../types";

type PendingChange = {
  blockId: string;
  description: string;
  error: string;
  busy: boolean;
  onChange: (description: string) => void;
  onSave: () => void;
  onCancel: () => void;
};

export type PassageEdit =
  | { kind: "correction"; block: SourceBlock; text: string }
  | { kind: "anchor"; block: SourceBlock };

type Props = {
  blocks: SourceBlock[];
  page: number | null;
  target: { blockId: string } | null;
  spans: SourceSpan[];
  onPageChange: (page: number) => void;
  onAdd: (block: SourceBlock) => void;
  addDisabled: boolean;
  changeAdded: boolean;
  pendingChange: PendingChange | null;
  passageEdit: PassageEdit | null;
  passageError: string;
  passageBusy: boolean;
  passageConflict: boolean;
  canAnchor: boolean;
  onEditPassage: (block: SourceBlock, kind: PassageEdit["kind"]) => void;
  onCorrectionText: (text: string) => void;
  onSaveCorrection: (text: string | null) => void;
  onSaveAnchor: (start: number, end: number) => void;
  onCancelPassage: () => void;
};

function HighlightedPassage({ block, spans }: { block: SourceBlock; spans: SourceSpan[] }) {
  const text = block.corrected_text ?? block.original_text;
  const matching = spans.filter((span) => span.block_id === block.block_id && (
    span.text_revision === block.revision || (span.text_revision === 0 && block.corrected_text === null)
  ));
  if (!matching.length) return text;

  const characters = Array.from(text);
  const ranges = matching.sort((left, right) => left.start - right.start);
  const pieces = [];
  let position = 0;

  for (const range of ranges) {
    const start = Math.max(position, range.start);
    if (range.end <= start || start >= characters.length) continue;
    pieces.push(characters.slice(position, start).join(""));
    pieces.push(<mark key={start}>{characters.slice(start, range.end).join("")}</mark>);
    position = range.end;
  }

  pieces.push(characters.slice(position).join(""));
  return pieces;
}

function revealInPaper(paper: HTMLElement, evidence: HTMLElement) {
  const viewportTop = paper.getBoundingClientRect().top + paper.clientTop;
  const bounds = evidence.getBoundingClientRect();
  const top = bounds.top - viewportTop;
  const bottom = bounds.bottom - viewportTop;
  if (top < 0 || bounds.height > paper.clientHeight) paper.scrollTop += top;
  else if (bottom > paper.clientHeight) paper.scrollTop += bottom - paper.clientHeight;
}

export function ScriptPanel({
  blocks, page, target, spans, onPageChange, onAdd, addDisabled, changeAdded, pendingChange,
  passageEdit, passageError, passageBusy, passageConflict, canAnchor, onEditPassage,
  onCorrectionText, onSaveCorrection, onSaveAnchor, onCancelPassage,
}: Props) {
  const pageGroups = useMemo(() => {
    const groups = new Map<number, SourceBlock[]>();
    for (const block of blocks) {
      const group = groups.get(block.page);
      if (group) group.push(block);
      else groups.set(block.page, [block]);
    }
    return groups;
  }, [blocks]);
  const pages = [...pageGroups.keys()];
  const currentPage = page !== null && pageGroups.has(page) ? page : pages[0];
  const currentIndex = pages.indexOf(currentPage);
  const targetRef = useRef<HTMLDivElement>(null);
  const paperRef = useRef<HTMLDivElement>(null);
  const editingKind = pendingChange ? "add" : passageEdit ? "passage" : null;
  const previousEdit = useRef<typeof editingKind>(null);
  const editing = editingKind !== null;
  const anchorInput = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const finishedEdit = previousEdit.current;
    previousEdit.current = editingKind;
    const paper = paperRef.current;
    if (editingKind || !paper) return;
    const block = targetRef.current;
    if (!block) {
      paper.scrollTop = 0;
      return;
    }

    const trigger = finishedEdit ? block.querySelector<HTMLElement>(
      finishedEdit === "add" ? ".add-camera-change" : ".passage-actions > summary",
    ) : null;
    trigger?.focus({ preventScroll: true });
    revealInPaper(paper, trigger ?? block.querySelector("mark") ?? block);
  }, [target, currentPage, editingKind]);

  return (
    <section className="panel script-panel" id="screenplay-pane" tabIndex={-1} aria-labelledby="script-title">
      <div className="panel-heading">
        <h2 id="script-title">Screenplay</h2>
        {currentIndex >= 0 ? (
          <div className="page-controls">
            <button
              type="button"
              aria-label="Previous PDF page"
              disabled={editing || currentIndex === 0}
              onClick={() => onPageChange(pages[currentIndex - 1])}
            >‹</button>
            <select aria-label="PDF page" disabled={editing} value={currentPage} onChange={(event) => onPageChange(Number(event.target.value))}>
              {pages.map((number) => <option key={number} value={number}>Page {number}</option>)}
            </select>
            <button
              type="button"
              aria-label="Next PDF page"
              disabled={editing || currentIndex === pages.length - 1}
              onClick={() => onPageChange(pages[currentIndex + 1])}
            >›</button>
          </div>
        ) : null}
      </div>
      {changeAdded ? <p className="script-notice" role="status">Camera change added.</p> : null}
      {currentIndex >= 0 ? (
        <div className="script-paper" ref={paperRef} role="region" tabIndex={0} aria-label={`Script page ${currentPage}`}>
          <div className="script-page">
            {pageGroups.get(currentPage)?.map((block) => (
              <div
                key={block.block_id}
                ref={block.block_id === target?.blockId ? targetRef : undefined}
                className={block.block_id === target?.blockId ? "script-block target-block" : "script-block"}
              >
                <p><HighlightedPassage block={block} spans={spans} /></p>
                {block.corrected_text != null ? (
                  <details className="original-passage">
                    <summary>Original text</summary>
                    <p>{block.original_text}</p>
                  </details>
                ) : null}
                {passageEdit?.block.block_id === block.block_id ? (
                  <form className="editor-form inline-change"
                    aria-label={passageEdit.kind === "correction" ? "Correct script passage" : "Move change to passage"}
                    onSubmit={(event) => {
                      event.preventDefault();
                      if (passageBusy || passageConflict) return;
                      if (passageEdit.kind === "correction") {
                        onSaveCorrection(passageEdit.text);
                      } else if (anchorInput.current) {
                        const { value, selectionStart, selectionEnd } = anchorInput.current;
                        const hasSelection = selectionStart !== selectionEnd;
                        const start = hasSelection ? Array.from(value.slice(0, selectionStart)).length : 0;
                        const end = hasSelection ? Array.from(value.slice(0, selectionEnd)).length : Array.from(value).length;
                        onSaveAnchor(start, end);
                      }
                    }}>
                    {passageEdit.kind === "correction" ? (
                      <label>Corrected script text
                        <textarea autoFocus rows={4} maxLength={16000} value={passageEdit.text}
                          disabled={passageBusy} onChange={(event) => onCorrectionText(event.target.value)} />
                      </label>
                    ) : (
                      <label>Evidence text
                        <textarea ref={anchorInput} rows={4} autoFocus readOnly
                          value={block.corrected_text ?? block.original_text} aria-describedby="anchor-instructions" />
                        <span className="supporting" id="anchor-instructions">Select the exact words, or leave the text unselected to use the whole passage.</span>
                      </label>
                    )}
                    {passageError ? <p className="inline-change-error" role="alert">{passageError}</p> : null}
                    <div className="actions">
                      <button className="button button--primary" disabled={passageBusy || passageConflict}>
                        {passageBusy ? "Saving…" : passageEdit.kind === "correction" ? "Save correction" : "Save new evidence"}
                      </button>
                      {passageEdit.kind === "correction" && block.corrected_text !== null ? (
                        <button type="button" className="text-button" disabled={passageBusy || passageConflict}
                          onClick={() => onSaveCorrection(null)}>Restore original text</button>
                      ) : null}
                      <button type="button" className="button button--secondary" disabled={passageBusy}
                        onClick={onCancelPassage}>Cancel</button>
                    </div>
                  </form>
                ) : pendingChange?.blockId === block.block_id ? (
                  <form className="editor-form inline-change" aria-label="Add camera change" onSubmit={(event) => {
                    event.preventDefault();
                    if (pendingChange.description.trim() && !pendingChange.busy) pendingChange.onSave();
                  }}>
                    <label>
                      What should the camera do?
                      <textarea required autoFocus rows={2} maxLength={4000} disabled={pendingChange.busy}
                        placeholder="Cut to the person entering the room"
                        value={pendingChange.description}
                        onChange={(event) => pendingChange.onChange(event.target.value)} />
                    </label>
                    {pendingChange.error ? <p className="inline-change-error" role="alert">{pendingChange.error}</p> : null}
                    <div className="actions">
                      <button className="button button--primary"
                        disabled={pendingChange.busy || !pendingChange.description.trim()}>
                        {pendingChange.busy ? "Adding…" : "Add change"}
                      </button>
                      <button type="button" className="button button--secondary" onClick={pendingChange.onCancel}
                        disabled={pendingChange.busy}>Cancel</button>
                    </div>
                  </form>
                ) : (
                  <div className="passage-toolbar">
                    <button type="button" className="text-button add-camera-change" disabled={addDisabled}
                      aria-label={`Add camera change here, page ${block.page}: ${block.original_text.trim().slice(0, 72)}`}
                      onClick={() => onAdd(block)}>Add camera change here</button>
                    <details className="passage-actions" name="screenplay-passage-actions">
                      <summary aria-label={`More passage actions, page ${block.page}: ${block.original_text.trim().slice(0, 72)}`}>
                        More
                      </summary>
                      <div className="passage-action-list">
                        <button type="button" className="text-button" disabled={addDisabled}
                          aria-label={`Correct passage, page ${block.page}: ${block.original_text.trim().slice(0, 72)}`}
                          onClick={() => onEditPassage(block, "correction")}>Correct text</button>
                        {canAnchor ? (
                          <button type="button" className="text-button" disabled={addDisabled}
                            aria-label={`Move selected change here, page ${block.page}: ${block.original_text.trim().slice(0, 72)}`}
                            onClick={() => onEditPassage(block, "anchor")}>Move change here</button>
                        ) : null}
                      </div>
                    </details>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      ) : (
        <p className="empty panel-body">This job has no extracted script text.</p>
      )}
    </section>
  );
}
