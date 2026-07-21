"use client";

/**
 * component/insight/InsightViewer.tsx
 *
 * M4 — US 111864: Insight List View & Chart Renderer.
 *
 * Renders one saved insight in full: title, datasource, the original NL
 * question, its chart or result table, the SQL that produced it, and a
 * "Re-run" action that re-executes the SQL live and refreshes the view.
 *
 * Deliberately reuses the SAME rendering building blocks the live chat
 * result bubble uses (VisualizationRenderer, SqlBlock) instead of building
 * new chart primitives — the visualization system is already implemented
 * project-wide; an insight is just a named, persisted snapshot of a chat
 * result, so it renders the same way one does.
 */

import { useEffect } from "react";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import SqlBlock from "@/app/component/insight/SqlBlock";
import VisualizationRenderer from "@/app/component/visualization/VisualizationRenderer";
import { del, get, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import {
  deleteInsight,
  getInsight,
  postInsightRerun,
} from "@/config/url.config";
import type {
  InsightDetail,
  InsightRerunResult,
} from "@/lib/types/interface/features/insight.interface";

interface InsightViewerProps {
  insightId: string;
  onClose: () => void;
  /** Called after the insight is deleted — parent should clear the ?insight= param. */
  onDeleted?: (insightId: string) => void;
}

function downloadSnapshotCSV(insight: InsightDetail) {
  const { columns, rows } = insight.result_schema;
  const header = columns.join(",");
  const body = rows
    .map((row) =>
      row
        .map((cell) => {
          const s = cell == null ? "" : String(cell);
          return s.includes(",") || s.includes('"')
            ? `"${s.replace(/"/g, '""')}"`
            : s;
        })
        .join(","),
    )
    .join("\n");
  const blob = new Blob([header + "\n" + body], { type: "text/csv" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${insight.title.replace(/[^a-z0-9]+/gi, "_").slice(0, 60) || "insight"}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

export default function InsightViewer({
  insightId,
  onClose,
  onDeleted,
}: InsightViewerProps) {
  // Disable retries: a failed load closes the drawer (see the effect below),
  // so retrying on a 404/network error would just fire that toast+onClose
  // repeatedly instead of once, the way the original single fetch did.
  const {
    data: insight,
    isLoading: loading,
    error,
    mutate: mutateInsight,
  } = useSWR<InsightDetail>(getInsight(insightId), get, {
    shouldRetryOnError: false,
  });

  useEffect(() => {
    if (error) {
      toast.error(
        error instanceof Error ? error.message : "Failed to load insight",
      );
      onClose();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [error]);

  const { trigger: triggerRerun, isMutating: rerunning } = useSWRMutation(
    insight ? postInsightRerun(insight.id) : null,
    (url: string) => post<InsightRerunResult>(url),
  );

  const { trigger: triggerDelete, isMutating: deleting } = useSWRMutation(
    insight ? deleteInsight(insight.id) : null,
    (url: string) => del(url),
  );

  async function handleRerun() {
    if (!insight) return;
    try {
      const fresh = await triggerRerun();
      if (fresh)
        mutateInsight(
          { ...insight, result_schema: fresh.result_schema },
          { revalidate: false },
        );
      toast.success("Insight refreshed with live data.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Re-run failed");
    }
  }

  async function handleDelete() {
    if (!insight) return;
    if (!window.confirm(`Delete "${insight.title}"? This cannot be undone.`))
      return;
    try {
      await triggerDelete();
      toast.success("Insight deleted.");
      onDeleted?.(insight.id);
      onClose();
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Failed to delete insight",
      );
    }
  }

  if (loading || !insight) {
    return (
      <div className="insight-body fade-up" style={{ padding: 24 }}>
        <div className="pill pill-blue">Loading insight…</div>
      </div>
    );
  }

  const { columns, rows, visualization, row_count, snapshot_truncated } =
    insight.result_schema;
  const showRawTable =
    columns.length > 0 && visualization?.vizType !== "data_table";

  return (
    <div className="insight-body fade-up">
      {/* Header */}
      <div
        className="row"
        style={{ alignItems: "flex-start", gap: 12, marginBottom: 4 }}
      >
        <button className="icon-btn" onClick={onClose} title="Back to chat">
          <Icon name="chevronL" size={18} />
        </button>
        <div style={{ flex: 1, minWidth: 0 }}>
          <h2
            style={{
              margin: 0,
              fontSize: 19,
              display: "flex",
              alignItems: "center",
              gap: 8,
            }}
          >
            <Icon name="star" size={17} />
            {insight.title}
          </h2>
          <div
            className="row"
            style={{ gap: 10, marginTop: 6, flexWrap: "wrap" }}
          >
            {insight.datasource_name && (
              <span className="pill pill-blue">
                <Icon name="database" size={11} /> {insight.datasource_name}
              </span>
            )}
            <span style={{ fontSize: 12, color: "var(--text-faint)" }}>
              Saved {new Date(insight.created_at).toLocaleString()}
            </span>
          </div>
        </div>
        <div className="toolbar" style={{ gap: 6 }}>
          <button
            className="btn btn-subtle btn-sm"
            onClick={handleRerun}
            disabled={rerunning}
          >
            <Icon name="refresh" size={13} />{" "}
            {rerunning ? "Running…" : "Re-run"}
          </button>
          <button
            className="btn btn-subtle btn-sm"
            onClick={handleDelete}
            disabled={deleting}
          >
            <Icon name="trash" size={13} /> Delete
          </button>
        </div>
      </div>

      {/* Original question */}
      <div className="insight-narrative">{insight.nl_query}</div>

      {snapshot_truncated && (
        <div className="pill pill-amber" style={{ marginBottom: 8 }}>
          Showing a saved preview ({rows.length.toLocaleString()} of{" "}
          {row_count.toLocaleString()} rows). Click Re-run for the full, live
          result.
        </div>
      )}

      {/* Visualization */}
      {visualization && <VisualizationRenderer {...visualization} />}

      {/* Result table */}
      {showRawTable && (
        <div className="insight-card">
          <div className="insight-card-head">
            <Icon name="table" />
            Result set
            <span className="pill" style={{ marginLeft: 8 }}>
              {row_count.toLocaleString()} rows
            </span>
            <div className="toolbar" style={{ marginLeft: "auto" }}>
              <button
                className="icon-btn"
                title="Download CSV"
                onClick={() => downloadSnapshotCSV(insight)}
              >
                <Icon name="download" size={15} />
              </button>
            </div>
          </div>
          <div
            className="insight-table"
            style={{ maxHeight: 380, overflowY: "auto" }}
          >
            <table>
              <thead>
                <tr>
                  {columns.map((c, i) => (
                    <th key={i}>{c}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, 200).map((row, i) => (
                  <tr key={i}>
                    {row.map((cell, j) => (
                      <td key={j}>{cell == null ? "—" : String(cell)}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            {rows.length > 200 && (
              <div
                style={{
                  padding: "8px 12px",
                  fontSize: 12,
                  color: "var(--text-faint)",
                }}
              >
                Showing first 200 of {row_count.toLocaleString()} rows.
              </div>
            )}
          </div>
        </div>
      )}

      {/* SQL block */}
      <SqlBlock sql={insight.sql} />

      {/* Meta row */}
      <div className="insight-meta">
        <span>
          <Icon name="table" size={13} /> {row_count.toLocaleString()} rows
        </span>
        <span>
          <Icon name="chart" size={13} />{" "}
          {insight.chart_type.replace(/_/g, " ")}
        </span>
      </div>
    </div>
  );
}
