import { useState } from "react";
import { reviewAnchor, type CameraChange, type ReviewStatus, type SourceBlock } from "../types";

type Props = {
  rows: CameraChange[];
  blockById: ReadonlyMap<string, SourceBlock>;
  selectedId: string | null;
  disabled: boolean;
  removed: boolean;
  onSelect: (row: CameraChange) => void;
  onUndo: () => void;
};

export function ChangesTable({
  rows, blockById, selectedId, disabled, removed, onSelect, onUndo,
}: Props) {
  const [filter, setFilter] = useState<"all" | ReviewStatus>("all");
  const visible = filter === "all" ? rows : rows.filter((row) => row.review_status === filter);
  return (
    <section className="panel changes-panel" aria-labelledby="changes-title">
      <div className="panel-heading">
        <div className="pane-title">
          <h2 id="changes-title">Camera changes</h2>
          {filter !== "all" ? <span className="supporting">{visible.length} of {rows.length}</span> : null}
        </div>
        <select className="review-filter" aria-label="Filter camera changes" value={filter}
          onChange={(event) => setFilter(event.target.value as "all" | ReviewStatus)}>
          <option value="all">All changes</option>
          <option value="needs_review">Unconfirmed</option>
          <option value="confirmed">Confirmed</option>
        </select>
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
              </tr>
            </thead>
            <tbody>
              {visible.map((row, index) => {
                const anchor = reviewAnchor(row);
                const page = anchor ? blockById.get(anchor.block_id)?.page : undefined;
                return (
                  <tr key={row.row_id} data-selected={row.row_id === selectedId}>
                    <td><span className="change-page">{page ?? "—"}</span></td>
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
                      {row.review_status === "confirmed" ? (
                        <span className="confirmed-change"><span aria-hidden="true">✓</span> Confirmed</span>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty panel-body">{filter === "all" ? "No camera changes yet. Add one beside a line in the screenplay."
          : filter === "confirmed" ? "No confirmed changes yet." : "All changes have been confirmed."}</p>
      )}
    </section>
  );
}
