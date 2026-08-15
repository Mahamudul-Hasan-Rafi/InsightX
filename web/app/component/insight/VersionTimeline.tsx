"use client";

/**
 * component/insight/VersionTimeline.tsx
 *
 * M5 — Insight History & Versioning (Feature 107129, Stories 115256 + 115257).
 *
 * Story 115256's acceptance criteria, one by one:
 *   • "vertical timeline of versions (newest first)"        → the list below
 *   • "version number, author name/avatar, relative
 *      timestamp, one-line change summary"                  → each entry
 *   • "Clicking two versions (checkbox select) enables a
 *      'Compare' button"                                    → selection state
 *   • "Timeline paginates at 20 versions per page"          → PAGE_SIZE
 *
 * Story 115257 adds the Restore action, with its required confirmation dialog.
 *
 * Each version row also gets a Download button — a version is a self-contained
 * PDF, so being able to grab an older one without restoring it first is the
 * whole point of history.
 *
 * The comparison itself is rendered by VersionDiff — this component only owns
 * the list, the selection, and the restore action. Version-list responses
 * already carry each version's full narrative synthesis, so opening a
 * comparison needs no further fetching.
 */

import { useMemo, useState } from "react";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import {
  getInsightVersions,
  postInsightVersionRestore,
} from "@/config/url.config";
import { get, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import type {
  InsightVersionListResult,
  InsightVersionSummary,
} from "@/lib/types/interface/features/insightVersion.interface";

import VersionDiff from "./VersionDiff";

/** Story 115256: "Timeline paginates at 20 versions per page". */
const PAGE_SIZE = 20;

interface VersionTimelineProps {
  insightId: string;
  /** The insight's current head version, badged in the list. */
  currentVersion: number;
  /** Called after a successful restore so the parent can refresh the insight. */
  onRestored: () => void;
}

/**
 * Relative timestamp, hand-rolled.
 *
 * The repo has no date library (no date-fns, no dayjs) and deliberately does
 * this inline elsewhere — see Modals.tsx's `timeAgo` and Sidebar.tsx's
 * `groupConversationsByDay`. Matching that rather than adding a dependency
 * for one label.
 */
function timeAgo(iso: string): string {
  const then = new Date(iso).getTime();
  const seconds = Math.floor((Date.now() - then) / 1000);
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  return new Date(iso).toLocaleDateString();
}

/** Two-letter avatar from a display name, matching Modals.tsx's `initials`. */
function initials(name: string | null): string {
  if (!name) return "?";
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const mb = bytes / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${(bytes / 1024).toFixed(0)} KB`;
}

export default function VersionTimeline({
  insightId,
  currentVersion,
  onRestored,
}: VersionTimelineProps) {
  const [page, setPage] = useState(0);
  // The version awaiting restore confirmation.
  const [pendingRestore, setPendingRestore] =
    useState<InsightVersionSummary | null>(null);
  // Full version OBJECTS, captured at selection time — not just version
  // numbers looked up against `versions` (the current SWR page only). A
  // number-plus-lookup design silently drops a selection the moment the
  // reviewer pages away from it (the page-1 selection isn't in page 2's
  // `versions` array to look up), while the header badge (raw
  // `selected.length`) still claims "2 selected" with Compare mysteriously
  // staying disabled. Holding the object itself means a selection survives
  // paging regardless of which page is currently loaded.
  const [selected, setSelected] = useState<InsightVersionSummary[]>([]);
  const [comparing, setComparing] = useState(false);

  const listKey = getInsightVersions(insightId, PAGE_SIZE, page * PAGE_SIZE);
  const {
    data,
    isLoading,
    mutate: refreshVersions,
  } = useSWR<InsightVersionListResult>(listKey, get);

  // Keyed on a constant string, not the URL: the restore URL varies per
  // invocation (it embeds the version number). Same pattern as the
  // "insight-delete" / "load-conversation" mutations elsewhere.
  const { trigger: triggerRestore, isMutating: restoring } = useSWRMutation(
    "insight-version-restore",
    (_key: string, { arg }: { arg: number }) =>
      post(postInsightVersionRestore(insightId, arg)),
  );

  const versions = useMemo(() => data?.items ?? [], [data]);
  const total = data?.total ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  const selectedVersions = useMemo(
    () =>
      // Ascending, so the diff always reads older → newer regardless of
      // which checkbox the user ticked first.
      [...selected].sort((a, b) => a.version_number - b.version_number),
    [selected],
  );

  function toggleSelect(version: InsightVersionSummary) {
    setSelected((prev) => {
      const already = prev.some(
        (v) => v.version_number === version.version_number,
      );
      if (already)
        return prev.filter((v) => v.version_number !== version.version_number);
      // Cap at two: a side-by-side comparison has exactly two sides. Ticking a
      // third drops the oldest selection rather than silently doing nothing.
      if (prev.length >= 2) return [prev[1], version];
      return [...prev, version];
    });
  }

  async function doRestore(version: InsightVersionSummary) {
    setPendingRestore(null);
    try {
      await triggerRestore(version.version_number);
      toast.success(`Restored to version ${version.version_number}.`);
      setSelected([]);
      setComparing(false);
      await refreshVersions();
      onRestored();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Restore failed.");
    }
  }

  function handleDownloadVersion(version: InsightVersionSummary) {
    // Use the fresh per-version pre-signed URL the list response gave us —
    // avoids a follow-up round trip and matches how InsightViewer downloads
    // the head PDF.
    const a = document.createElement("a");
    a.href = version.pdf_download_url;
    a.download = version.pdf_filename;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.click();
  }

  if (isLoading) {
    return (
      <div style={{ padding: 24 }}>
        <span className="pill pill-blue">
          <Spinner size={11} style={{ margin: 0 }} />
          Loading history…
        </span>
      </div>
    );
  }

  if (!versions.length) {
    return (
      <div
        style={{ padding: 32, textAlign: "center", color: "var(--text-muted)" }}
      >
        <p style={{ margin: 0, fontSize: 13.5 }}>No version history yet.</p>
      </div>
    );
  }

  if (comparing && selectedVersions.length === 2) {
    return (
      <VersionDiff
        older={selectedVersions[0]}
        newer={selectedVersions[1]}
        onBack={() => setComparing(false)}
      />
    );
  }

  return (
    <div>
      {/* Compare bar — only meaningful once two are picked. */}
      <div
        className="row"
        style={{
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 14,
          gap: 10,
          flexWrap: "wrap",
        }}
      >
        <span style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
          {total} version{total === 1 ? "" : "s"}
          {selected.length > 0 && ` · ${selected.length} selected`}
        </span>
        <button
          className="btn btn-subtle btn-sm"
          disabled={selectedVersions.length !== 2}
          onClick={() => setComparing(true)}
          title={
            selectedVersions.length === 2
              ? "Compare the two selected versions"
              : "Select exactly two versions to compare"
          }
        >
          <Icon name="chart" size={13} /> Compare
        </button>
      </div>

      {/* The timeline itself — newest first, per the AC. */}
      <ol style={{ listStyle: "none", margin: 0, padding: 0 }}>
        {versions.map((version, index) => {
          const isHead = version.version_number === currentVersion;
          const isSelected = selected.some(
            (v) => v.version_number === version.version_number,
          );
          return (
            <li
              key={version.id}
              style={{
                display: "flex",
                gap: 12,
                padding: "12px 0",
                borderTop:
                  index === 0 ? "none" : "1px solid var(--border-soft)",
              }}
            >
              <input
                type="checkbox"
                checked={isSelected}
                onChange={() => toggleSelect(version)}
                aria-label={`Select version ${version.version_number} for comparison`}
                style={{ marginTop: 4, flexShrink: 0, cursor: "pointer" }}
              />

              {/* Author avatar */}
              <div
                aria-hidden
                title={version.created_by_name ?? version.created_by}
                style={{
                  width: 30,
                  height: 30,
                  borderRadius: "50%",
                  background: "var(--surface-2)",
                  display: "grid",
                  placeItems: "center",
                  fontSize: 11,
                  fontWeight: 700,
                  flexShrink: 0,
                  color: "var(--text-muted)",
                }}
              >
                {initials(version.created_by_name)}
              </div>

              <div style={{ flex: 1, minWidth: 0 }}>
                <div
                  className="row"
                  style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}
                >
                  <strong style={{ fontSize: 13 }}>
                    v{version.version_number}
                  </strong>
                  {isHead && <span className="pill pill-green">Current</span>}
                  <span style={{ fontSize: 12, color: "var(--text-faint)" }}>
                    {version.created_by_name ?? version.created_by} ·{" "}
                    <span title={new Date(version.created_at).toLocaleString()}>
                      {timeAgo(version.created_at)}
                    </span>
                  </span>
                </div>
                <div
                  style={{
                    fontSize: 12.5,
                    color: "var(--text-muted)",
                    marginTop: 3,
                  }}
                >
                  {version.change_summary ?? "—"}
                </div>
                <div
                  style={{
                    fontSize: 11.5,
                    color: "var(--text-faint)",
                    marginTop: 2,
                  }}
                >
                  {version.title} · {formatBytes(version.pdf_size_bytes)}
                </div>
              </div>

              <div
                className="toolbar"
                style={{ gap: 6, flexShrink: 0, alignSelf: "flex-start" }}
              >
                <button
                  className="btn btn-subtle btn-sm"
                  onClick={() => handleDownloadVersion(version)}
                  title={`Download the PDF of version ${version.version_number}`}
                >
                  <Icon name="download" size={13} /> Download
                </button>
                {/* Restoring the head is a no-op, so it isn't offered. */}
                {!isHead && (
                  <button
                    className="btn btn-subtle btn-sm"
                    disabled={restoring}
                    onClick={() => setPendingRestore(version)}
                  >
                    <Icon name="history" size={13} /> Restore
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ol>

      {pageCount > 1 && (
        <div
          className="row"
          style={{
            justifyContent: "center",
            gap: 10,
            marginTop: 16,
            alignItems: "center",
          }}
        >
          <button
            className="btn btn-subtle btn-sm"
            disabled={page === 0}
            onClick={() => setPage((p) => Math.max(0, p - 1))}
          >
            <Icon name="chevronL" size={13} /> Previous
          </button>
          <span style={{ fontSize: 12, color: "var(--text-faint)" }}>
            Page {page + 1} of {pageCount}
          </span>
          <button
            className="btn btn-subtle btn-sm"
            disabled={page >= pageCount - 1}
            onClick={() => setPage((p) => p + 1)}
          >
            Next <Icon name="chevronR" size={13} />
          </button>
        </div>
      )}

      {/* `primary`, not `danger` — restore is append-only: it publishes
          v{n+1} pointing at the old PDF and leaves every existing version
          intact, so this is a "proceed?", not a "you can't take this back". */}
      {pendingRestore && (
        <ConfirmModal
          title={`Restore version ${pendingRestore.version_number}`}
          message="This becomes the report's new current version. Nothing is lost — the state you have now is kept as its own version, so you can undo this straight afterwards."
          confirmLabel="Restore"
          variant="primary"
          onConfirm={() => doRestore(pendingRestore)}
          onCancel={() => setPendingRestore(null)}
        />
      )}
    </div>
  );
}
