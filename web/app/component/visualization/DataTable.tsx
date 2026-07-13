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

export default function DataTable({ data, options }: VizComponentProps<DataTableData>) {
  // ── Validate shape ───────────────────────────────────────────────────────
  const valid =
    data && Array.isArray(data.columns) && Array.isArray(data.rows) && data.columns.length > 0;
  const [sort, setSort] = useState<{ key: string; dir: SortDir } | null>(null);

  // Hooks must run unconditionally, so sort/paginate even before the guards
  // below decide to render an error/empty state.
  const columns: TableColumn[] = valid ? data.columns : [];
  const rows = valid ? data.rows : [];

  const sortedRows = useMemo(() => {
    if (!sort) return rows;
    const copy = [...rows];
    copy.sort((a, b) => {
      const av = a[sort.key];
      const bv = b[sort.key];
      // Numeric compare when both look numeric, else string compare.
      const an = typeof av === 'number' ? av : Number(av);
      const bn = typeof bv === 'number' ? bv : Number(bv);
      let cmp: number;
      if (!Number.isNaN(an) && !Number.isNaN(bn)) cmp = an - bn;
      else cmp = String(av ?? '').localeCompare(String(bv ?? ''));
      return sort.dir === 'asc' ? cmp : -cmp;
    });
    return copy;
  }, [rows, sort]);

  const pager = usePagination(sortedRows, options?.pageSize ?? 10);

  if (!valid) return <VizError message="Table columns/rows are missing or malformed" />;
  if (rows.length === 0) return <VizEmpty message="No rows to display" />;

  const sortable = options?.sortable === true;
  const toggleSort = (key: string) =>
    setSort((s) =>
      s?.key === key ? { key, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: 'asc' },
    );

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
                const isSorted = sort?.key === col.key;
                return (
                  <th
                    key={col.key}
                    scope="col"
                    className={alignClass}
                    aria-sort={isSorted ? (sort!.dir === 'asc' ? 'ascending' : 'descending') : undefined}
                    onClick={sortable ? () => toggleSort(col.key) : undefined}
                  >
                    {col.label}
                    {sortable && isSorted ? (
                      <span className="viz-sort-caret" aria-hidden="true">
                        {sort!.dir === 'asc' ? '▲' : '▼'}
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
