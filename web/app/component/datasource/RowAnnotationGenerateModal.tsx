"use client";

/*
 * RowAnnotationGenerateModal — "Generate with AI" for the rows of a declared
 * lookup table (2026-10-27). Opened from LookupDataGrid's toolbar.
 *
 * FLOW
 *   1. Options: skip rows that already have a note (default) or overwrite them.
 *   2. Generate: one streamed run (POST .../rows/generate, SSE) suggests an
 *      annotation + synonyms for every row, in batches. Each suggestion lands
 *      here as an editable DRAFT card the moment it arrives. Nothing is stored.
 *   3. Review: edit the text and synonyms, untick rows you don't want, filter.
 *   4. Save: the ticked drafts are saved ONE BY ONE through the ordinary
 *      `PUT .../rows` — the same path as a hand-written note, so each row is
 *      re-read live, embedded and stored, and a row that changed since the run
 *      fails with its own message (409) instead of attaching to the wrong row.
 *      Saved cards disappear; failed ones stay with their error.
 *
 * GOVERNANCE is the backend's job: the model (and therefore this list) only
 * ever sees strictly ungoverned columns; withheld ones are named in a note.
 * Closing with unsaved drafts asks "Discard changes?" (Modal `dirty`).
 */

import { useEffect, useMemo, useRef, useState } from "react";

import ChipInput from "@/app/component/common/ChipInput";
import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import Modal from "@/app/component/modal/Modal";
import { codeLookupRowAnnotations, postGenerateCodeLookupRows } from "@/config/url.config";
import type {
  CodeLookupSource,
  CodeRowAnnotation,
  GeneratedRowSuggestion,
  RowAnnotationPayload,
  RowGenerationStart,
} from "@/lib/types/interface/features/codeDomain.interface";
import { ApiError, put } from "@/lib/utils/fetch.utils";
import { postEventStream } from "@/lib/utils/sse.utils";
import { toast } from "@/lib/utils/toast.utils";

/** Mirrors schemas.MAX_ANNOTATION_CHARS on the backend. */
const MAX_ANNOTATION_CHARS = 2000;

/** One reviewable draft: the suggestion plus the steward's edits. */
interface Draft extends GeneratedRowSuggestion {
  keep: boolean;
  /** Set when saving this row failed; the card stays so it can be fixed. */
  error?: string;
}

type Phase = "options" | "generating" | "review" | "saving";

interface Props {
  datasourceId: string;
  source: CodeLookupSource;
  /** Mirrors the grid's "Declared row filters" checkbox. */
  applyFilters: boolean;
  canEdit: boolean;
  onClose: () => void;
  /** Called after at least one row was saved, so the grid and counts refresh. */
  onSaved: () => void;
}

export default function RowAnnotationGenerateModal({
  datasourceId,
  source,
  applyFilters,
  canEdit,
  onClose,
  onSaved,
}: Props) {
  const [phase, setPhase] = useState<Phase>("options");
  const [overwrite, setOverwrite] = useState(false);
  const [start, setStart] = useState<RowGenerationStart | null>(null);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [runError, setRunError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [saveProgress, setSaveProgress] = useState<{ done: number; total: number } | null>(null);

  // The stream cannot be aborted mid-flight (postEventStream has no signal);
  // once the dialog is closed, late events are simply ignored.
  const openRef = useRef(true);
  useEffect(
    () => () => {
      openRef.current = false;
    },
    [],
  );

  async function generate() {
    setPhase("generating");
    setDrafts([]);
    setWarnings([]);
    setRunError(null);
    setStart(null);
    setProgress(null);
    try {
      await postEventStream(
        postGenerateCodeLookupRows(datasourceId, source.id),
        { overwrite, apply_filters: applyFilters },
        (event, data) => {
          if (!openRef.current) return;
          if (event === "start") {
            setStart(data as RowGenerationStart);
            setProgress({ done: 0, total: (data as RowGenerationStart).to_generate });
          } else if (event === "row") {
            setDrafts((prev) => [...prev, { ...(data as GeneratedRowSuggestion), keep: true }]);
          } else if (event === "progress") {
            setProgress(data as { done: number; total: number });
          } else if (event === "warning") {
            setWarnings((prev) => [...prev, String(data?.message ?? data)]);
          } else if (event === "error") {
            setRunError(String(data?.message ?? "Generation failed"));
          }
        },
      );
    } catch (err) {
      if (openRef.current) setRunError(err instanceof Error ? err.message : "Generation failed");
    } finally {
      if (openRef.current) setPhase("review");
    }
  }

  function update(hash: string, patch: Partial<Draft>) {
    setDrafts((prev) => prev.map((d) => (d.row_key_hash === hash ? { ...d, ...patch, error: undefined } : d)));
  }

  /** Save every kept draft, sequentially (each PUT re-reads its row live). */
  async function saveKept() {
    const kept = drafts.filter((d) => d.keep && d.annotation.trim());
    if (!kept.length) return;
    setPhase("saving");
    setSaveProgress({ done: 0, total: kept.length });
    const saved = new Set<string>();
    const failed = new Map<string, string>();
    for (const [i, d] of kept.entries()) {
      try {
        await put<CodeRowAnnotation, RowAnnotationPayload>(codeLookupRowAnnotations(datasourceId, source.id), {
          row_key: d.row_key,
          annotation: d.annotation.trim(),
          synonyms: d.synonyms && d.synonyms.length ? d.synonyms : null,
        });
        saved.add(d.row_key_hash);
      } catch (err) {
        failed.set(
          d.row_key_hash,
          err instanceof ApiError && err.status === 409
            ? "This row changed in the database since the run — it was not saved."
            : err instanceof Error
              ? err.message
              : "Save failed",
        );
      }
      if (openRef.current) setSaveProgress({ done: i + 1, total: kept.length });
    }
    if (!openRef.current) return;
    setDrafts((prev) =>
      prev
        .filter((d) => !saved.has(d.row_key_hash))
        .map((d) => (failed.has(d.row_key_hash) ? { ...d, error: failed.get(d.row_key_hash) } : d)),
    );
    setSaveProgress(null);
    setPhase("review");
    if (saved.size) {
      onSaved();
      toast.success(`Saved ${saved.size} row annotation${saved.size === 1 ? "" : "s"}.`);
    }
    if (failed.size) toast.error(`${failed.size} row(s) could not be saved — see the cards marked in red.`);
    else if (saved.size && drafts.length === saved.size) onClose();
  }

  const needle = filter.trim().toLowerCase();
  const visible = useMemo(
    () =>
      drafts.filter(
        (d) =>
          !needle ||
          `${Object.values(d.values).join(" ")} ${d.annotation} ${(d.synonyms ?? []).join(" ")}`
            .toLowerCase()
            .includes(needle),
      ),
    [drafts, needle],
  );
  const keptCount = drafts.filter((d) => d.keep && d.annotation.trim()).length;
  const busy = phase === "generating" || phase === "saving";

  function setAll(on: boolean) {
    const hashes = new Set(visible.map((d) => d.row_key_hash));
    setDrafts((prev) => prev.map((d) => (hashes.has(d.row_key_hash) ? { ...d, keep: on } : d)));
  }

  const footer = (
    <>
      <button type="button" className="btn btn-ghost" onClick={onClose} disabled={busy}>
        {drafts.length ? "Cancel" : "Close"}
      </button>
      {phase === "options" ? (
        <button type="button" className="btn btn-primary" onClick={generate}>
          <Icon name="sparkle" size={14} /> Generate
        </button>
      ) : (
        <button
          type="button"
          className="btn btn-primary"
          onClick={saveKept}
          disabled={!canEdit || busy || keptCount === 0}
          title={canEdit ? undefined : "You need the annotation edit permission to save."}
        >
          {phase === "saving" ? (
            <>
              <Spinner size={12} /> Saving {saveProgress?.done ?? 0} / {saveProgress?.total ?? keptCount}…
            </>
          ) : (
            `Save ${keptCount} annotation${keptCount === 1 ? "" : "s"}`
          )}
        </button>
      )}
    </>
  );

  return (
    <Modal
      title="Generate row annotations with AI"
      icon="sparkle"
      subtitle={<span className="mono">{source.table_name}</span>}
      size="xl"
      footer={footer}
      onClose={onClose}
      busy={busy}
      dirty={drafts.length > 0}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        {phase === "options" && (
          <div className="form-section">
            <p className="muted" style={{ fontSize: 13, margin: 0 }}>
              The annotation model reads this table&apos;s rows and suggests what each row means, plus other names
              people use for it. Every suggestion is a <strong>draft</strong>: review and edit them here, then save
              the ones you keep. Nothing is stored until you press Save.
            </p>
            <p className="faint" style={{ fontSize: 12, margin: 0 }}>
              Only ungoverned columns are sent to the model — restricted, confidential and PII columns are never read.
              Up to 500 rows per run{applyFilters && source.row_filters.length ? ", with the declared row filters applied" : ""}.
            </p>
            <label className="row" style={{ gap: 6, alignItems: "center", fontSize: 13 }}>
              <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} />
              Also suggest for rows that already have an annotation (replaces it when saved)
            </label>
          </div>
        )}

        {phase !== "options" && start && (
          <div className="inline-banner info">
            <span>
              Read {start.rows_read.toLocaleString()} row(s)
              {start.truncated ? " (the table has more — run again after saving to continue)" : ""}
              {start.skipped_annotated ? ` · ${start.skipped_annotated} already annotated, skipped` : ""}
              {start.withheld_columns.length
                ? ` · ${start.withheld_columns.length} governed column(s) withheld from the model`
                : ""}
              .
            </span>
          </div>
        )}

        {phase === "generating" && progress && (
          <div className="row" style={{ gap: 8, alignItems: "center", fontSize: 13 }}>
            <Spinner size={14} />
            Suggesting… {progress.done.toLocaleString()} / {progress.total.toLocaleString()} rows
          </div>
        )}
        {phase === "generating" && !progress && (
          <div className="row faint" style={{ gap: 8, alignItems: "center", fontSize: 13 }}>
            <Spinner size={14} /> Reading {source.table_name}…
          </div>
        )}

        {runError && <div className="inline-banner">{runError}</div>}
        {warnings.map((w, i) => (
          <div key={i} className="inline-banner warn">
            {w}
          </div>
        ))}

        {phase === "review" && !runError && drafts.length === 0 && (
          <div className="card card-pad faint" style={{ textAlign: "center", fontSize: 13 }}>
            {start && start.to_generate === 0
              ? "Every row already has an annotation. Tick “also suggest for annotated rows” to regenerate them."
              : "No suggestions to review."}
          </div>
        )}

        {drafts.length > 0 && (
          <>
            <div className="row" style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <span className="pill pill-blue">AI · unsaved</span>
              <span className="faint" style={{ fontSize: 12 }}>
                {drafts.length} suggestion(s), {keptCount} ticked
              </span>
              <input
                className="input"
                placeholder="Filter values or text…"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
                style={{ padding: "6px 10px", flex: "1 1 200px" }}
                aria-label="Filter suggestions"
              />
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAll(true)} disabled={busy}>
                All
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAll(false)} disabled={busy}>
                None
              </button>
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {visible.map((d) => (
                <DraftCard
                  key={d.row_key_hash}
                  draft={d}
                  keyColumns={start?.key_columns ?? []}
                  disabled={busy || !canEdit}
                  onChange={(patch) => update(d.row_key_hash, patch)}
                />
              ))}
              {visible.length === 0 && (
                <div className="field-hint" style={{ padding: 12 }}>
                  No suggestion matches the filter.
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}

/** One row's draft: tick, the row's values, editable text and synonyms. */
function DraftCard({
  draft,
  keyColumns,
  disabled,
  onChange,
}: {
  draft: Draft;
  keyColumns: string[];
  disabled: boolean;
  onChange: (patch: Partial<Draft>) => void;
}) {
  const keys = new Set(keyColumns.map((k) => k.toUpperCase()));
  const entries = Object.entries(draft.values);
  return (
    <div
      className="card"
      style={{
        padding: 10,
        borderColor: draft.error ? "var(--danger)" : undefined,
        opacity: draft.keep ? 1 : 0.6,
      }}
    >
      <div className="row" style={{ gap: 10, alignItems: "flex-start" }}>
        <input
          type="checkbox"
          checked={draft.keep}
          disabled={disabled}
          onChange={(e) => onChange({ keep: e.target.checked })}
          style={{ marginTop: 4 }}
          aria-label="Keep this suggestion"
        />
        <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 6 }}>
          {/* The row: key columns first and bold, then the rest. */}
          <div className="mono" style={{ fontSize: 12, overflowWrap: "anywhere" }}>
            {[...entries.filter(([k]) => keys.has(k.toUpperCase())), ...entries.filter(([k]) => !keys.has(k.toUpperCase()))].map(
              ([k, v], i) => (
                <span key={k} style={{ marginRight: 10 }}>
                  {i > 0 && <span className="faint">· </span>}
                  <span className="faint">{k}=</span>
                  <span style={{ fontWeight: keys.has(k.toUpperCase()) ? 600 : 400 }}>{v ?? "(null)"}</span>
                </span>
              ),
            )}
          </div>
          {draft.existing && (
            <div className="faint" style={{ fontSize: 12 }}>
              Current note (replaced on save): {draft.existing}
            </div>
          )}
          <textarea
            className="input"
            value={draft.annotation}
            disabled={disabled}
            maxLength={MAX_ANNOTATION_CHARS}
            rows={2}
            onChange={(e) => onChange({ annotation: e.target.value })}
            style={{ resize: "vertical" }}
            aria-label="Suggested annotation"
          />
          <ChipInput
            value={draft.synonyms ?? []}
            onChange={(next) => onChange({ synonyms: next })}
            disabled={disabled}
            maxItems={20}
            placeholder="Also called…"
            ariaLabel="Synonyms"
          />
          {draft.error && (
            <span style={{ color: "var(--danger)", fontSize: 12 }}>
              <Icon name="alert" size={12} /> {draft.error}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
