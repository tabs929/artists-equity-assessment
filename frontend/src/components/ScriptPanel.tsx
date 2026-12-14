import { useEffect, useMemo, useRef } from "react";
import type { SourceBlock, SourceSpan } from "../types";

type Props = {
  blocks: SourceBlock[];
  page: number | null;
  target: { blockId: string } | null;
  spans: SourceSpan[];
  onPageChange: (page: number) => void;
};

function HighlightedPassage({ block, spans }: { block: SourceBlock; spans: SourceSpan[] }) {
  const matching = spans.filter((span) => span.block_id === block.block_id);
  if (!matching.length) return block.original_text;

  const characters = Array.from(block.original_text);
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

export function ScriptPanel({ blocks, page, target, spans, onPageChange }: Props) {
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
  const targetRef = useRef<HTMLParagraphElement>(null);
  const paperRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (targetRef.current) targetRef.current.scrollIntoView({ block: "nearest" });
    else if (paperRef.current) paperRef.current.scrollTop = 0;
  }, [target, currentPage]);

  return (
    <section className="panel script-panel" aria-labelledby="script-title">
      <div className="panel-heading">
        <h2 id="script-title">Extracted script</h2>
        {currentIndex >= 0 ? (
          <div className="page-controls">
            <button
              type="button"
              aria-label="Previous PDF page"
              disabled={currentIndex === 0}
              onClick={() => onPageChange(pages[currentIndex - 1])}
            >‹</button>
            <select aria-label="PDF page" value={currentPage} onChange={(event) => onPageChange(Number(event.target.value))}>
              {pages.map((number) => <option key={number} value={number}>Page {number}</option>)}
            </select>
            <button
              type="button"
              aria-label="Next PDF page"
              disabled={currentIndex === pages.length - 1}
              onClick={() => onPageChange(pages[currentIndex + 1])}
            >›</button>
          </div>
        ) : null}
      </div>
      {currentIndex >= 0 ? (
        <div className="script-paper" ref={paperRef} aria-label={`Script page ${currentPage}`}>
          {pageGroups.get(currentPage)?.map((block) => (
            <p
              key={block.block_id}
              ref={block.block_id === target?.blockId ? targetRef : undefined}
              className={block.block_id === target?.blockId ? "target-block" : undefined}
            >
              <HighlightedPassage block={block} spans={spans} />
            </p>
          ))}
        </div>
      ) : (
        <p className="empty panel-body">This job has no extracted script text.</p>
      )}
    </section>
  );
}
