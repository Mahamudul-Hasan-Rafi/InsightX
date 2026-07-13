'use client';
/**
 * PivotTable — a matrix table: a row-dimension column on the left, pivoted
 * measure columns across the top, optional column totals + grand total in a
 * footer. Same paging contract as DataTable (10 rows/page over data.rows).
 *
 * The first column (row header) is sticky so labels stay visible while the
 * measure columns scroll horizontally in narrow chat bubbles.
 */
import type { PivotTableData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { formatValue } from './format';
import { VizEmpty, VizError } from './VizStates';
import PaginationBar from './Pagination';
import { usePagination } from '@/hooks/usePagination';

export default function PivotTable({ data, options }: VizComponentProps<PivotTableData>) {
  const valid =
    data && Array.isArray(data.columns) && Array.isArray(data.rows) && data.columns.length > 0;

  // Always run the pager hook (unconditional) to keep hook order stable.
  const rows = valid ? data.rows : [];
  const pager = usePagination(rows, options?.pageSize ?? 10);

  if (!valid) return <VizError message="Pivot columns/rows are missing or malformed" />;
  if (rows.length === 0) return <VizEmpty message="No rows to display" />;

  const fmt = options?.valueFormat; // shared number format for all cells

  return (
    <div>
      <div className="viz-table-scroll">
        <table className="viz-table">
          <thead>
            <tr>
              <th scope="col" className="viz-pivot-rowhead">
                {data.rowLabel || ''}
              </th>
              {data.columns.map((col, i) => (
                <th key={i} scope="col" className="viz-th--right">
                  {col}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {pager.pageItems.map((row, ri) => (
              <tr key={ri}>
                <th scope="row" className="viz-pivot-rowhead">
                  {row.label}
                </th>
                {data.columns.map((_, ci) => (
                  <td key={ci} className="viz-td--right">
                    {formatValue(row.values?.[ci], fmt)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>

          {/* Column totals footer — only when the payload supplies them. */}
          {Array.isArray(data.columnTotals) && data.columnTotals.length > 0 ? (
            <tfoot>
              <tr>
                <td>Total</td>
                {data.columns.map((_, ci) => (
                  <td key={ci} className="viz-td--right">
                    {formatValue(data.columnTotals?.[ci], fmt)}
                  </td>
                ))}
              </tr>
            </tfoot>
          ) : null}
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
