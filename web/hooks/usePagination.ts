'use client';
/**
 * usePagination — client-side paging over an in-memory array.
 *
 * The full dataset arrives in one payload, so paging just slices the array
 * (no network call). Shared by the DataTable and PivotTable visualizations.
 */
import { useEffect, useMemo, useState } from 'react';

export function usePagination<T>(items: T[], pageSize = 10,
  resetKey?: unknown,) {
  const size = Math.max(1, pageSize);
  const pageCount = Math.max(1, Math.ceil(items.length / size));
  const [page, setPage] = useState(0); // 0-indexed

  // Jump back to the first page whenever `resetKey` changes. Callers pass a
  // value describing the current sort/filter; without this, re-sorting a table
  // leaves you on page 12 of a completely different ordering, which reads as
  // the control having done nothing.
  useEffect(() => {
    setPage(0);
  }, [resetKey]);

  // Guard: if the data shrinks below the current page, clamp.
  const safePage = Math.min(page, pageCount - 1);

  const pageItems = useMemo(
    () => items.slice(safePage * size, safePage * size + size),
    [items, safePage, size],
  );

  const from = items.length === 0 ? 0 : safePage * size + 1;
  const to = Math.min(items.length, safePage * size + size);

  return {
    page: safePage,
    pageCount,
    pageItems,
    from,
    to,
    total: items.length,
    canPrev: safePage > 0,
    canNext: safePage < pageCount - 1,
    // Step from the *clamped* page, not the raw state. If the dataset shrank
    // (clamping safePage below the stored page) and later grew back, stepping
    // from raw `page` would jump to a stale position; safePage is what the user
    // is actually viewing.
    prev: () => setPage(Math.max(0, safePage - 1)),
    next: () => setPage(Math.min(pageCount - 1, safePage + 1)),
  };
}
