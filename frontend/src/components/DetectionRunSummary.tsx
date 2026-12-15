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
        <p className="coverage-title">{pages.length ? "Some pages need review" : "Review may be incomplete"}</p>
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
