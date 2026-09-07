"use client";

/*
 * Schema Drift Detection — the review/reconcile UI for M2's Data Deviation
 * Detection (User Story 116892). Renders inside the Data Source page's
 * TableBrowserView as a peer tab of "Tables"/"Schema Discovery".
 *
 * Unlike Schema Discovery's per-candidate approve/reject queue (relationship
 * INFERENCE is genuinely uncertain), schema drift is a structural fact, not
 * a judgment call — so this tab has a single "Reconcile" action that applies
 * every detected deviation for the schema in one commit, rather than a
 * review queue. Two areas:
 *   1. Trigger card at top — run detect-deviations (a fast live-schema diff,
 *      not an LLM call, so no long-running-job UX is needed here).
 *   2. Diff view below — every new/dropped table/column and type change
 *      found, grouped by type, with a single "Reconcile" button that
 *      re-detects fresh and applies everything found.
 *
 * PERSISTENCE: the last detect/reconcile result is stored in localStorage
 * keyed by (datasource_id, schema), mirroring SchemaDiscoveryTab's
 * `lastResult` pattern, so it survives page reloads/tab switches without a
 * DB round-trip.
 */

import { useEffect, useState } from "react";
import useSWRMutation from "swr/mutation";

import Icon from "@/app/component/common/Icon";
import { post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import {
  postDetectDeviations,
  postMarkReviewed,
  postReconcileDeviations,
} from "@/config/url.config";
import type { DatasourceRecord, SchemaObject } from "@/lib/types/interface/features/datasource.interface";
import type {
  DeviationItem,
  DeviationReport,
  DriftSummaryResult,
  MarkReviewedPayload,
  MarkReviewedResult,
  ReconcileResult,
} from "@/lib/types/interface/features/annotation.interface";

interface Props {
  source: DatasourceRecord;
  schema: string;
  /**
   * Called after a successful reconcile so the parent can refresh the
   * per-table drift summary its grid renders from. Without this the Tables
   * tab keeps showing "Needs review" badges and the drift banner for changes
   * that were just applied, until a full page reload.
   */
  onReconciled?: () => void;
  /**
   * Persisted per-table drift state (needs_review/is_stale), fetched by the
   * parent via GET .../drift-summary — the SAME source the page-level
   * banner and the tab's pill count already use. Rendered as a "Pending
   * review" list independent of the ephemeral detect/reconcile diff below,
   * so clicking "Review drift" always shows the real backlog even if
   * nothing has been detected in this browser session yet (or the last
   * detect/reconcile correctly returned an empty live diff).
   */
  driftSummary?: DriftSummaryResult | null;
  /** Jump straight to a table's annotation view from the pending-review list. */
  onTableSelected?: (obj: SchemaObject) => void;
}

interface PersistedDrift {
  lastReport: DeviationReport | null;
  /** Set only right after a successful Reconcile — cleared by the next detect run. */
  lastReconcile: ReconcileResult | null;
}

const EMPTY_DRIFT: PersistedDrift = { lastReport: null, lastReconcile: null };

function storageKey(datasourceId: string, schema: string): string {
  return `insightx.deviation.lastRun.${datasourceId}.${schema}`;
}

function loadPersisted(key: string): PersistedDrift {
  if (typeof window === "undefined") return EMPTY_DRIFT;
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return EMPTY_DRIFT;
    const parsed = JSON.parse(raw) as Partial<PersistedDrift>;
    return {
      lastReport: parsed.lastReport ?? null,
      lastReconcile: parsed.lastReconcile ?? null,
    };
  } catch {
    return EMPTY_DRIFT;
  }
}

const SECTIONS: Array<{
  key: keyof Pick<
    DeviationReport,
    "new_tables" | "dropped_tables" | "new_columns" | "dropped_columns" | "type_changed"
  >;
  title: string;
  pillClass: string;
  sign: string;
}> = [
  { key: "new_tables", title: "New tables", pillClass: "pill-green", sign: "+" },
  { key: "dropped_tables", title: "Dropped tables", pillClass: "pill-red", sign: "−" },
  { key: "new_columns", title: "New columns", pillClass: "pill-green", sign: "+" },
  { key: "dropped_columns", title: "Dropped columns", pillClass: "pill-red", sign: "−" },
  { key: "type_changed", title: "Type changes", pillClass: "pill-amber", sign: "~" },
];

export default function SchemaDriftTab({
  source,
  schema,
  onReconciled,
  driftSummary,
  onTableSelected,
}: Props) {
  const key = storageKey(source.id, schema);

  const [persisted, setPersisted] = useState<PersistedDrift>(() => loadPersisted(key));

  useEffect(() => {
    setPersisted(loadPersisted(key));
  }, [key]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      window.localStorage.setItem(key, JSON.stringify(persisted));
    } catch {
      /* localStorage disabled or full — ignore */
    }
  }, [key, persisted]);

  const { lastReport, lastReconcile } = persisted;

  const { trigger: runDetect, isMutating: isDetecting } = useSWRMutation<
    DeviationReport,
    Error,
    string
  >(postDetectDeviations(source.id, schema), (url) => post<DeviationReport>(url));

  const { trigger: runReconcile, isMutating: isReconciling } = useSWRMutation<
    ReconcileResult,
    Error,
    string
  >(postReconcileDeviations(source.id, schema), (url) => post<ReconcileResult>(url));

  async function handleDetect() {
    try {
      const result = await runDetect();
      // A fresh scan supersedes any prior "Reconciled" summary.
      setPersisted({ lastReport: result, lastReconcile: null });
      if (result.total_count > 0) {
        toast.info(
          `Found ${result.total_count} schema change${result.total_count === 1 ? "" : "s"} — review below.`,
        );
      } else {
        toast.success("No schema drift detected — the data dictionary matches the live schema.");
      }
    } catch (exc) {
      toast.error(exc instanceof Error ? exc.message : "Detection failed.");
    }
  }

  const { trigger: runMarkReviewed, isMutating: isClearing } = useSWRMutation<
    MarkReviewedResult,
    Error,
    string,
    MarkReviewedPayload
  >(postMarkReviewed(source.id, schema), (url, { arg }) =>
    post<MarkReviewedResult, MarkReviewedPayload>(url, arg),
  );

  /**
   * Dismiss review flags.
   *
   * `tableName` omitted = the whole schema. This exists because clearing a
   * flag used to require opening a table and pressing "Save annotations" —
   * fine for one table, unusable for the 44 this schema had flagged.
   *
   * Acknowledges review state ONLY: nothing here re-scans, reconciles or
   * re-indexes, and stale/dropped items keep their own separate badge.
   */
  async function handleMarkReviewed(tableName?: string) {
    try {
      const result = await runMarkReviewed(
        tableName ? { table_names: [tableName] } : {},
      );
      onReconciled?.();
      const cleared = result.columns_cleared + result.tables_cleared;
      if (cleared === 0) {
        toast.info("Nothing to clear — no pending review flags here.");
      } else {
        toast.success(
          tableName
            ? `Marked ${tableName} reviewed.`
            : `Cleared ${cleared} review flag${cleared === 1 ? "" : "s"}.`,
        );
      }
    } catch (exc) {
      toast.error(exc instanceof Error ? exc.message : "Could not clear review flags.");
    }
  }

  async function handleReconcile() {
    try {
      const result = await runReconcile();
      // Render exactly what was applied (a fresh re-detection), not the
      // possibly-stale diff the admin was looking at a moment ago.
      setPersisted({ lastReport: result.applied, lastReconcile: result });
      onReconciled?.();
      toast.success(
        `Reconciled ${result.total_applied} change${result.total_applied === 1 ? "" : "s"}.`,
      );
    } catch (exc) {
      toast.error(exc instanceof Error ? exc.message : "Reconcile failed.");
    }
  }

  const isBusy = isDetecting || isReconciling || isClearing;
  const hasPendingDiff = !!lastReport && lastReport.total_count > 0 && !lastReconcile;

  // Same predicate datasource/page.tsx already uses for drift_table_count,
  // so the page banner, the tab pill, and this list never disagree.
  const pendingReviewTables = (driftSummary?.tables ?? []).filter(
    (t) =>
      t.needs_review ||
      t.needs_review_column_count > 0 ||
      t.is_stale ||
      t.stale_column_count > 0,
  );

  function openTable(tableName: string) {
    onTableSelected?.({
      name: tableName,
      type: "TABLE",
      column_count: 0,
      row_count: 0,
    });
  }

  return (
    <div className="fade-up">
      {/* ── Trigger card ────────────────────────────────────────────── */}
      <div
        className={"card card-pad" + (isDetecting ? " ai-border-wrapper" : "")}
        style={{ marginBottom: 16 }}
      >
        <div className="between" style={{ alignItems: "flex-start", gap: 16, flexWrap: "wrap" }}>
          <div style={{ flex: 1, minWidth: 260 }}>
            <h3 style={{ margin: 0, fontSize: 15, fontWeight: 600 }}>Schema Drift Detection</h3>
            <p className="muted" style={{ margin: "6px 0 0", fontSize: 12.5, lineHeight: 1.5 }}>
              Compare the live schema of <span className="mono">{schema}</span> against the stored
              data dictionary — new/dropped tables, new/dropped columns, and column type changes.
            </p>
          </div>
          <button className="btn btn-primary" onClick={handleDetect} disabled={isBusy}>
            <Icon name="refresh" size={14} />
            {isDetecting ? "Checking…" : "Check for schema changes"}
          </button>
        </div>
      </div>

      {/* ── Pending review — persisted state, independent of the ephemeral
          detect/reconcile diff below. Sourced from the SAME drift-summary
          data the page banner and this tab's own pill count use, so
          clicking "Review drift" always lands on the real backlog — even in
          a fresh tab/session where no detect has run yet, or right after a
          reconcile whose live diff is now correctly empty. ──────────────── */}
      {pendingReviewTables.length > 0 && (
        <div className="card card-pad" style={{ marginBottom: 16 }}>
          <div className="row" style={{ alignItems: "center", gap: 8, marginBottom: 10 }}>
            <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>Pending review</h3>
            <span className="pill pill-amber">{pendingReviewTables.length}</span>
            {/* Dismiss the whole backlog. The per-table action below is the
                precise tool; this is for the case where a scan flagged far
                more than a human will ever walk through one by one. */}
            <button
              type="button"
              className="btn btn-ghost"
              style={{ marginLeft: "auto", fontSize: 12.5 }}
              disabled={isBusy}
              onClick={() => void handleMarkReviewed()}
              title="Clear the review flag on every table in this schema. Does not re-scan, reconcile or re-index, and does not clear stale markers."
            >
              {isClearing ? "Clearing…" : "Mark all reviewed"}
            </button>
          </div>
          <div className="grid" style={{ gap: 6 }}>
            {pendingReviewTables.map((t) => (
              <div
                key={t.table_name}
                className="row"
                style={{
                  alignItems: "center",
                  gap: 8,
                  cursor: onTableSelected ? "pointer" : "default",
                }}
                onClick={onTableSelected ? () => openTable(t.table_name) : undefined}
              >
                <span className="mono" style={{ fontSize: 12.5, flex: 1 }}>
                  {t.table_name}
                </span>
                {t.is_stale && (
                  <span className="pill" style={{ fontSize: 10.5 }}>
                    Stale
                  </span>
                )}
                {t.stale_column_count > 0 && (
                  <span className="pill" style={{ fontSize: 10.5 }}>
                    {t.stale_column_count} stale col{t.stale_column_count === 1 ? "" : "s"}
                  </span>
                )}
                {(t.needs_review || t.needs_review_column_count > 0) && (
                  <>
                    <span className="pill pill-amber" style={{ fontSize: 10.5 }}>
                      Needs review
                      {t.needs_review_column_count > 0 ? ` (${t.needs_review_column_count})` : ""}
                    </span>
                    {/* stopPropagation: the whole row is a click target that
                        opens the table's annotations. */}
                    <button
                      type="button"
                      className="btn btn-ghost"
                      style={{ fontSize: 11, padding: "2px 8px" }}
                      disabled={isBusy}
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleMarkReviewed(t.table_name);
                      }}
                      title={`Clear the review flag on ${t.table_name}`}
                    >
                      Mark reviewed
                    </button>
                  </>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ── Reconcile summary — only right after a reconcile action ──── */}
      {lastReconcile && (
        <div
          className="card card-pad"
          style={{ marginBottom: 16, background: "var(--surface-2)" }}
        >
          <div className="row" style={{ alignItems: "center", gap: 8 }}>
            <span className="pill pill-green">
              <Icon name="check" size={13} /> Reconciled
            </span>
            <span className="faint" style={{ fontSize: 12.5 }}>
              {lastReconcile.total_applied} change{lastReconcile.total_applied === 1 ? "" : "s"}{" "}
              applied — dropped, retyped, or previously-removed items that came back are flagged{" "}
              <span className="pill pill-amber" style={{ fontSize: 10.5 }}>
                Needs review
              </span>{" "}
              in the table view. Newly discovered but previously-undocumented tables/columns were
              added without a review flag.
            </span>
          </div>
        </div>
      )}

      {/* ── Empty states ─────────────────────────────────────────────── */}
      {!lastReport && (
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="search" size={22} />
          </div>
          <h3>No scan yet</h3>
          <p>
            Click <b>Check for schema changes</b> above to compare{" "}
            <span className="mono">{schema}</span> against the live database.
          </p>
        </div>
      )}

      {lastReport && lastReport.total_count === 0 && (
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="check" size={22} />
          </div>
          <h3>All caught up</h3>
          <p>The data dictionary matches the live schema — no drift detected.</p>
        </div>
      )}

      {/* ── Diff view ────────────────────────────────────────────────── */}
      {lastReport && lastReport.total_count > 0 && (
        <>
          {SECTIONS.map((section) => (
            <DiffSection
              key={section.key}
              title={section.title}
              pillClass={section.pillClass}
              sign={section.sign}
              items={lastReport[section.key]}
              onOpenTable={onTableSelected ? openTable : undefined}
            />
          ))}

          {hasPendingDiff && (
            <div className="row" style={{ justifyContent: "flex-end", marginTop: 8 }}>
              <button className="btn btn-primary" onClick={handleReconcile} disabled={isBusy}>
                {isReconciling
                  ? "Reconciling…"
                  : `Reconcile ${lastReport.total_count} change${
                      lastReport.total_count === 1 ? "" : "s"
                    }`}
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function DiffSection({
  title,
  pillClass,
  sign,
  items,
  onOpenTable,
}: {
  title: string;
  pillClass: string;
  sign: string;
  items: DeviationItem[];
  /** Clicking a row jumps to that item's table in the schema browser — the
   *  same affordance the persisted "Pending review" list above already has,
   *  extended here so a just-applied change (e.g. a brand-new, previously-
   *  undocumented table, which never carries a needs_review flag and so
   *  never appears in that list) is still reachable right after Reconcile. */
  onOpenTable?: (tableName: string) => void;
}) {
  if (items.length === 0) return null;
  return (
    <div className="card card-pad" style={{ marginBottom: 12 }}>
      <div className="row" style={{ alignItems: "center", gap: 8, marginBottom: 10 }}>
        <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>{title}</h3>
        <span className={`pill ${pillClass}`}>{items.length}</span>
      </div>
      <div className="grid" style={{ gap: 6 }}>
        {items.map((item, i) => (
          <div
            key={`${item.table_name}.${item.column_name ?? ""}.${i}`}
            className="mono"
            style={{
              fontSize: 12.5,
              display: "flex",
              gap: 8,
              alignItems: "baseline",
              cursor: onOpenTable ? "pointer" : undefined,
            }}
            onClick={onOpenTable ? () => onOpenTable(item.table_name) : undefined}
          >
            <span className="faint" aria-hidden style={{ width: 12 }}>
              {sign}
            </span>
            <span>
              {item.table_name}
              {item.column_name ? <>.{item.column_name}</> : null}
            </span>
            {item.old_type && item.new_type && (
              <span className="faint">
                — {item.old_type} → {item.new_type}
              </span>
            )}
            {!item.old_type && item.new_type && <span className="faint">({item.new_type})</span>}
            {item.old_type && !item.new_type && <span className="faint">(was {item.old_type})</span>}
          </div>
        ))}
      </div>
    </div>
  );
}
