"use client";

/**
 * component/insight/VersionDiff.tsx
 *
 * M5 — Insight History & Versioning (Feature 107129, Story 115256).
 *
 * The AC's original wording was "SQL diff". Reports don't have SQL — they
 * have an LLM-generated NARRATIVE SYNTHESIS. Diffing that satisfies the AC's
 * intent (show the reviewer what changed between two versions) without
 * introducing a field that doesn't exist.
 *
 * WORD-LEVEL, UNIFIED VIEW. The narrative is fully regenerated on every save
 * (the LLM doesn't edit sentences in place), so a naive line-level diff
 * usually finds no matching lines and degrades to "whole paragraph removed,
 * whole paragraph added" — a real diff, but not a useful one. Diffing at the
 * word level instead (see lib/utils/diff.utils.ts) finds the longest common
 * subsequence of words across the ENTIRE text, so unchanged sentences render
 * as plain text and only the words that actually differ are highlighted —
 * the "track changes" style readers already know from Word/Google Docs.
 *
 * "Report details" (below the narrative) surfaces every other data point the
 * two versions carry: title, conversation length (turn count), and file size
 * — not just a bare "turn_count (2 → 5)" line.
 *
 * NOT TRACKED PER VERSION, so not diffable here: which charts/visualizations
 * appear in the PDF. Each `insight_versions` row stores the narrative text
 * and a turn COUNT, not the individual turns/charts that made up that
 * version — keeping the row small and avoiding a second, drifting copy of
 * conversation data. The turn-count delta is the closest available signal
 * for "how much changed," and is called out explicitly below.
 *
 * Purely presentational — all diffing lives in lib/utils/diff.utils.ts, and
 * the version payloads arrive with the timeline's list response, so this
 * component fetches nothing.
 */

import { useMemo, useState } from "react";

import Icon from "@/app/component/common/Icon";
import {
  diffNarrativeWords,
  isUnchanged,
  summariseNarrativeDiff,
} from "@/lib/utils/diff.utils";
import type { WordDiffPart } from "@/lib/utils/diff.utils";
import type { InsightVersionSummary } from "@/lib/types/interface/features/insightVersion.interface";

interface VersionDiffProps {
  /** The lower version number — always treated as "before". */
  older: InsightVersionSummary;
  /** The higher version number — always treated as "after". */
  newer: InsightVersionSummary;
  onBack: () => void;
}

const PART_STYLES: Record<WordDiffType, React.CSSProperties> = {
  add: {
    background: "color-mix(in oklab, var(--success) 16%, transparent)",
    color: "var(--text)",
    textDecoration: "underline",
    textDecorationColor: "color-mix(in oklab, var(--success) 60%, transparent)",
    borderRadius: 2,
  },
  del: {
    background: "color-mix(in oklab, var(--danger) 13%, transparent)",
    color: "var(--text-muted)",
    textDecoration: "line-through",
    textDecorationColor: "color-mix(in oklab, var(--danger) 60%, transparent)",
    borderRadius: 2,
  },
  ctx: {},
};

type WordDiffType = WordDiffPart["type"];

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const mb = bytes / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${(bytes / 1024).toFixed(0)} KB`;
}

/** Signed, human-friendly byte delta, e.g. "+12 KB" / "-3 KB" / "no change". */
function formatByteDelta(deltaBytes: number): string {
  if (deltaBytes === 0) return "no change";
  const sign = deltaBytes > 0 ? "+" : "−";
  return `${sign}${formatBytes(Math.abs(deltaBytes))}`;
}

export default function VersionDiff({ older, newer, onBack }: VersionDiffProps) {
  const [showOlderFull, setShowOlderFull] = useState(false);
  const [showNewerFull, setShowNewerFull] = useState(false);

  const narrativeParts = useMemo(
    () => diffNarrativeWords(older.synthesis, newer.synthesis),
    [older.synthesis, newer.synthesis],
  );
  const stats = useMemo(() => summariseNarrativeDiff(narrativeParts), [narrativeParts]);

  const narrativeUnchanged = isUnchanged(older.synthesis, newer.synthesis);
  const bothEmpty = !older.synthesis && !newer.synthesis;

  const turnDelta = newer.turn_count - older.turn_count;
  const sizeDelta = newer.pdf_size_bytes - older.pdf_size_bytes;
  const titleChanged = older.title !== newer.title;

  return (
    <div>
      <div
        className="row"
        style={{ alignItems: "center", gap: 10, marginBottom: 16, flexWrap: "wrap" }}
      >
        <button className="btn btn-subtle btn-sm" onClick={onBack}>
          <Icon name="chevronL" size={13} /> Back to history
        </button>
        <strong style={{ fontSize: 13 }}>
          Comparing v{older.version_number} → v{newer.version_number}
        </strong>
      </div>

      {/* ── Narrative synthesis — word-level "track changes" diff ─────────── */}
      <section style={{ marginBottom: 22 }}>
        <div
          className="row"
          style={{ alignItems: "center", justifyContent: "space-between", marginBottom: 10, gap: 10, flexWrap: "wrap" }}
        >
          <h3 style={{ fontSize: 13, margin: 0 }}>What changed in the narrative</h3>
          {!bothEmpty && !narrativeUnchanged && (stats.wordsAdded > 0 || stats.wordsRemoved > 0) && (
            <span className="row" style={{ gap: 8 }}>
              {stats.wordsAdded > 0 && (
                <span className="pill pill-green">+{stats.wordsAdded} word{stats.wordsAdded === 1 ? "" : "s"}</span>
              )}
              {stats.wordsRemoved > 0 && (
                <span className="pill pill-red">
                  −{stats.wordsRemoved} word{stats.wordsRemoved === 1 ? "" : "s"}
                </span>
              )}
            </span>
          )}
        </div>

        {bothEmpty ? (
          <p style={{ fontSize: 12.5, color: "var(--text-muted)", margin: 0 }}>
            Neither version has a saved narrative to compare.
          </p>
        ) : narrativeUnchanged ? (
          <p style={{ fontSize: 12.5, color: "var(--text-muted)", margin: 0 }}>
            The narrative text is identical between these two versions — nothing to
            show here even though a new version was saved (see “Report details”
            below for what else may have changed).
          </p>
        ) : (
          <div
            style={{
              border: "1px solid var(--border-soft)",
              borderRadius: 10,
              padding: "14px 16px",
              background: "var(--surface)",
              fontSize: 13,
              lineHeight: 1.75,
              whiteSpace: "pre-wrap",
            }}
          >
            {narrativeParts.map((part, i) => (
              <span key={i} style={PART_STYLES[part.type]}>
                {part.text}
              </span>
            ))}
          </div>
        )}

        {!bothEmpty && (
          <div className="row" style={{ gap: 14, marginTop: 10, flexWrap: "wrap" }}>
            <button
              className="btn btn-ghost btn-sm"
              onClick={() => setShowOlderFull((v) => !v)}
              style={{ fontSize: 11.5, padding: "4px 8px" }}
            >
              <Icon name={showOlderFull ? "chevronD" : "chevronR"} size={11} />
              {showOlderFull ? "Hide" : "View"} v{older.version_number} in full
            </button>
            <button
              className="btn btn-ghost btn-sm"
              onClick={() => setShowNewerFull((v) => !v)}
              style={{ fontSize: 11.5, padding: "4px 8px" }}
            >
              <Icon name={showNewerFull ? "chevronD" : "chevronR"} size={11} />
              {showNewerFull ? "Hide" : "View"} v{newer.version_number} in full
            </button>
          </div>
        )}
        {showOlderFull && (
          <FullTextBlock label={`v${older.version_number} (before) — full text`} text={older.synthesis} />
        )}
        {showNewerFull && (
          <FullTextBlock label={`v${newer.version_number} (after) — full text`} text={newer.synthesis} />
        )}
      </section>

      {/* ── Everything else that can differ between two versions ──────────── */}
      <section>
        <h3 style={{ fontSize: 13, margin: "0 0 10px" }}>Report details</h3>
        <ul style={{ margin: 0, paddingLeft: 0, listStyle: "none", fontSize: 12.5, lineHeight: 1.9 }}>
          <li>
            <span style={{ color: "var(--text-faint)" }}>Conversation length: </span>
            <strong>{older.turn_count}</strong> turn{older.turn_count === 1 ? "" : "s"}
            <span style={{ color: "var(--text-faint)" }}> → </span>
            <strong>{newer.turn_count}</strong> turn{newer.turn_count === 1 ? "" : "s"}
            {turnDelta !== 0 && (
              <span style={{ color: turnDelta > 0 ? "var(--success)" : "var(--danger)", marginLeft: 6 }}>
                ({turnDelta > 0 ? "+" : ""}{turnDelta})
              </span>
            )}
          </li>
          <li>
            <span style={{ color: "var(--text-faint)" }}>Report file size: </span>
            <strong>{formatBytes(older.pdf_size_bytes)}</strong>
            <span style={{ color: "var(--text-faint)" }}> → </span>
            <strong>{formatBytes(newer.pdf_size_bytes)}</strong>
            <span style={{ color: sizeDelta === 0 ? "var(--text-faint)" : sizeDelta > 0 ? "var(--success)" : "var(--danger)", marginLeft: 6 }}>
              ({formatByteDelta(sizeDelta)})
            </span>
          </li>
          {titleChanged && (
            <li>
              <span style={{ color: "var(--text-faint)" }}>Title: </span>
              <span style={{ color: "var(--danger)" }}>{older.title}</span>
              <span style={{ color: "var(--text-faint)" }}> → </span>
              <span style={{ color: "var(--success)" }}>{newer.title}</span>
            </li>
          )}
        </ul>
        <p style={{ fontSize: 11.5, color: "var(--text-faint)", marginTop: 10, lineHeight: 1.6 }}>
          Charts and tables aren’t compared here — only the narrative text and
          the totals above are stored per version. Download each version’s PDF
          (from the History tab) to see its charts side by side.
        </p>
      </section>
    </div>
  );
}

function FullTextBlock({ label, text }: { label: string; text: string | null }) {
  return (
    <div style={{ marginTop: 10 }}>
      <div style={{ fontSize: 11, fontWeight: 700, color: "var(--text-faint)", marginBottom: 4 }}>
        {label}
      </div>
      <div
        style={{
          border: "1px solid var(--border-soft)",
          borderRadius: 8,
          padding: "10px 12px",
          background: "var(--surface)",
          fontSize: 12.5,
          lineHeight: 1.65,
          whiteSpace: "pre-wrap",
          color: "var(--text-muted)",
        }}
      >
        {text || "(no narrative saved for this version)"}
      </div>
    </div>
  );
}
