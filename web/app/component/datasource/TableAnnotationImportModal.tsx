"use client";

/*
 * TableAnnotationImportModal — import an annotation file into ONE table.
 *
 * The file is the same format the schema export writes: a single-table export
 * (applied to this table even if it was exported from a differently named one,
 * e.g. PYEMPMAS_TEST -> PYEMPMAS) or a whole-schema export (this table is
 * taken from it).
 *
 * FLOW
 *   1. The picked file is uploaded with dry_run=true. The server runs the real
 *      import inside a savepoint and rolls it back, so the diff shown here is
 *      exactly what applying would do — not a client-side guess.
 *   2. The diff: a rename banner, counts (new / changed / unchanged / extra in
 *      file / missing from file), name lists for the columns that did not line
 *      up, and a per-column table of what changes.
 *   3. Merge (default) or Replace — switching re-runs the dry run, because
 *      Replace changes the answer (it clears what the file leaves out).
 *   4. Import uploads again with dry_run=false.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import Modal from "@/app/component/modal/Modal";
import { postTableAnnotationImport } from "@/config/url.config";
import type {
  AnnotationImportMode,
  TableAnnotationImportResult,
  TableColumnChange,
} from "@/lib/types/interface/features/annotation.interface";
import { post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";

/** The live-schema check inspects the table plus relationship endpoints. */
const REQUEST_TIMEOUT_MS = 120_000;

/** Readable names for the field keys the server reports as changed. */
const FIELD_LABEL: Record<string, string> = {
  annotation: "description",
  pii_flag: "PII flag",
  sensitivity_tag: "sensitivity",
  data_quality_flag: "data quality",
  coverage_note: "coverage note",
  business_description: "business description",
  synonyms: "synonyms",
  semantic_role: "semantic role",
  unit: "unit",
  temporal_role: "temporal role",
  value_semantics: "value semantics",
  extended_annotation: "notes",
  description: "description",
  grain: "grain",
  business_domains: "business domains",
  created: "new table description",
};

const STATUS_PILL: Record<TableColumnChange["status"], string> = {
  new: "pill pill-blue",
  changed: "pill pill-amber",
  unchanged: "pill",
  cleared: "pill pill-red",
};

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** A labelled, wrapped list of monospace names; renders nothing when empty. */
function NameList({ title, hint, names }: { title: string; hint?: string; names: string[] }) {
  if (names.length === 0) return null;
  return (
    <div style={{ marginBottom: 12 }}>
      <div style={{ fontSize: 12.5, fontWeight: 600, marginBottom: 3 }}>
        {title} <span className="faint">({names.length})</span>
      </div>
      {hint && <div className="field-hint" style={{ marginBottom: 6 }}>{hint}</div>}
      <div className="name-list">
        {names.map((n) => <span key={n}>{n}</span>)}
      </div>
    </div>
  );
}

export default function TableAnnotationImportModal({
  datasourceId,
  schema,
  tableName,
  file,
  onClose,
  onDone,
}: {
  datasourceId: string;
  schema: string;
  tableName: string;
  file: File;
  onClose: () => void;
  onDone: (result: TableAnnotationImportResult) => void;
}) {
  const [mode, setMode] = useState<AnnotationImportMode>("merge");
  const [preview, setPreview] = useState<TableAnnotationImportResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [applying, setApplying] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [showUnchanged, setShowUnchanged] = useState(false);
  // Switching mode quickly fires two dry runs; only the latest may land.
  const seqRef = useRef(0);

  const upload = useCallback(
    (dryRun: boolean) => {
      const form = new FormData();
      form.append("file", file);
      form.append("mode", mode);
      form.append("dry_run", dryRun ? "true" : "false");
      return post<TableAnnotationImportResult, FormData>(
        postTableAnnotationImport(datasourceId, schema, tableName), form, { timeoutMs: REQUEST_TIMEOUT_MS },
      );
    },
    [datasourceId, schema, tableName, file, mode],
  );

  const runPreview = useCallback(async () => {
    const seq = ++seqRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const res = await upload(true);
      if (seq === seqRef.current) setPreview(res);
    } catch (err) {
      if (seq === seqRef.current) {
        setPreview(null);
        setLoadError(errorText(err));
      }
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [upload]);

  // Re-run the dry run whenever the mode (hence `upload`) changes. Deferred to
  // a microtask so no state update happens synchronously in the effect body.
  useEffect(() => {
    void Promise.resolve().then(runPreview);
  }, [runPreview]);

  async function apply() {
    setApplying(true);
    setApplyError(null);
    try {
      const res = await upload(false);
      const d = res.column_diff;
      const touched = d.new + d.changed + d.cleared;
      toast.success(
        touched === 0 && d.table_fields_changed.length === 0
          ? "Imported — nothing needed to change."
          : `Imported annotations into ${res.table_name}: ${d.new} new, ${d.changed} changed` +
            (d.cleared ? `, ${d.cleared} cleared.` : "."),
      );
      onDone(res);
      onClose();
    } catch (err) {
      setApplyError(errorText(err));
    } finally {
      setApplying(false);
    }
  }

  const diff = preview?.column_diff;
  const visibleChanges = (diff?.changes ?? []).filter((c) => showUnchanged || c.status !== "unchanged");
  const nothingToDo =
    !!diff && diff.new + diff.changed + diff.cleared === 0 && diff.table_fields_changed.length === 0 &&
    !preview?.relationships_created && !preview?.code_lookups_created && !preview?.code_lookups_updated;

  return (
    <Modal
      title="Import table annotations"
      icon="arrowUp"
      subtitle={<>Into <span className="mono">{tableName}</span> · from {file.name}</>}
      size="lg"
      busy={applying}
      onClose={onClose}
      footer={
        <>
          <span className="foot-note">
            {mode === "replace"
              ? "Replace clears this table's annotations first"
              : "Merge never erases what the file leaves blank"}
          </span>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={applying}>
            Cancel
          </button>
          <button
            type="button"
            className={`btn ${mode === "replace" ? "btn-danger" : "btn-primary"}`}
            onClick={apply}
            disabled={applying || loading || !preview || nothingToDo}
            title={nothingToDo ? "The file adds nothing this table does not already have" : undefined}
          >
            {applying ? <Spinner size={14} /> : <Icon name="check" size={14} />}
            {applying ? "Importing…" : mode === "replace" ? "Replace and import" : "Import"}
          </button>
        </>
      }
    >
      <div className="form-section" style={{ marginBottom: 14 }}>
        <div className="form-section-title">Mode</div>
        <div className="seg" role="radiogroup" aria-label="Import mode">
          <button
            type="button"
            role="radio"
            aria-checked={mode === "merge"}
            className={mode === "merge" ? "on" : ""}
            onClick={() => setMode("merge")}
            disabled={applying}
          >
            Merge
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={mode === "replace"}
            className={mode === "replace" ? "on" : ""}
            onClick={() => setMode("replace")}
            disabled={applying}
          >
            Replace
          </button>
        </div>
        <div className="field-hint">
          {mode === "merge"
            ? "Adds and updates from the file. Columns the file leaves out, and fields it leaves blank, keep their current text."
            : "Clears this table's annotations (and the hand-made relationships touching it) first, so the result matches the file exactly."}
        </div>
      </div>

      {loading && (
        <div className="row" style={{ alignItems: "center", gap: 10, padding: "24px 0", justifyContent: "center" }}>
          <Spinner size={18} />
          <span className="muted">Comparing the file with {tableName}…</span>
        </div>
      )}

      {!loading && loadError && (
        <div className="inline-banner" role="alert">
          <Icon name="alert" size={15} />
          <span style={{ flex: 1 }}>{loadError}</span>
          <button type="button" className="btn btn-ghost btn-sm" onClick={runPreview}>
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

      {!loading && preview && diff && (
        <>
          {preview.renamed && (
            <div className="inline-banner warn">
              <Icon name="alert" size={15} />
              <span style={{ flex: 1 }}>
                This file describes <span className="mono">{preview.source_table_name}</span>. Its annotations will
                be applied to <span className="mono">{preview.table_name}</span> — check the column lists below
                before importing.
              </span>
            </div>
          )}

          {!preview.validated_against_live_schema && (
            <div className="inline-banner warn">
              <Icon name="alert" size={15} />
              <span style={{ flex: 1 }}>
                The database could not be reached, so columns were not checked against the live table. Extra and
                missing columns cannot be reported.
              </span>
            </div>
          )}

          <div className="mini-stats">
            <div className="mini-stat accent">
              <div className="mini-stat-val">{diff.new}</div>
              <div className="mini-stat-label">new</div>
            </div>
            <div className={`mini-stat${diff.changed ? " warn" : ""}`}>
              <div className="mini-stat-val">{diff.changed}</div>
              <div className="mini-stat-label">changed</div>
            </div>
            <div className="mini-stat">
              <div className="mini-stat-val">{diff.unchanged}</div>
              <div className="mini-stat-label">unchanged</div>
            </div>
            {mode === "replace" && (
              <div className={`mini-stat${diff.cleared ? " danger" : ""}`}>
                <div className="mini-stat-val">{diff.cleared}</div>
                <div className="mini-stat-label">cleared</div>
              </div>
            )}
            <div className={`mini-stat${diff.extra_in_file.length ? " warn" : ""}`}>
              <div className="mini-stat-val">{diff.extra_in_file.length}</div>
              <div className="mini-stat-label">only in the file</div>
            </div>
            <div className="mini-stat">
              <div className="mini-stat-val">{diff.missing_from_file.length}</div>
              <div className="mini-stat-label">only in the table</div>
            </div>
          </div>

          {nothingToDo && (
            <div className="inline-banner info">
              <Icon name="check" size={15} />
              <span style={{ flex: 1 }}>The file adds nothing this table does not already have.</span>
            </div>
          )}

          {diff.table_fields_changed.length > 0 && (
            <div className="field-hint" style={{ marginBottom: 12 }}>
              Table-level:{" "}
              {diff.table_fields_changed.map((f) => FIELD_LABEL[f] ?? f).join(", ")}
              {diff.table_fields_changed.includes("created") ? "" : " will change."}
            </div>
          )}

          <NameList
            title="Columns only in the file"
            hint="Not in this table — skipped. A column renamed between the two tables shows up here and below."
            names={diff.extra_in_file}
          />
          <NameList
            title="Columns only in the table"
            hint={
              mode === "replace"
                ? "The file says nothing about these. Any annotation they have is cleared."
                : "The file says nothing about these — they keep their current annotations."
            }
            names={diff.missing_from_file}
          />
          <NameList
            title="Matched ignoring letter case"
            hint="Written under this table's own column names."
            names={diff.case_remapped}
          />
          <NameList
            title="Ambiguous — skipped"
            hint="Each matches several columns that differ only in letter case."
            names={diff.ambiguous}
          />

          {diff.changes.length > 0 && (
            <div className="form-section" style={{ marginTop: 4 }}>
              <div className="field-row">
                <div className="form-section-title">Per column</div>
                {diff.unchanged > 0 && (
                  <label className="row faint" style={{ alignItems: "center", gap: 6, fontSize: 12 }}>
                    <input
                      type="checkbox"
                      checked={showUnchanged}
                      onChange={(e) => setShowUnchanged(e.target.checked)}
                    />
                    Show unchanged
                  </label>
                )}
              </div>
              {visibleChanges.length > 0 ? (
                <div
                  style={{
                    maxHeight: 280, overflow: "auto",
                    border: "1px solid var(--border-soft)", borderRadius: "var(--r-md)",
                  }}
                >
                  <table className="tbl tbl-compact">
                    <thead>
                      <tr>
                        <th>Column</th>
                        <th style={{ width: 110 }}>Result</th>
                        <th>What changes</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleChanges.map((c) => (
                        <tr key={c.column_name}>
                          <td className="mono" style={{ fontSize: 12.5 }}>{c.column_name}</td>
                          <td><span className={STATUS_PILL[c.status]}>{c.status}</span></td>
                          <td className="muted" style={{ fontSize: 12.5 }}>
                            {c.status === "changed"
                              ? c.fields.map((f) => FIELD_LABEL[f] ?? f).join(", ")
                              : c.status === "new"
                                ? "annotation added"
                                : c.status === "cleared"
                                  ? "annotation removed"
                                  : "—"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="field-hint">Every column in the file already matches.</div>
              )}
              {diff.truncated && (
                <div className="field-hint">Lists are capped; the counts above are exact.</div>
              )}
            </div>
          )}

          {(preview.relationships_created > 0 || preview.relationships_deleted > 0 ||
            (preview.imported_unverified_relationships?.length ?? 0) > 0 ||
            (preview.skipped_relationships_unresolved?.length ?? 0) > 0) && (
            <div className="field-hint" style={{ marginTop: 12 }}>
              Relationships: {preview.relationships_created} added
              {preview.relationships_deleted ? `, ${preview.relationships_deleted} removed` : ""}
              {preview.skipped_relationships_duplicate ? `, ${preview.skipped_relationships_duplicate} already present` : ""}
              {preview.skipped_relationships_unresolved.length
                ? `, ${preview.skipped_relationships_unresolved.length} skipped (other table not found)`
                : ""}
              .
            </div>
          )}

          {((preview.code_lookups_created ?? 0) + (preview.code_lookups_updated ?? 0) > 0) && (
            <div className="field-hint" style={{ marginTop: 6 }}>
              The lookup-table declaration for this table will be {preview.code_lookups_created ? "added" : "updated"}
              {preview.code_row_annotations_imported ? `, with ${preview.code_row_annotations_imported} row notes` : ""}.
            </div>
          )}

          {preview.warnings.filter((w) => !w.startsWith("The file describes table")).map((w) => (
            <div key={w} className="field-hint" style={{ marginTop: 6 }}>
              <Icon name="info" size={12} /> {w}
            </div>
          ))}
        </>
      )}
    </Modal>
  );
}
