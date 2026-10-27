"use client";

/*
 * LookupDeclareModal — declare (or re-shape) a lookup table (migration 0026).
 *
 * THE DEFAULT IS NO STRUCTURE. Picking a table and pressing Declare is enough:
 * the table becomes browsable and annotatable row by row, and annotated rows
 * feed SQL generation. Everything else is an OPTIONAL hint, picked as a tile
 * and used only when the database actually has that structure:
 *
 *   Key columns      — which columns identify a row (composite keys, or a
 *                      table without a primary key such as PYCODMAS)
 *   Code & label     — which column is the code and which its description
 *   Category column  — a column splitting rows into domains (PYHDRCDE style)
 *   Parent / child   — a column pointing at the parent row's code, plus the
 *                      values that mark a top-level row (NULL, '***', …)
 *   Row filters      — column = value conditions selecting the lookup rows
 *
 * Only LIVE tables are offered (the dropdown is fed by the server, which
 * re-validates every name on save). Category and parent/child are exclusive;
 * the client guards mirror the server's CHECK constraints so the reason shows
 * before a round trip. Built on the shared <Modal> shell.
 */

import { useMemo, useState, type ReactNode } from "react";
import useSWR from "swr";

import Icon from "@/app/component/common/Icon";
import SearchableSelect, { type SearchableSelectOption } from "@/app/component/common/SearchableSelect";
import Spinner from "@/app/component/common/Spinner";
import Modal from "@/app/component/modal/Modal";
import { getDatasourceColumns, patchCodeLookupSource, postCodeLookupSource } from "@/config/url.config";
import { useCodeLookupTableOptions } from "@/lib/hooks/useCodeLookups";
import type { ColumnMetaListResult } from "@/lib/types/interface/features/annotation.interface";
import type {
  CodeLookupSource,
  CodeLookupSourceCreatePayload,
  CodeLookupStructure,
  CodeReferenceFormat,
  RowFilter,
} from "@/lib/types/interface/features/codeDomain.interface";
import { get, patch, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";

type Hint = "key" | "codeLabel" | "category" | "hierarchy" | "filters";

const HINTS: { id: Hint; icon: string; label: string; help: string }[] = [
  { id: "key", icon: "key", label: "Key columns", help: "Columns that identify one row — for composite keys or tables without a primary key." },
  { id: "codeLabel", icon: "code", label: "Code & label", help: "Which column holds the code and which its readable description." },
  { id: "category", icon: "table", label: "Category column", help: "A column that splits rows into separate code lists (e.g. PYHDRCDE)." },
  { id: "hierarchy", icon: "flow", label: "Parent / child", help: "A column pointing at the parent row's code — a code tree." },
  { id: "filters", icon: "filter", label: "Row filters", help: "Only rows matching column = value conditions are the lookup (e.g. company 999)." },
];

interface Props {
  datasourceId: string;
  schema: string;
  /** Present when re-shaping an existing declaration (the table is fixed). */
  editing?: CodeLookupSource | null;
  onDone: () => void;
  onClose: () => void;
}

/** Which hint tiles an existing declaration has switched on. */
function hintsOf(src?: CodeLookupSource | null): Set<Hint> {
  const on = new Set<Hint>();
  if (!src) return on;
  if (src.key_columns?.length) on.add("key");
  if (src.code_column || src.label_column) on.add("codeLabel");
  if (src.discriminator_column) on.add("category");
  if (src.parent_column) on.add("hierarchy");
  if (src.row_filters?.length) on.add("filters");
  return on;
}

export default function LookupDeclareModal({ datasourceId, schema, editing, onDone, onClose }: Props) {
  const [table, setTable] = useState(editing?.table_name ?? "");
  const [hints, setHints] = useState<Set<Hint>>(() => hintsOf(editing));
  const [keyColumns, setKeyColumns] = useState<string[]>(editing?.key_columns ?? []);
  const [codeColumn, setCodeColumn] = useState(editing?.code_column ?? "");
  const [labelColumn, setLabelColumn] = useState(editing?.label_column ?? "");
  const [discriminator, setDiscriminator] = useState(editing?.discriminator_column ?? "");
  const [parentColumn, setParentColumn] = useState(editing?.parent_column ?? "");
  // Root markers: "parent IS NULL" is a checkbox; text markers are chips.
  const [rootIsNull, setRootIsNull] = useState(editing?.root_markers ? editing.root_markers.includes(null) : true);
  const [rootMarkers, setRootMarkers] = useState<string[]>(
    (editing?.root_markers ?? []).filter((m): m is string => m !== null),
  );
  const [markerDraft, setMarkerDraft] = useState("");
  const [filters, setFilters] = useState<RowFilter[]>(editing?.row_filters?.length ? editing.row_filters : []);
  const [referenceFormat, setReferenceFormat] = useState<CodeReferenceFormat>(editing?.reference_format ?? "code_only");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);

  const { tables, isLoading: tablesLoading, error: tablesError } = useCodeLookupTableOptions(datasourceId, schema, !editing);
  const tableOptions: SearchableSelectOption[] = useMemo(
    () => tables.map((t) => ({ value: t.name, label: t.name, hint: `${t.column_count} cols` })),
    [tables],
  );

  // Column pickers use the same live column endpoint as the schema browser
  // (shared key + fetcher), fetched once a table is chosen.
  const { data: colData, isLoading: colsLoading } = useSWR<ColumnMetaListResult>(
    table ? getDatasourceColumns(datasourceId, schema, table) : null,
    get,
  );
  const columns = colData?.columns ?? [];
  const columnOptions: SearchableSelectOption[] = columns.map((c) => ({
    value: c.name,
    label: c.name,
    hint: `${c.type}${c.is_primary_key ? " · PK" : ""}`,
  }));
  const hasPk = columns.some((c) => c.is_primary_key);

  function toggle(h: Hint) {
    setTouched(true);
    const next = new Set(hints);
    if (next.has(h)) next.delete(h);
    else {
      next.add(h);
      // Both structures need a code column, so they bring Code & label along.
      if (h === "category" || h === "hierarchy") next.add("codeLabel");
      if (h === "filters" && filters.length === 0) setFilters([{ column: "", value: "" }]);
    }
    setHints(next);
  }

  function buildStructure(): CodeLookupStructure | string {
    const on = (h: Hint) => hints.has(h);
    const keys = on("key") ? keyColumns.filter(Boolean) : [];
    const code = on("codeLabel") ? codeColumn || null : null;
    const label = on("codeLabel") ? labelColumn || null : null;
    const disc = on("category") ? discriminator || null : null;
    const parent = on("hierarchy") ? parentColumn || null : null;
    const rowFilters = on("filters") ? filters.filter((f) => f.column || f.value) : [];
    // Mirrors CodeLookupStructure._structure on the server.
    if (on("category") && !(disc && code && label)) return "A category needs the category, code and label columns.";
    if (on("hierarchy") && !(parent && code)) return "A parent/child hierarchy needs the parent and code columns.";
    if (parent && code && parent === code) return "The parent column must differ from the code column.";
    if (rowFilters.some((f) => !f.column || !f.value.trim())) return "Each row filter needs a column and a value.";
    if (referenceFormat === "parts" && keys.length < 2) return "“Stored as separate parts” needs at least two key columns.";
    const markers: (string | null)[] = [...(rootIsNull ? [null] : []), ...rootMarkers];
    return {
      key_columns: keys.length ? keys : null,
      code_column: code,
      label_column: label,
      discriminator_column: disc,
      parent_column: parent,
      root_markers: parent ? (markers.length ? markers : [null]) : null,
      row_filters: rowFilters.length ? rowFilters.map((f) => ({ column: f.column, value: f.value.trim() })) : null,
      reference_format: disc ? referenceFormat : referenceFormat === "parts" ? "parts" : "code_only",
    };
  }

  async function submit() {
    setError(null);
    if (!table) {
      setError("Pick a lookup table.");
      return;
    }
    const structure = buildStructure();
    if (typeof structure === "string") {
      setError(structure);
      return;
    }
    setSaving(true);
    try {
      if (editing) {
        await patch<CodeLookupSource, CodeLookupStructure>(patchCodeLookupSource(datasourceId, editing.id), structure);
        toast.success(`Updated ${table}. Run “Index code annotations” to rebuild its groups.`);
      } else {
        const payload: CodeLookupSourceCreatePayload = { ...structure, schema_name: schema, table_name: table };
        await post<CodeLookupSource, CodeLookupSourceCreatePayload>(postCodeLookupSource(datasourceId), payload);
        toast.success(`Declared ${table} as a lookup table.`);
      }
      onDone();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the lookup table.");
    } finally {
      setSaving(false);
    }
  }

  /** A plain-language line describing what will be declared. */
  function summary(): string {
    if (!table) return "Pick a table to declare.";
    if (hints.has("category")) return `${table} — code lists grouped by ${discriminator || "the category column"}.`;
    if (hints.has("hierarchy")) {
      const tops = [...(rootIsNull ? ["NULL"] : []), ...rootMarkers].join(" or ") || "NULL";
      return `${table} — tree via ${parentColumn || "the parent column"}, top level when parent is ${tops}.`;
    }
    return `${table} — flat table; annotate its rows individually.`;
  }

  const colSelect = (value: string, onChange: (v: string) => void, aria: string) => (
    <SearchableSelect
      value={value}
      options={columnOptions}
      onChange={(v) => {
        setTouched(true);
        onChange(v);
      }}
      disabled={!table || colsLoading}
      placeholder={colsLoading ? "Loading columns…" : "Select a column…"}
      searchPlaceholder="Type to filter columns…"
      ariaLabel={aria}
    />
  );

  return (
    <Modal
      title={editing ? "Edit lookup structure" : "Declare lookup table"}
      icon="table"
      subtitle={editing ? <span className="mono">{schema}.{editing.table_name}</span> : <>Schema <b className="mono">{schema}</b></>}
      size="lg"
      busy={saving}
      dirty={touched || (!editing && !!table)}
      onClose={onClose}
      footer={
        <>
          <span className="foot-note">{summary()}</span>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>
            Cancel
          </button>
          <button type="button" className="btn btn-primary" onClick={submit} disabled={saving || !table}>
            {saving ? <Spinner size={13} /> : <Icon name="check" size={14} />}
            {saving ? " Saving…" : editing ? " Save structure" : " Declare"}
          </button>
        </>
      }
    >
      {error && (
        <div className="inline-banner" role="alert">
          <Icon name="alert" size={15} />
          <span>{error}</span>
        </div>
      )}

      {/* ── Step 1 — the table, the only required choice ─────────────────── */}
      <div className="form-section">
        <div className="form-section-title">1 · Table</div>
        {editing ? (
          <div className="mono" style={{ fontWeight: 600 }}>{editing.table_name}</div>
        ) : (
          <div style={{ maxWidth: 460 }}>
            <SearchableSelect
              value={table}
              options={tableOptions}
              onChange={(v) => {
                setTable(v);
                // Column choices belong to the previous table.
                setKeyColumns([]);
                setCodeColumn("");
                setLabelColumn("");
                setDiscriminator("");
                setParentColumn("");
                setFilters(hints.has("filters") ? [{ column: "", value: "" }] : []);
              }}
              disabled={tablesLoading}
              placeholder={tablesLoading ? "Reading tables from the database…" : "Select a table…"}
              searchPlaceholder="Type a table name…"
              emptyLabel={tablesError ? "Could not read the database's tables." : "No tables visible in this schema."}
              searchThreshold={0}
              ariaLabel="Lookup table"
            />
          </div>
        )}
        {table && colData && (
          <span className="field-hint">
            {hasPk
              ? "Rows are identified by the table's primary key unless you choose key columns."
              : "This table has no primary key — choose key columns, or rows are identified by all their values."}
          </span>
        )}
      </div>

      {/* ── Step 2 — optional structure ──────────────────────────────────── */}
      <div className="form-section">
        <div className="form-section-title">
          2 · Structure <span style={{ textTransform: "none", letterSpacing: 0, fontWeight: 400 }}>— optional, leave all off for a plain code table</span>
        </div>
        <div className="tile-grid">
          {HINTS.map((h) => {
            // Category and parent/child are exclusive (chk_m3_code_src_one_structure).
            const blocked =
              (h.id === "category" && hints.has("hierarchy")) || (h.id === "hierarchy" && hints.has("category"));
            return (
              <button
                key={h.id}
                type="button"
                className={`tile${hints.has(h.id) ? " on" : ""}`}
                onClick={() => toggle(h.id)}
                disabled={!table || blocked}
                aria-pressed={hints.has(h.id)}
                title={blocked ? "A table is either category-grouped or a parent/child tree, not both." : h.help}
              >
                <span className="tile-icon">
                  <Icon name={hints.has(h.id) ? "check" : h.icon} size={15} />
                </span>
                <span>
                  <span className="tile-name">{h.label}</span>
                  <span className="tile-help" style={{ display: "block" }}>{h.help}</span>
                </span>
              </button>
            );
          })}
        </div>

        {hints.size > 0 && (
          <div className="inset-panel">
            {hints.has("key") && (
              <Group title="Key columns">
                {colSelect("", (v) => v && !keyColumns.includes(v) && setKeyColumns([...keyColumns, v]), "Add key column")}
                {keyColumns.length > 0 && (
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    {keyColumns.map((k) => (
                      <span key={k} className="chip mono">
                        {k}
                        <button type="button" className="chip-x" onClick={() => setKeyColumns(keyColumns.filter((x) => x !== k))} aria-label={`Remove ${k}`}>
                          <Icon name="x" size={10} />
                        </button>
                      </span>
                    ))}
                  </div>
                )}
                {keyColumns.length >= 2 && !hints.has("category") && (
                  <div className="field">
                    <label>How other tables store this key</label>
                    <div className="seg">
                      <button type="button" className={referenceFormat !== "parts" ? "on" : ""} onClick={() => setReferenceFormat("code_only")}>
                        As the code column
                      </button>
                      <button type="button" className={referenceFormat === "parts" ? "on" : ""} onClick={() => setReferenceFormat("parts")}>
                        As separate parts
                      </button>
                    </div>
                  </div>
                )}
              </Group>
            )}

            {hints.has("codeLabel") && (
              <Group title="Code & label">
                <div className="modal-grid even" style={{ gap: 12 }}>
                  <div className="field">
                    <label>Code column</label>
                    {colSelect(codeColumn, setCodeColumn, "Code column")}
                  </div>
                  <div className="field">
                    <label>Label column {hints.has("hierarchy") && <span className="field-hint">(optional)</span>}</label>
                    {colSelect(labelColumn, setLabelColumn, "Label column")}
                  </div>
                </div>
              </Group>
            )}

            {hints.has("category") && (
              <Group title="Category">
                <div className="modal-grid even" style={{ gap: 12 }}>
                  <div className="field">
                    <label>Category column</label>
                    {colSelect(discriminator, setDiscriminator, "Category column")}
                  </div>
                  <div className="field">
                    <label>How other tables store a code</label>
                    <select
                      className="select"
                      value={referenceFormat}
                      onChange={(e) => setReferenceFormat(e.target.value as CodeReferenceFormat)}
                    >
                      <option value="code_only">Code only (e.g. 002)</option>
                      <option value="concatenated">Category + code (e.g. CT002)</option>
                      <option value="parts">Separate parts (composite key)</option>
                    </select>
                  </div>
                </div>
              </Group>
            )}

            {hints.has("hierarchy") && (
              <Group title="Parent / child">
                <div className="modal-grid even" style={{ gap: 12 }}>
                  <div className="field">
                    <label>Parent column</label>
                    {colSelect(parentColumn, setParentColumn, "Parent column")}
                  </div>
                  <div className="field">
                    <label>A row is top-level when its parent is…</label>
                    <label className="row" style={{ gap: 6, alignItems: "center", fontWeight: 400, fontSize: 12.5 }}>
                      <input type="checkbox" checked={rootIsNull} onChange={(e) => setRootIsNull(e.target.checked)} /> empty (NULL)
                    </label>
                    <input
                      className="input mono"
                      value={markerDraft}
                      placeholder="or a marker, e.g. *** (press Enter)"
                      onChange={(e) => setMarkerDraft(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && markerDraft.trim()) {
                          e.preventDefault();
                          if (!rootMarkers.includes(markerDraft.trim())) setRootMarkers([...rootMarkers, markerDraft.trim()]);
                          setMarkerDraft("");
                        }
                      }}
                    />
                    {rootMarkers.length > 0 && (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {rootMarkers.map((m) => (
                          <span key={m} className="chip mono">
                            {m}
                            <button type="button" className="chip-x" onClick={() => setRootMarkers(rootMarkers.filter((x) => x !== m))} aria-label={`Remove ${m}`}>
                              <Icon name="x" size={10} />
                            </button>
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </Group>
            )}

            {hints.has("filters") && (
              <Group title="Row filters — all must match">
                {filters.map((f, i) => (
                  <div key={i} className="row" style={{ gap: 8, alignItems: "center" }}>
                    <div style={{ flex: "1 1 200px", minWidth: 0 }}>
                      {colSelect(f.column, (v) => setFilters(filters.map((x, j) => (j === i ? { ...x, column: v } : x))), "Filter column")}
                    </div>
                    <span className="faint">=</span>
                    <input
                      className="input mono"
                      value={f.value}
                      placeholder="999"
                      onChange={(e) => {
                        setTouched(true);
                        setFilters(filters.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)));
                      }}
                      style={{ flex: "1 1 120px", minWidth: 0 }}
                    />
                    <button type="button" className="icon-btn" onClick={() => setFilters(filters.filter((_, j) => j !== i))} aria-label="Remove filter">
                      <Icon name="trash" size={14} />
                    </button>
                  </div>
                ))}
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  style={{ alignSelf: "flex-start" }}
                  onClick={() => setFilters([...filters, { column: "", value: "" }])}
                >
                  <Icon name="plus" size={12} /> Add filter
                </button>
              </Group>
            )}
          </div>
        )}
      </div>
    </Modal>
  );
}

/** One titled block inside the structure panel. */
function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="form-section" style={{ gap: 8 }}>
      <div className="form-section-title">{title}</div>
      {children}
    </div>
  );
}
