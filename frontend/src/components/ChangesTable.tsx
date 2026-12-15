import { useState } from "react";
import { reviewAnchor, type CameraChange, type SourceBlock } from "../types";

type Props = {
  rows: CameraChange[];
  blockById: ReadonlyMap<string, SourceBlock>;
  selectedId: string | null;
  disabled: boolean;
  removed: boolean;
  onSelect: (row: CameraChange) => void;
  onRemove: (rowId: string) => void;
  onUndo: () => void;
};

export function ChangesTable({
  rows, blockById, selectedId, disabled, removed, onSelect, onRemove, onUndo,
}: Props) {
  const [needsReview, setNeedsReview] = useState(false);
  const pending = rows.filter((row) => row.review_status === "needs_review");
  const visible = needsReview ? pending : rows;
  return (
    <section className="panel changes-panel" aria-labelledby="changes-title">
      <div className="panel-heading">
        <div className="pane-title">
          <h2 id="changes-title">Camera changes</h2>
          <span className="supporting">{rows.length} {rows.length === 1 ? "change" : "changes"}</span>
        </div>
        <label className="review-filter">
          <input type="checkbox" checked={needsReview} onChange={(event) => setNeedsReview(event.target.checked)} />
          Needs review only
        </label>
      </div>
      {removed ? (
        <div className="table-notice">
          <span role="status">Change removed.</span>
          <button type="button" className="text-button" disabled={disabled} onClick={onUndo}>Undo removal</button>
        </div>
      ) : null}
      {visible.length ? (
        <div className="table-scroll" role="region" aria-label="Camera changes table" tabIndex={0}>
          <table aria-labelledby="changes-title">
            <thead>
              <tr>
                <th scope="col">Page</th>
                <th scope="col">Camera change</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((row, index) => {
                const anchor = reviewAnchor(row);
                const page = anchor ? blockById.get(anchor.block_id)?.page : undefined;
                return (
                  <tr key={row.row_id} data-selected={row.row_id === selectedId}>
                    <td>{page ?? "—"}</td>
                    <td>
                      <button
                        className="change-link"
                        aria-label={`Review change ${index + 1}: ${row.description}`}
                        aria-pressed={row.row_id === selectedId}
                        disabled={disabled}
                        onClick={() => onSelect(row)}
                      >
                        {row.description}
                      </button>
                    </td>
                    <td>
                      <div className="change-row-tools">
                        <span className="review-status" data-status={row.review_status}>
                          {row.review_status === "confirmed" ? "Confirmed" : "Needs review"}
                        </span>
                        <button type="button" className="text-button remove-change" disabled={disabled}
                          aria-label={`Remove change ${index + 1}: ${row.description}`}
                          onClick={() => onRemove(row.row_id)}>Remove</button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty panel-body">{needsReview ? "No changes waiting for review." : "No camera changes yet. Add one beside a line in the script."}</p>
      )}
    </section>
  );
}
