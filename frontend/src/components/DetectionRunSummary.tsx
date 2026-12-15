import type { DetectionSummary } from "../types";

const dollars = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", maximumFractionDigits: 6,
});

export function AnalysisDetails({ summary }: { summary: DetectionSummary }) {
  if (summary.accounted_cost_usd == null) return null;
  return (
    <details className="coverage-note">
      <summary>Analysis details</summary>
      <dl>
        <dt>Analysis time</dt><dd>{(summary.elapsed_ms / 1000).toFixed(1)} s</dd>
        {summary.first_implicit_result_ms != null ? (
          <><dt>First implicit change verified</dt><dd>{(summary.first_implicit_result_ms / 1000).toFixed(1)} s</dd></>
        ) : null}
        <dt>Rejected evidence citations</dt><dd>{summary.rejected_changes}</dd>
        <dt>Recovery requests</dt><dd>{summary.recovery_attempts ?? 0}</dd>
        <dt>Verified changes added by recovery</dt><dd>{summary.recovered_changes ?? 0}</dd>
        <dt>OpenRouter reported cost</dt>
        <dd>{summary.reported_cost_usd == null ? "Unavailable" : dollars.format(Number(summary.reported_cost_usd))}</dd>
        <dt>Counted toward the allowance</dt><dd>{dollars.format(Number(summary.accounted_cost_usd))}</dd>
      </dl>
    </details>
  );
}

function pageRanges(pages: number[]) {
  const ranges: [number, number][] = [];
  for (const page of pages) {
    const last = ranges.at(-1);
    if (last && last[1] + 1 === page) last[1] = page;
    else ranges.push([page, page]);
  }
  return ranges.map(([start, end]) => start === end ? String(start) : `${start}–${end}`).join(", ");
}

export function DetectionRunSummary({
  pages, note, onPage,
}: {
  pages: number[];
  note?: string | null;
  onPage: (page: number) => void;
}) {
  return (
    <aside className="coverage-note" aria-label="Pages to review">
      <div>
        <p className="coverage-title">Some pages need review</p>
        {note ? <p className="supporting">{note}</p> : null}
        {pages.length > 0 ? (
          <details className="coverage-pages">
            <summary>Show affected pages</summary>
            <p>PDF pages {pageRanges(pages)}</p>
          </details>
        ) : null}
      </div>
      {pages.length > 0 ? (
        <button type="button" className="text-button" onClick={() => onPage(pages[0])}>Open first page</button>
      ) : null}
    </aside>
  );
}
