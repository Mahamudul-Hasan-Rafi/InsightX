"use client";

/*
 * ColumnCommentImportModal — "Import from column comments".
 *
 * Copies the target database's own DDL column comments (Oracle COMMENT ON
 * COLUMN, PostgreSQL col_description, SQL Server MS_Description) into the
 * main annotation field of each column.
 *
 * TWO STEPS
 *   1. On open the server reads the comments and reports, per column, whether
 *      importing would FILL an empty annotation, CONFLICT with text someone
 *      already wrote, or change nothing. Nothing is written.
 *   2. The user picks "Fill empty only" (default — human-written text is never
 *      touched) or "Overwrite existing", and applies. The server re-reads the
 *      comments for the apply; the preview is never replayed, so a column
 *      saved in between cannot be overwritten from a stale plan.
 *
 * A third choice, "Choose columns" (2026-10-27), lists every comment that
 * would fill or change a column with a checkbox: fills start ticked,
 * conflicts unticked. Exactly the ticked columns are written — a ticked
 * conflict is overwritten — and the server reports any ticked column that
 * stopped being writable since the preview.
 *
 * Used schema-wide (Table Browser header) and for one table (the table
 * annotation view passes `tableName`). Only the annotation text is written:
 * PII flags, sensitivity tags and structured metadata are untouched.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import Modal from "@/app/component/modal/Modal";
import { postColumnCommentsImport, postColumnCommentsPreview } from "@/config/url.config";
import type {
  ColumnCommentImportResult,
  ColumnCommentItem,
  ColumnCommentPreview,
  CommentImportMode,
} from "@/lib/types/interface/features/annotation.interface";
import { post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";

/** Reading a large Oracle dictionary can take a few seconds; the server caps
 *  its own read at 15s, so give the request a little headroom past that. */
const REQUEST_TIMEOUT_MS = 60_000;

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

type Mode = CommentImportMode | "selected";

/** Selection key for one column. */
const keyOf = (item: { table_name: string; column_name: string }) =>
  `${item.table_name}\u0000${item.column_name}`;

/**
 * "Choose columns": one checkbox row per writable comment, grouped by table,
 * with a filter and per-table all/none. Conflicts show current vs comment.
 */
function ChooseList({
  items,
  selected,
  onChange,
  showTable,
  disabled,
}: {
  items: ColumnCommentItem[];
  selected: Set<string>;
  onChange: (next: Set<string>) => void;
  showTable: boolean;
  disabled: boolean;
}) {
  const [filter, setFilter] = useState("");
  const needle = filter.trim().toLowerCase();
  const visible = items.filter(
    (i) => !needle || `${i.table_name}.${i.column_name} ${i.comment}`.toLowerCase().includes(needle),
  );
  const byTable = new Map<string, ColumnCommentItem[]>();
  for (const item of visible) {
    const list = byTable.get(item.table_name) ?? [];
    list.push(item);
    byTable.set(item.table_name, list);
  }

  function setMany(list: ColumnCommentItem[], on: boolean) {
    const next = new Set(selected);
    for (const item of list) {
      if (on) next.add(keyOf(item));
      else next.delete(keyOf(item));
    }
    onChange(next);
  }

  return (
    <div className="form-section">
      <div className="field-row">
        <div className="form-section-title">Choose the columns to import ({selected.size} ticked)</div>
        <div className="row" style={{ gap: 6 }}>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setMany(visible, true)} disabled={disabled}>
            All
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setMany(visible, false)} disabled={disabled}>
            None
          </button>
        </div>
      </div>
      <input
        className="field"
        placeholder="Filter columns or comment text…"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
        aria-label="Filter columns"
      />
      <div style={{ maxHeight: 340, overflow: "auto", border: "1px solid var(--border-soft)", borderRadius: "var(--r-md)" }}>
        {[...byTable.entries()].map(([tableName, list]) => (
          <div key={tableName}>
            {showTable && (
              <div
                className="row"
                style={{
                  justifyContent: "space-between", alignItems: "center", padding: "6px 10px",
                  background: "var(--surface-2)", borderBottom: "1px solid var(--border-soft)",
                }}
              >
                <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>{tableName}</span>
                <span className="row" style={{ gap: 6 }}>
                  <button type="button" className="btn btn-ghost btn-sm" onClick={() => setMany(list, true)} disabled={disabled}>
                    All
                  </button>
                  <button type="button" className="btn btn-ghost btn-sm" onClick={() => setMany(list, false)} disabled={disabled}>
                    None
                  </button>
                </span>
              </div>
            )}
            {list.map((item) => {
              const key = keyOf(item);
              const checked = selected.has(key);
              return (
                <label
                  key={key}
                  style={{
                    display: "flex", gap: 10, alignItems: "flex-start", padding: "8px 10px",
                    borderBottom: "1px solid var(--border-soft)", cursor: disabled ? "default" : "pointer",
                  }}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={disabled}
                    onChange={() => {
                      const next = new Set(selected);
                      if (checked) next.delete(key);
                      else next.add(key);
                      onChange(next);
                    }}
                    style={{ marginTop: 3 }}
                  />
                  <span style={{ flex: 1, minWidth: 0 }}>
                    <span className="row" style={{ gap: 8, alignItems: "center" }}>
                      <span className="mono" style={{ fontSize: 12.5, fontWeight: 600 }}>{item.column_name}</span>
                      {item.status === "conflict"
                        ? <span className="pill pill-amber">replaces existing text</span>
                        : <span className="pill pill-blue">fills empty</span>}
                    </span>
                    {item.status === "conflict" ? (
                      <div className="compare-grid" style={{ marginTop: 6 }}>
                        <div><span className="compare-label">Current annotation</span>{item.current}</div>
                        <div><span className="compare-label">Database comment</span>{item.comment}</div>
                      </div>
                    ) : (
                      <span className="muted" style={{ display: "block", fontSize: 12.5, marginTop: 2, overflowWrap: "anywhere" }}>
                        {item.comment}
                      </span>
                    )}
                  </span>
                </label>
              );
            })}
          </div>
        ))}
        {visible.length === 0 && (
          <div className="field-hint" style={{ padding: 12 }}>No column matches the filter.</div>
        )}
      </div>
    </div>
  );
}

/** One conflict: what is stored now vs what the comment says. */
function ConflictRow({ item, showTable }: { item: ColumnCommentItem; showTable: boolean }) {
  return (
    <div style={{ padding: "10px 0", borderBottom: "1px solid var(--border-soft)" }}>
      <div className="mono" style={{ fontSize: 12.5, fontWeight: 600, marginBottom: 6 }}>
        {showTable ? `${item.table_name}.` : ""}{item.column_name}
      </div>
      <div className="compare-grid">
        <div>
          <span className="compare-label">Current annotation</span>
          {item.current}
        </div>
        <div>
          <span className="compare-label">Database comment</span>
          {item.comment}
        </div>
      </div>
    </div>
  );
}

export default function ColumnCommentImportModal({
  datasourceId,
  schema,
  tableName,
  onClose,
  onDone,
}: {
  datasourceId: string;
  schema: string;
  /** Omit for the whole schema; set from the single-table view. */
  tableName?: string;
  onClose: () => void;
  /** Called after a successful import so the caller can reload its data. */
  onDone: (result: ColumnCommentImportResult) => void;
}) {
  const [preview, setPreview] = useState<ColumnCommentPreview | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [mode, setMode] = useState<Mode>("fill_empty");
  // "Choose columns" ticks; seeded with every fill when a preview arrives.
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [applying, setApplying] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [showFills, setShowFills] = useState(false);
  // Drops a slow response from a superseded Retry (same idea as the page's
  // search sequence guard).
  const seqRef = useRef(0);

  const body = useMemo(() => (tableName ? { table_names: [tableName] } : {}), [tableName]);

  const load = useCallback(async () => {
    const seq = ++seqRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const res = await post<ColumnCommentPreview, typeof body>(
        postColumnCommentsPreview(datasourceId, schema), body, { timeoutMs: REQUEST_TIMEOUT_MS },
      );
      if (seq === seqRef.current) {
        setPreview(res);
        setSelected(new Set(res.items.filter((i) => i.status === "fill").map(keyOf)));
      }
    } catch (err) {
      if (seq === seqRef.current) setLoadError(errorText(err));
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [datasourceId, schema, body]);

  // Fetch once on open. Kicked off from a microtask so the state updates in
  // load() never run synchronously inside the effect body.
  useEffect(() => {
    void Promise.resolve().then(load);
  }, [load]);

  const conflicts = useMemo(() => (preview?.items ?? []).filter((i) => i.status === "conflict"), [preview]);
  const fills = useMemo(() => (preview?.items ?? []).filter((i) => i.status === "fill"), [preview]);
  const writable = useMemo(
    () => (preview?.items ?? []).filter((i) => i.status === "fill" || i.status === "conflict"),
    [preview],
  );
  const willWrite = !preview
    ? 0
    : mode === "selected"
      ? selected.size
      : preview.fill + (mode === "overwrite" ? preview.conflict : 0);
  const scopeLabel = tableName ? `table ${tableName}` : `schema ${schema}`;

  async function apply() {
    setApplying(true);
    setApplyError(null);
    try {
      const res = await post<ColumnCommentImportResult, Record<string, unknown>>(
        postColumnCommentsImport(datasourceId, schema),
        mode === "selected"
          ? {
              ...body,
              mode: "fill_empty",
              columns: writable
                .filter((i) => selected.has(keyOf(i)))
                .map((i) => ({ table_name: i.table_name, column_name: i.column_name })),
            }
          : { ...body, mode },
        { timeoutMs: REQUEST_TIMEOUT_MS },
      );
      if (res.skipped_selection?.length) {
        toast.info(
          `${res.skipped_selection.length} ticked column(s) changed since the preview and were skipped.`,
        );
      }
      const written = res.columns_created + res.columns_updated;
      toast.success(
        written === 0
          ? "Nothing to import — every comment was already there."
          : `Imported ${written} column comment${written === 1 ? "" : "s"}.`,
      );
      onDone(res);
      onClose();
    } catch (err) {
      setApplyError(errorText(err));
    } finally {
      setApplying(false);
    }
  }

  return (
    <Modal
      title="Import from column comments"
      icon="doc"
      subtitle={`Copies the database's own DDL column comments into annotations · ${scopeLabel}`}
      size="lg"
      busy={applying}
      onClose={onClose}
      footer={
        <>
          <span className="foot-note">
            {preview ? `Will write ${willWrite} column${willWrite === 1 ? "" : "s"}` : ""}
          </span>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={applying}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={apply}
            disabled={applying || loading || !preview || willWrite === 0}
          >
            {applying ? <Spinner size={14} /> : <Icon name="check" size={14} />}
            {applying ? "Importing…" : "Import comments"}
          </button>
        </>
      }
    >
      {loading && (
        <div className="row" style={{ alignItems: "center", gap: 10, padding: "24px 0", justifyContent: "center" }}>
          <Spinner size={18} />
          <span className="muted">Reading column comments from the database…</span>
        </div>
      )}

      {!loading && loadError && (
        <div className="inline-banner" role="alert">
          <Icon name="alert" size={15} />
          <span style={{ flex: 1 }}>{loadError}</span>
          <button type="button" className="btn btn-ghost btn-sm" onClick={load}>
            <Icon name="refresh" size={13} /> Retry
          </button>
        </div>
      )}

      {applyError && (
        <div className="inline-banner" role="alert">
          <Icon name="alert" size={15} />
          <span style={{ flex: 1 }}>{applyError}</span>
        </div>
      )}

      {!loading && preview && preview.comments_found === 0 && (
        <div className="inline-banner info">
          <Icon name="info" size={15} />
          <span style={{ flex: 1 }}>
            The database has no column comments for this {tableName ? "table" : "schema"}
            {preview.live_columns != null ? ` (${preview.live_columns} columns checked)` : ""}.
            Nothing to import.
          </span>
        </div>
      )}

      {!loading && preview && preview.comments_found > 0 && (
        <>
          <div className="mini-stats">
            <div className="mini-stat">
              <div className="mini-stat-val">{preview.comments_found}</div>
              <div className="mini-stat-label">comments found</div>
            </div>
            <div className="mini-stat accent">
              <div className="mini-stat-val">{preview.fill}</div>
              <div className="mini-stat-label">fill an empty annotation</div>
            </div>
            <div className={`mini-stat${preview.conflict ? " warn" : ""}`}>
              <div className="mini-stat-val">{preview.conflict}</div>
              <div className="mini-stat-label">differ from existing text</div>
            </div>
            <div className="mini-stat">
              <div className="mini-stat-val">{preview.same}</div>
              <div className="mini-stat-label">already identical</div>
            </div>
            {preview.columns_without_comment != null && (
              <div className="mini-stat">
                <div className="mini-stat-val">{preview.columns_without_comment}</div>
                <div className="mini-stat-label">columns without a comment</div>
              </div>
            )}
          </div>

          {preview.stale > 0 && (
            <div className="inline-banner info">
              <Icon name="info" size={15} />
              <span style={{ flex: 1 }}>
                {preview.stale} column{preview.stale === 1 ? " is" : "s are"} marked as dropped here and will be
                skipped — run Schema Drift → Reconcile to bring them back first.
              </span>
            </div>
          )}

          {preview.tables_newly_indexable.length > 0 && (
            <div className="inline-banner info">
              <Icon name="sparkle" size={15} />
              <span style={{ flex: 1 }}>
                {preview.tables_newly_indexable.length} table
                {preview.tables_newly_indexable.length === 1 ? " has" : "s have"} no documentation yet and will start
                appearing to NL-to-SQL once {preview.tables_newly_indexable.length === 1 ? "its" : "their"} comments are
                imported.
              </span>
            </div>
          )}

          <div className="form-section">
            <div className="form-section-title">When a column already has text</div>
            <div className="seg" role="radiogroup" aria-label="Conflict handling">
              <button
                type="button"
                role="radio"
                aria-checked={mode === "fill_empty"}
                className={mode === "fill_empty" ? "on" : ""}
                onClick={() => setMode("fill_empty")}
                disabled={applying}
              >
                Fill empty only
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={mode === "overwrite"}
                className={mode === "overwrite" ? "on" : ""}
                onClick={() => setMode("overwrite")}
                disabled={applying || preview.conflict === 0}
                title={preview.conflict === 0 ? "No column has different text to overwrite" : undefined}
              >
                Overwrite existing
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={mode === "selected"}
                className={mode === "selected" ? "on" : ""}
                onClick={() => setMode("selected")}
                disabled={applying || writable.length === 0}
              >
                Choose columns
              </button>
            </div>
            <div className="field-hint" style={{ marginTop: 6 }}>
              {mode === "fill_empty"
                ? "Only columns with no annotation get the comment. Text someone already wrote is kept."
                : mode === "selected"
                  ? "Exactly the ticked columns are written. Ticking a column that already has text replaces it."
                  : null}
            </div>
            {mode === "overwrite" && preview.conflict > 0 && (
              <div className="inline-banner warn" style={{ marginTop: 8 }}>
                <Icon name="alert" size={15} />
                <span style={{ flex: 1 }}>
                  {preview.conflict} existing annotation{preview.conflict === 1 ? " will be" : "s will be"} replaced by
                  the database comment. Review them below.
                </span>
              </div>
            )}
          </div>

          {mode === "selected" && (
            <ChooseList
              items={writable}
              selected={selected}
              onChange={setSelected}
              showTable={!tableName}
              disabled={applying}
            />
          )}

          {mode !== "selected" && conflicts.length > 0 && (
            <div className="form-section">
              <div className="form-section-title">
                Differ from existing text ({preview.conflict})
              </div>
              <div>
                {conflicts.map((item) => (
                  <ConflictRow key={`${item.table_name}.${item.column_name}`} item={item} showTable={!tableName} />
                ))}
              </div>
            </div>
          )}

          {mode !== "selected" && fills.length > 0 && (
            <div className={`accordion${showFills ? " open" : ""}`} style={{ marginTop: 4 }}>
              <button
                type="button"
                className="accordion-head"
                aria-expanded={showFills}
                onClick={() => setShowFills((v) => !v)}
              >
                <Icon name="chevronR" size={14} className="chev" />
                <span className="accordion-title">Will fill {preview.fill} empty annotation{preview.fill === 1 ? "" : "s"}</span>
              </button>
              {showFills && (
                <div className="accordion-body">
                  <div className="kv-list" style={{ marginTop: 10 }}>
                    {/* Flat key/value siblings — .kv-list is a two-column grid
                        styled through `.kv-list > div`, as in RowAnnotationModal. */}
                    {fills.flatMap((item) => {
                      const id = `${item.table_name}.${item.column_name}`;
                      return [
                        <div key={`k-${id}`} className="kv-key">
                          {tableName ? "" : `${item.table_name}.`}{item.column_name}
                        </div>,
                        <div key={`v-${id}`} className="kv-val" style={{ fontFamily: "inherit" }}>
                          {item.comment}
                        </div>,
                      ];
                    })}
                  </div>
                </div>
              )}
            </div>
          )}

          {!tableName && preview.tables.length > 1 && (
            <div className="field-hint" style={{ marginTop: 12 }}>
              Across {preview.tables.length} tables
              {preview.items_truncated ? " — the lists above show the first columns; the counts are exact." : "."}
            </div>
          )}
        </>
      )}
    </Modal>
  );
}
