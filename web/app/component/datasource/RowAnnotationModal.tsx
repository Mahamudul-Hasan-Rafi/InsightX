"use client";

/*
 * RowAnnotationModal — annotate ONE row of a declared lookup table
 * (migration 0026). Opened from LookupDataGrid ("Annotate" / "Note" button or
 * a double-click on the row).
 *
 * Annotating a row is the structure-free fallback of value grounding:
 * whatever a code table looks like, a steward can say what one specific row
 * means, and that sentence reaches NL-to-SQL retrieval.
 *
 * LAYOUT
 *   "This row"  — the row's values as a key → value list (key columns marked,
 *                 masked values explained), so the steward sees exactly what
 *                 they are describing without a horizontally scrolling table.
 *   "Meaning"   — the annotation itself (autofocused).
 *   "Also called" — synonyms as chips (Enter / comma adds one).
 *
 * The server re-reads the row live by its key before storing anything. If the
 * row changed since the grid loaded (409), the dialog says so inline and
 * offers to reload the rows instead of attaching the note to the wrong row.
 * Built on the shared <Modal> shell (portal, scroll lock, Escape, focus trap,
 * discard guard).
 */

import { useState } from "react";

import ChipInput from "@/app/component/common/ChipInput";
import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import Modal from "@/app/component/modal/Modal";
import { codeLookupRowAnnotations, deleteCodeLookupRowAnnotation } from "@/config/url.config";
import type {
  CodeRowAnnotation,
  DataColumn,
  RowAnnotationPayload,
} from "@/lib/types/interface/features/codeDomain.interface";
import { del, put } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";

/** Mirrors schemas.MAX_ANNOTATION_CHARS on the backend. */
const MAX_ANNOTATION_CHARS = 2000;

interface Props {
  datasourceId: string;
  sourceId: string;
  tableName: string;
  /** The row being annotated: its key, current values and existing note. */
  rowKey: Record<string, string | null>;
  rowKeyHash: string;
  columns: DataColumn[];
  values: unknown[];
  existing: CodeRowAnnotation | null;
  canEdit: boolean;
  onClose: () => void;
  /** Called after a successful save/delete so the grid and counts refresh. */
  onSaved: () => void;
}

export default function RowAnnotationModal({
  datasourceId,
  sourceId,
  tableName,
  rowKey,
  rowKeyHash,
  columns,
  values,
  existing,
  canEdit,
  onClose,
  onSaved,
}: Props) {
  const [text, setText] = useState(existing?.annotation ?? "");
  const [synonyms, setSynonyms] = useState<string[]>(existing?.synonyms ?? []);
  const [busy, setBusy] = useState<"" | "save" | "delete">("");
  const [error, setError] = useState<{ message: string; stale: boolean } | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const dirty =
    text !== (existing?.annotation ?? "") ||
    JSON.stringify(synonyms) !== JSON.stringify(existing?.synonyms ?? []);
  const keyText = Object.entries(rowKey)
    .slice(0, 3)
    .map(([k, v]) => `${k}=${v ?? "NULL"}`)
    .join(", ");

  async function save() {
    const annotation = text.trim();
    if (!annotation || !canEdit) return;
    setBusy("save");
    setError(null);
    try {
      const body: RowAnnotationPayload = { row_key: rowKey, annotation, synonyms };
      await put<CodeRowAnnotation, RowAnnotationPayload>(codeLookupRowAnnotations(datasourceId, sourceId), body);
      toast.success("Row annotation saved — SQL generation uses it from now on.");
      onSaved();
      onClose();
    } catch (err) {
      const message = err instanceof Error ? err.message : "Could not save the annotation.";
      // The server answers 409 when the row changed or vanished since the grid
      // loaded — offer a reload instead of a generic failure.
      setError({ message, stale: /changed|could not be found|reload/i.test(message) });
    } finally {
      setBusy("");
    }
  }

  async function remove() {
    setConfirmDelete(false);
    setBusy("delete");
    try {
      await del(deleteCodeLookupRowAnnotation(datasourceId, sourceId, rowKeyHash));
      toast.success("Row annotation removed.");
      onSaved();
      onClose();
    } catch (err) {
      setError({ message: err instanceof Error ? err.message : "Could not remove the annotation.", stale: false });
    } finally {
      setBusy("");
    }
  }

  return (
    <Modal
      title={existing ? (canEdit ? "Edit row annotation" : "Row annotation") : "Annotate row"}
      icon="edit"
      subtitle={
        <span className="mono">
          {tableName}
          {keyText ? ` · ${keyText}` : ""}
          {Object.keys(rowKey).length > 3 ? ", …" : ""}
        </span>
      }
      size="lg"
      busy={!!busy}
      dirty={canEdit && dirty}
      onClose={onClose}
      footer={
        canEdit ? (
          <>
            {existing && (
              <button
                type="button"
                className="btn btn-ghost"
                style={{ marginRight: "auto", color: "var(--danger)" }}
                onClick={() => setConfirmDelete(true)}
                disabled={!!busy}
              >
                {busy === "delete" ? <Spinner size={13} /> : <Icon name="trash" size={14} />} Delete note
              </button>
            )}
            <button type="button" className="btn btn-ghost" onClick={onClose} disabled={!!busy}>
              Cancel
            </button>
            <button type="button" className="btn btn-primary" onClick={save} disabled={!!busy || !text.trim()}>
              {busy === "save" ? <Spinner size={13} /> : <Icon name="check" size={14} />}
              {busy === "save" ? " Saving…" : " Save annotation"}
            </button>
          </>
        ) : (
          <>
            <span className="foot-note">You need the annotation-edit role to change notes.</span>
            <button type="button" className="btn btn-ghost" onClick={onClose}>
              Close
            </button>
          </>
        )
      }
    >
      <div
        // Ctrl/⌘+Enter saves from the textarea, like the annotation editor.
        onKeyDown={(e) => {
          if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
            e.preventDefault();
            void save();
          }
        }}
      >
        {error && (
          <div className="inline-banner" role="alert">
            <Icon name="alert" size={15} />
            <span style={{ flex: 1 }}>{error.message}</span>
            {error.stale && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => {
                  onSaved();
                  onClose();
                }}
              >
                <Icon name="refresh" size={13} /> Reload rows
              </button>
            )}
          </div>
        )}

        <div className="modal-grid">
          {/* ── The note ─────────────────────────────────────────────────── */}
          <div className="form-section">
            <div className="form-section-title">Meaning</div>
            <div className="field">
              <div className="field-row">
                <label htmlFor="row-note">What does this row mean to the business?</label>
                <span className={`field-count${text.length > MAX_ANNOTATION_CHARS * 0.9 ? " near" : ""}`}>
                  {text.length.toLocaleString()} / {MAX_ANNOTATION_CHARS.toLocaleString()}
                </span>
              </div>
              <textarea
                id="row-note"
                data-autofocus
                className="input"
                value={text}
                disabled={!canEdit}
                maxLength={MAX_ANNOTATION_CHARS}
                rows={6}
                placeholder="e.g. This is what HR calls “sick leave” — use it for any medical-absence question."
                onChange={(e) => setText(e.target.value)}
                style={{ resize: "vertical" }}
              />
              <span className="field-hint">Write it the way people ask questions — SQL generation searches this text.</span>
            </div>
            <div className="field">
              <label>Also called</label>
              <ChipInput
                value={synonyms}
                onChange={setSynonyms}
                disabled={!canEdit}
                maxItems={20}
                placeholder="sick leave, medical leave…"
                ariaLabel="Synonyms"
              />
              <span className="field-hint">Other names people use for this value. Enter or comma adds one.</span>
            </div>
          </div>

          {/* ── The row itself ───────────────────────────────────────────── */}
          <div className="form-section">
            <div className="form-section-title">This row</div>
            <div className="kv-list">
              {columns.map((c, i) => {
                const v = values[i];
                return [
                  <div key={`k-${c.name}`} className="kv-key" title={c.type}>
                    {c.is_key && <Icon name="key" size={11} style={{ color: "var(--accent-text)" }} />}
                    {c.name}
                  </div>,
                  <div
                    key={`v-${c.name}`}
                    className="kv-val"
                    title={c.masked ? "Masked: you lack clearance for this column." : undefined}
                  >
                    {v === null || v === undefined ? <span className="faint">(null)</span> : String(v)}
                  </div>,
                ];
              })}
            </div>
            <span className="field-hint">
              <Icon name="key" size={10} /> marks the columns that identify this row.
            </span>
          </div>
        </div>
      </div>

      {confirmDelete && (
        <ConfirmModal
          title="Delete row annotation"
          message="SQL generation will stop using this note for the row. The row itself is not touched."
          confirmLabel="Delete note"
          onConfirm={remove}
          onCancel={() => setConfirmDelete(false)}
        />
      )}
    </Modal>
  );
}
