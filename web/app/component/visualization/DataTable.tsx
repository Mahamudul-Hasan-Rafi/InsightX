'use client';
/**
 * DataTable — a plain, dependency-light HTML table with client-side paging and
 * optional column sorting. Proper <table> semantics: <th scope="col"> headers,
 * right-aligned numerics, horizontal scroll on overflow (never blows out the
 * chat bubble width).
 *
 * Renders 10 rows/page by default (spec §4.2). Sorting is opt-in via
 * options.sortable and stays lightweight — no table library needed.
 */
import { useMemo, useState } from 'react';
import type { DataTableData, TableColumn, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { formatValue } from './format';
import { VizEmpty, VizError } from './VizStates';
import PaginationBar from './Pagination';
import { usePagination } from '@/hooks/usePagination';

type SortDir = 'asc' | 'desc';

/** One column in the active sort chain. Array ORDER is the sort priority. */
interface SortKey {
  key: string;
  dir: SortDir;
}

export default function DataTable({ data, options }: VizComponentProps<DataTableData>) {
  // ── Validate shape ───────────────────────────────────────────────────────
  const valid =
    data && Array.isArray(data.columns) && Array.isArray(data.rows) && data.columns.length > 0;
  // Ordered sort chain: sort[0] is the primary key, sort[1] breaks its ties,
  // and so on — the order the user clicked the columns in, which is exactly
  // what "sort by A, then B" means.
  const [sort, setSort] = useState<SortKey[]>([]);

  // Hooks must run unconditionally, so sort/paginate even before the guards
  // below decide to render an error/empty state.
  const columns: TableColumn[] = valid ? data.columns : [];
  const rows = valid ? data.rows : [];

  const sortedRows = useMemo(() => {
    if (sort.length === 0) return rows;
    const copy = [...rows];
    copy.sort((a, b) => {
      // Compare on each sort column in priority order; the first column that
      // distinguishes the two rows decides. Only if it ties do we consult the
      // next one — that tie-breaking chain IS multi-column sorting.
      for (const s of sort) {
        const av = a[s.key];
        const bv = b[s.key];

        // NULL/undefined always sort last, in BOTH directions. Flipping to
        // descending should reorder the real values, not float the blanks to
        // the top — a table of empty cells is never what the user wanted.
        const aNull = av === null || av === undefined || av === '';
        const bNull = bv === null || bv === undefined || bv === '';
        if (aNull || bNull) {
          if (aNull && bNull) continue;
          return aNull ? 1 : -1;
        }

        // Numeric compare when both sides look numeric, else locale string
        // compare. `numeric: true` so "item 2" precedes "item 10".
        const an = typeof av === 'number' ? av : Number(av);
        const bn = typeof bv === 'number' ? bv : Number(bv);
        let cmp: number;
        if (!Number.isNaN(an) && !Number.isNaN(bn)) cmp = an - bn;
        else cmp = String(av).localeCompare(String(bv), undefined, { numeric: true });

        if (cmp !== 0) return s.dir === 'asc' ? cmp : -cmp;
      }
      return 0;
    });
    return copy;
  }, [rows, sort]);

  // Re-sorting returns you to page 1 — see usePagination's `resetKey`.
  const pager = usePagination(
    sortedRows,
    options?.pageSize ?? 10,
    sort.map((s) => `${s.key}:${s.dir}`).join(','),
  );

  if (!valid) return <VizError message="Table columns/rows are missing or malformed" />;
  if (rows.length === 0) return <VizEmpty message="No rows to display" />;

  // Sorting a result grid is expected behaviour, so it is ON unless a caller
  // explicitly opts out. (It was previously opt-in and therefore off
  // everywhere, which is why result tables were not sortable at all.)
  const sortable = options?.sortable !== false;

  /**
   * Plain click  -> sort by this column ALONE, cycling asc -> desc -> off.
   * Shift/Ctrl/Cmd+click -> add this column to the existing chain (or cycle it
   *                         in place), preserving click order as priority.
   *
   * This split is the convention in Excel, Airtable and every data grid users
   * arrive with: the common case (re-sort by one column) stays a single click,
   * and multi-key sorting is available without a mode switch or a settings
   * panel. Cycling to "off" on the third click means a column can be removed
   * from the chain without a separate clear control.
   */
  const toggleSort = (key: string, additive: boolean) =>
    setSort((prev) => {
      const existing = prev.find((s) => s.key === key);

      if (!additive) {
        if (!existing) return [{ key, dir: 'asc' }];
        if (existing.dir === 'asc') return [{ key, dir: 'desc' }];
        return [];                       // third click clears
      }

      if (!existing) return [...prev, { key, dir: 'asc' }];
      if (existing.dir === 'asc') {
        return prev.map((s) => (s.key === key ? { ...s, dir: 'desc' } : s));
      }
      return prev.filter((s) => s.key !== key);   // drop from the chain
    });

  return (
    <div>
      <div className="viz-table-scroll">
        <table className={`viz-table${sortable ? ' viz-table--sortable' : ''}`}>
          <thead>
            <tr>
              {columns.map((col) => {
                const alignClass =
                  col.align === 'right'
                    ? ' viz-th--right'
                    : col.align === 'center'
                      ? ' viz-th--center'
                      : '';
                const rank = sort.findIndex((x) => x.key === col.key);
                const active = rank >= 0;
                const dir = active ? sort[rank].dir : undefined;
                return (
                  <th
                    key={col.key}
                    scope="col"
                    className={alignClass}
                    aria-sort={active ? (dir === 'asc' ? 'ascending' : 'descending') : 'none'}
                    title={
                      sortable
                        ? 'Click to sort · Shift+click to add this column to the sort'
                        : undefined
                    }
                    onClick={
                      sortable
                        ? (e) => toggleSort(col.key, e.shiftKey || e.ctrlKey || e.metaKey)
                        : undefined
                    }
                  >
                    {col.label}
                    {sortable && active ? (
                      <span className="viz-sort-caret" aria-hidden="true">
                        {dir === 'asc' ? '▲' : '▼'}
                        {/* Priority number, shown only when more than one
                            column is active — with a single key the badge
                            would be noise. */}
                        {sort.length > 1 ? (
                          <sup style={{ marginLeft: 1, fontSize: '0.7em' }}>{rank + 1}</sup>
                        ) : null}
                      </span>
                    ) : null}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {pager.pageItems.map((row, ri) => (
              <tr key={ri}>
                {columns.map((col) => {
                  const alignClass =
                    col.align === 'right'
                      ? ' viz-td--right'
                      : col.align === 'center'
                        ? ' viz-td--center'
                        : '';
                  // Text columns render raw; numeric columns go through formatValue.
                  const raw = row[col.key];
                  const cell =
                    col.format && col.format !== 'text'
                      ? formatValue(raw, col.format)
                      : raw == null
                        ? '—'
                        : String(raw);
                  return (
                    <td key={col.key} className={alignClass}>
                      {cell}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <PaginationBar
        from={pager.from}
        to={pager.to}
        total={pager.total}
        page={pager.page}
        pageCount={pager.pageCount}
        canPrev={pager.canPrev}
        canNext={pager.canNext}
        onPrev={pager.prev}
        onNext={pager.next}
      />
    </div>
  );
}
