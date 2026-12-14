import type { CameraChange, Category, SourceBlock } from "../types";

export const categoryLabels: Record<Category, string> = {
  scene_heading: "Scene heading",
  transition: "Transition",
  location_shift: "Location shift",
  time_shift: "Time shift",
  subject_change: "Subject change",
  focus_change: "Focus change",
  other: "Other",
};

type Props = {
  rows: CameraChange[];
  blockById: ReadonlyMap<string, SourceBlock>;
  selectedId: string | null;
  disabled: boolean;
  onSelect: (row: CameraChange) => void;
};

export function ChangesTable({ rows, blockById, selectedId, disabled, onSelect }: Props) {
  return (
    <section className="panel changes-panel" aria-labelledby="changes-title">
      <div className="panel-heading">
        <h2 id="changes-title">Camera changes</h2>
        <span className="supporting">{rows.length} {rows.length === 1 ? "change" : "changes"}</span>
      </div>
      {rows.length ? (
        <div className="table-scroll" role="region" aria-label="Camera changes table" tabIndex={0}>
          <table aria-labelledby="changes-title">
            <thead>
              <tr>
                <th scope="col">Page</th>
                <th scope="col">Scene</th>
                <th scope="col">Type</th>
                <th scope="col">Description</th>
                <th scope="col">Excerpt</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => {
                const pages = [...new Set(row.original_spans.flatMap((span) => {
                  const page = blockById.get(span.block_id)?.page;
                  return page === undefined ? [] : [page];
                }))];
                return (
                  <tr key={row.row_id} data-selected={row.row_id === selectedId}>
                    <td>{pages.join(", ") || "—"}</td>
                    <td>{row.scene_label ?? row.scene_heading ?? "—"}</td>
                    <td>{categoryLabels[row.category]}</td>
                    <td>
                      <button
                        className="change-link"
                        aria-label={`Review change ${index + 1}: ${row.description}`}
                        aria-pressed={row.row_id === selectedId}
                        disabled={disabled && row.row_id !== selectedId}
                        onClick={() => onSelect(row)}
                      >
                        {row.description}
                      </button>
                    </td>
                    <td><span className="cell-excerpt">{row.reviewed_excerpt ?? row.original_excerpt ?? "—"}</span></td>
                    <td><span className="review-status">{row.review_status === "confirmed" ? "Confirmed" : "Needs review"}</span></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty panel-body">No camera changes to review for this upload.</p>
      )}
    </section>
  );
}
