"use client";

/*
 * LookupDataGrid — a TOAD-like data grid over ONE declared lookup table, with
 * per-row annotation (migration 0026). Used in two places with the same
 * behaviour: the Code Annotations tab (clicking a declared table's card) and the
 * schema browser's "Data" sub-tab (shown only for declared tables).
 *
 * WHAT IT SHOWS
 *   Server-paged rows (first / prev / next), click-a-header sorting, one
 *   column "contains" filter, a row-number gutter and key columns marked with
 *   a key icon. Annotated rows carry an accent bar and a note icon. An
 *   "Annotated rows" toggle swaps the grid for the list of stored annotations,
 *   stale ones first (rows no longer found in the database on the last index).
 *
 * GOVERNANCE is applied by the backend for THIS viewer: restricted columns
 * are not read at all (named in a "hidden" note), confidential / PII values
 * arrive as ••• and are marked so nobody mistakes them for data.
 *
 * Search follows the codebase convention: the debounced filter text is part
 * of the SWR key, so a slow response for an older prefix can never overwrite
 * the current one, and keepPreviousData stops the grid blanking per page.
 */

import { useEffect, useState } from "react";
import useSWR from "swr";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import { useAuth } from "@/app/component/auth/AuthProvider";
import RowAnnotationGenerateModal from "@/app/component/datasource/RowAnnotationGenerateModal";
import RowAnnotationModal from "@/app/component/datasource/RowAnnotationModal";
import { codeLookupRowAnnotations, getCodeLookupData } from "@/config/url.config";
import type {
  CodeLookupSource,
  CodeRowAnnotation,
  DataPageResult,
  DataRow,
} from "@/lib/types/interface/features/codeDomain.interface";
import { get } from "@/lib/utils/fetch.utils";
import { hasRole } from "@/lib/utils/roles.utils";

const PAGE_SIZES = [25, 50, 100, 200];
const FILTER_DEBOUNCE_MS = 300;

interface Props {
  datasourceId: string;
  schema: string;
  source: CodeLookupSource;
  canEdit: boolean;
  /** Called after an annotation changed, so parent counts/badges refresh. */
  onChanged?: () => void;
}

export default function LookupDataGrid({ datasourceId, schema, source, canEdit, onChanged }: Props) {
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(50);
  const [sort, setSort] = useState<string | null>(null);
  const [order, setOrder] = useState<"asc" | "desc">("asc");
  const [filterColumn, setFilterColumn] = useState("");
  const [filterInput, setFilterInput] = useState("");
  const [filterText, setFilterText] = useState("");
  const [applyFilters, setApplyFilters] = useState(true);
  const [showAnnotated, setShowAnnotated] = useState(false);
  // The row whose editor is open, by key hash (stable across re-fetches).
  const [editing, setEditing] = useState<DataRow | null>(null);
  // "Generate with AI" (2026-10-27): drafts for every row, reviewed in a modal.
  // Same role as the column-level generator; saving also needs edit.
  const { user } = useAuth();
  const canGenerate = hasRole(user.roles, "feat:annotation:generate");
  const [generating, setGenerating] = useState(false);

  useEffect(() => {
    const t = setTimeout(() => {
      setFilterText(filterInput.trim());
      setOffset(0);
    }, FILTER_DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [filterInput]);

  const dataKey = getCodeLookupData(datasourceId, schema, source.table_name, {
    offset,
    limit,
    sort,
    order,
    filterColumn: filterColumn || null,
    filterText: filterText || null,
    applyFilters,
  });
  const { data, error, isLoading, mutate } = useSWR<DataPageResult>(dataKey, get, {
    keepPreviousData: true,
    revalidateOnFocus: false,
  });

  const rowsKey = codeLookupRowAnnotations(datasourceId, source.id);
  const { data: annotations, mutate: mutateAnnotations } = useSWR<CodeRowAnnotation[]>(
    showAnnotated ? rowsKey : null,
    get,
  );

  // The total is reported on the first page only; keep it while paging.
  // Adjusted DURING render when a new page arrives (React's "storing
  // information from previous renders" pattern), not in an effect.
  const [total, setTotal] = useState<number | null>(null);
  const [seenPage, setSeenPage] = useState<DataPageResult | undefined>(undefined);
  if (data !== seenPage) {
    setSeenPage(data);
    if (data && data.offset === 0) setTotal(data.total);
  }

  function toggleSort(col: string) {
    if (sort === col) setOrder(order === "asc" ? "desc" : "asc");
    else {
      setSort(col);
      setOrder("asc");
    }
    setOffset(0);
  }

  function afterChange() {
    void mutate();
    void mutateAnnotations();
    onChanged?.();
  }

  const columns = data?.columns ?? [];
  const firstRow = data && data.rows.length ? data.offset + 1 : 0;
  const lastRow = data ? data.offset + data.rows.length : 0;

  return (
    <div>
      {/* ── Toolbar ─────────────────────────────────────────────────────── */}
      <div className="row" style={{ gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 10 }}>
        <Icon name="filter" size={14} style={{ color: "var(--text-faint)" }} />
        <select
          className="input"
          value={filterColumn}
          onChange={(e) => {
            setFilterColumn(e.target.value);
            setOffset(0);
          }}
          style={{ padding: "6px 8px", maxWidth: 200 }}
          aria-label="Filter column"
        >
          <option value="">Filter column…</option>
          {columns
            .filter((c) => !c.masked)
            .map((c) => (
              <option key={c.name} value={c.name}>
                {c.name}
              </option>
            ))}
        </select>
        <input
          className="input"
          placeholder={filterColumn ? `Contains… (in ${filterColumn})` : "Pick a column to filter"}
          value={filterInput}
          disabled={!filterColumn}
          onChange={(e) => setFilterInput(e.target.value)}
          style={{ padding: "6px 10px", flex: "1 1 180px" }}
        />
        {source.row_filters.length > 0 && (
          <label className="faint" style={{ fontSize: 12, display: "flex", gap: 4, alignItems: "center" }}>
            <input
              type="checkbox"
              checked={applyFilters}
              onChange={(e) => {
                setApplyFilters(e.target.checked);
                setOffset(0);
              }}
            />
            Declared row filters
          </label>
        )}
        <label className="faint" style={{ fontSize: 12, display: "flex", gap: 4, alignItems: "center" }}>
          <input type="checkbox" checked={showAnnotated} onChange={(e) => setShowAnnotated(e.target.checked)} />
          Annotated rows only
        </label>
        {canGenerate && canEdit && (
          <button
            className="btn btn-sm"
            onClick={() => setGenerating(true)}
            title="Suggest an annotation for every row with AI — you review before anything is saved"
          >
            <Icon name="sparkle" size={14} /> Generate with AI
          </button>
        )}
        <button className="btn btn-ghost btn-sm" onClick={() => mutate()} title="Reload rows">
          <Icon name="refresh" size={14} />
        </button>
      </div>

      {data && (
        <div className="faint" style={{ fontSize: 12, marginBottom: 8 }}>
          Row identity:{" "}
          {data.key_kind === "fingerprint" ? (
            <span title="No primary key or declared key — the whole row identifies it, so an annotation goes stale if any value changes.">
              whole-row fingerprint (no key)
            </span>
          ) : (
            <span className="mono">{data.key_columns.join(" + ")}</span>
          )}
          {data.hidden_columns.length > 0 && (
            <span style={{ marginLeft: 10 }}>
              · {data.hidden_columns.length} restricted column(s) hidden
            </span>
          )}
        </div>
      )}

      {generating && (
        <RowAnnotationGenerateModal
          datasourceId={datasourceId}
          source={source}
          applyFilters={applyFilters}
          canEdit={canEdit}
          onClose={() => setGenerating(false)}
          onSaved={afterChange}
        />
      )}

      {showAnnotated ? (
        <AnnotationList annotations={annotations} />
      ) : (
        <>
          {isLoading && !data && (
            <div className="card card-pad faint" style={{ textAlign: "center" }}>
              <Spinner size={14} /> Reading {source.table_name}…
            </div>
          )}
          {error && (
            <div className="card card-pad" style={{ color: "var(--danger)", fontSize: 13 }}>
              ⚠ Could not read the table. {error instanceof Error ? error.message : ""}
            </div>
          )}
          {data && (
            <div
              className="card"
              style={{ overflow: "auto", maxHeight: 560, borderRadius: 10, opacity: isLoading ? 0.6 : 1 }}
            >
              <table className="tbl" style={{ fontSize: 12.5, whiteSpace: "nowrap", minWidth: "100%" }}>
                <thead style={{ position: "sticky", top: 0, zIndex: 1, background: "var(--surface)" }}>
                  <tr>
                    <th style={{ width: 44, textAlign: "right" }} className="faint">
                      #
                    </th>
                    <th style={{ width: 110 }}>Note</th>
                    {columns.map((c) => (
                      <th
                        key={c.name}
                        className="mono"
                        onClick={() => toggleSort(c.name)}
                        style={{ cursor: "pointer", userSelect: "none" }}
                        title={`${c.type}${c.is_key ? " · row key" : ""}${c.masked ? " · masked for you" : ""}`}
                      >
                        {c.is_key && <Icon name="key" size={11} style={{ marginRight: 4, color: "var(--accent)" }} />}
                        {c.name}
                        {sort === c.name && (
                          <Icon name={order === "asc" ? "arrowUp" : "arrowDown"} size={11} style={{ marginLeft: 4 }} />
                        )}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.rows.length === 0 && (
                    <tr>
                      <td colSpan={columns.length + 2} className="muted" style={{ textAlign: "center", padding: 16 }}>
                        No rows match.
                      </td>
                    </tr>
                  )}
                  {data.rows.map((r, i) => {
                    const annotated = !!r.annotation;
                    const isOpen = editing?.row_key_hash === r.row_key_hash;
                    return (
                      <tr
                        key={r.row_key_hash + ":" + i}
                        // Double-click anywhere on the row opens its annotation.
                        onDoubleClick={() => setEditing(r)}
                        style={{
                          boxShadow: annotated ? "inset 3px 0 0 var(--accent)" : undefined,
                          background: isOpen ? "var(--accent-soft)" : undefined,
                          cursor: "default",
                        }}
                      >
                        <td className="faint mono" style={{ textAlign: "right" }}>
                          {data.offset + i + 1}
                        </td>
                        <td>
                          {annotated ? (
                            <button
                              className="btn btn-subtle btn-sm"
                              style={{ padding: "3px 9px", fontSize: 12 }}
                              title={r.annotation?.annotation}
                              onClick={() => setEditing(r)}
                            >
                              <Icon name="doc" size={12} /> Note
                            </button>
                          ) : (
                            canEdit && (
                              <button
                                className="btn btn-ghost btn-sm"
                                style={{ padding: "3px 9px", fontSize: 12 }}
                                title="Add an annotation to this row"
                                onClick={() => setEditing(r)}
                              >
                                <Icon name="plus" size={12} /> Annotate
                              </button>
                            )
                          )}
                        </td>
                        {r.values.map((v, j) => (
                          <td
                            key={j}
                            className="mono"
                            title={columns[j]?.masked ? "Masked: you lack clearance for this column." : undefined}
                            style={{ maxWidth: 320, overflow: "hidden", textOverflow: "ellipsis" }}
                          >
                            {v === null || v === undefined ? <span className="faint">(null)</span> : String(v)}
                          </td>
                        ))}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {editing && data && (
            <RowAnnotationModal
              key={editing.row_key_hash}
              datasourceId={datasourceId}
              sourceId={source.id}
              tableName={source.table_name}
              rowKey={editing.row_key}
              rowKeyHash={editing.row_key_hash}
              columns={columns}
              values={editing.values}
              existing={editing.annotation}
              canEdit={canEdit}
              onClose={() => setEditing(null)}
              onSaved={afterChange}
            />
          )}

          {/* ── Pager — TOAD-style status line ─────────────────────────────── */}
          {data && (
            <div className="row" style={{ gap: 8, alignItems: "center", marginTop: 10, flexWrap: "wrap" }}>
              <button className="btn btn-ghost btn-sm" disabled={offset === 0} onClick={() => setOffset(0)} title="First">
                <Icon name="chevronL" size={12} />
                <Icon name="chevronL" size={12} style={{ marginLeft: -6 }} />
              </button>
              <button
                className="btn btn-ghost btn-sm"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - limit))}
                title="Previous"
              >
                <Icon name="chevronL" size={12} />
              </button>
              <button
                className="btn btn-ghost btn-sm"
                disabled={!data.has_more}
                onClick={() => setOffset(offset + limit)}
                title="Next"
              >
                <Icon name="chevronR" size={12} />
              </button>
              <select
                className="input"
                value={limit}
                onChange={(e) => {
                  setLimit(Number(e.target.value));
                  setOffset(0);
                }}
                style={{ padding: "4px 8px", width: 90 }}
                aria-label="Rows per page"
              >
                {PAGE_SIZES.map((n) => (
                  <option key={n} value={n}>
                    {n} / page
                  </option>
                ))}
              </select>
              <span className="faint" style={{ fontSize: 12 }}>
                Rows {firstRow}–{lastRow}
                {total !== null ? ` of ${total.toLocaleString()}` : ""}
                {data.has_more ? " (more rows exist)" : ""}
              </span>
            </div>
          )}
        </>
      )}
    </div>
  );
}

/** The stored annotations of a source — stale first, so they get reviewed. */
function AnnotationList({ annotations }: { annotations: CodeRowAnnotation[] | undefined }) {
  if (!annotations) {
    return (
      <div className="card card-pad faint" style={{ textAlign: "center" }}>
        <Spinner size={14} /> Loading annotations…
      </div>
    );
  }
  if (annotations.length === 0) {
    return (
      <div className="card card-pad muted" style={{ fontSize: 13 }}>
        No row of this table is annotated yet. Click <b>Annotate</b> on a row (or double-click it) to add one.
      </div>
    );
  }
  return (
    <div className="card" style={{ overflow: "auto" }}>
      <table className="tbl" style={{ fontSize: 12.5 }}>
        <thead>
          <tr>
            <th>Row</th>
            <th>Meaning</th>
            <th>Also called</th>
            <th>Updated</th>
          </tr>
        </thead>
        <tbody>
          {annotations.map((a) => (
            <tr key={a.id} style={{ opacity: a.is_stale ? 0.65 : 1 }}>
              <td className="mono">
                {Object.entries(a.row_key)
                  .slice(0, 3)
                  .map(([k, v]) => `${k}=${v ?? "NULL"}`)
                  .join(", ")}
                {a.is_stale && (
                  <span
                    className="pill pill-amber"
                    style={{ marginLeft: 6, fontSize: 10.5 }}
                    title="This row was not found in the database on the last index. It is kept for review and never used by SQL generation."
                  >
                    Stale
                  </span>
                )}
              </td>
              <td>{a.annotation}</td>
              <td className="faint">{(a.synonyms ?? []).join(", ") || "—"}</td>
              <td className="faint">{a.updated_at ? new Date(a.updated_at).toLocaleString() : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
