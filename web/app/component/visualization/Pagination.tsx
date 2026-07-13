'use client';
/**
 * Pagination — client-side paging shared by DataTable and PivotTable.
 *
 * The full dataset arrives in one payload (see spec §4.2/§4.3), so "Next" just
 * slices the already-present rows array — no network call. Buttons are real
 * <button>s (keyboard-navigable, focus-visible ring) and correctly disabled at
 * the first/last page.
 */
// Paging state lives in the shared hook `@/hooks/usePagination`; this file is
// the presentational bar only.

interface PaginationBarProps {
  from: number;
  to: number;
  total: number;
  page: number;
  pageCount: number;
  canPrev: boolean;
  canNext: boolean;
  onPrev: () => void;
  onNext: () => void;
  /** Noun for the range label, e.g. "rows". */
  unit?: string;
}

export default function PaginationBar({
  from,
  to,
  total,
  page,
  pageCount,
  canPrev,
  canNext,
  onPrev,
  onNext,
  unit = 'rows',
}: PaginationBarProps) {
  // Don't clutter the UI when everything fits on one page.
  if (total <= to && page === 0 && pageCount <= 1) return null;

  return (
    <div className="viz-pagination">
      <span className="viz-pagination-range">
        {from}–{to} of {total} {unit}
      </span>
      <div className="viz-pagination-controls">
        <button
          type="button"
          className="viz-page-btn"
          onClick={onPrev}
          disabled={!canPrev}
          aria-label="Previous page"
        >
          ‹ Prev
        </button>
        <button
          type="button"
          className="viz-page-btn"
          onClick={onNext}
          disabled={!canNext}
          aria-label="Next page"
        >
          Next ›
        </button>
      </div>
    </div>
  );
}
