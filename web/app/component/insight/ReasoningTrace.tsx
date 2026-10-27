"use client";

/**
 * ReasoningTrace.tsx
 * ──────────────────
 * U1 — live "thinking" trace for a chat turn, in the style of ChatGPT / Grok.
 *
 * Renders the `step` socket events emitted by the backend
 * (api/app/modules/chat/reasoning_steps.py). Each event is one LangGraph node
 * visit, so a retry cycle naturally appears as a second visit to the same node
 * — which is what makes the pipeline's self-correction legible instead of
 * looking like a hang.
 *
 * INTERACTION MODEL (why it looks the way it does)
 * ────────────────────────────────────────────────
 * The first version rendered every step as a finished checkmark the instant it
 * arrived, which read as a static list appearing out of nowhere — it gave no
 * sense that anything was happening between steps, which is precisely the gap
 * a reasoning trace exists to fill.
 *
 * So the CURRENT step is treated differently from completed ones:
 *   - it shows a spinning ring, not a checkmark
 *   - its label carries a shimmer sweep (the "thinking" affordance ChatGPT and
 *     Grok both use) and a blinking caret
 *   - completed steps above it dim back to a quiet checkmark
 *   - new steps slide in rather than pop, so the eye can follow the sequence
 *
 * All animation is inline CSS keyframes: this component must work regardless of
 * whether the host page's Tailwind build includes any given animate-* utility.
 */

import { useEffect, useRef, useState } from "react";

export interface ReasoningStep {
  seq: number;
  id: string;
  node: string;
  label: string;
  status: "ok" | "retry" | "error";
  attempt: number;
  detail: string;
  /**
   * Label of the step the backend expects to run next, "" when nothing does.
   * Optional because a turn REPLAYED from before this field existed has no
   * `next` — those fall back to NEXT_STEP below.
   */
  next?: string;
}

/**
 * What the pipeline does NEXT after each node.
 *
 * LangGraph's `astream` only yields when a node FINISHES, so during a slow node
 * — SQL generation against a cloud reasoning model runs 20-60s — no event
 * arrives and the trace would sit frozen on the previously-completed step. That
 * is exactly the dead air the old separate "Generating SQL…" spinner was papering
 * over, and why the two together looked disjointed.
 *
 * So we render a PREDICTED in-flight row for the node we know must be running.
 * It is drawn as pending (spinner + shimmer) and never as complete, and it is
 * replaced by the real event the moment it lands. A wrong prediction is
 * self-correcting and costs nothing; the alternative is a UI that looks hung.
 *
 * THE BACKEND NOW SENDS THIS as `step.next`, and that is the source of truth —
 * see api/app/modules/chat/reasoning_steps.py::_next_label. This map is only the
 * fallback for a turn replayed from before that field existed.
 *
 * It is kept rather than deleted, but do NOT extend it: it cannot be right. The
 * graph FORKS on route after the classifier, and a static map has to pick one
 * branch. This one picked the SQL branch, so every conversational turn — where
 * `context_loader` never runs at all — sat spinning on "Opening the datasource"
 * until chat_node finished. Only the backend knows the route when the step is
 * emitted, which is why the prediction moved there.
 */
const NEXT_STEP: Record<string, string> = {
  context_loader:    "Searching the schema for relevant tables",
  table_selector:    "Working out the SQL",
  retrieval_sufficiency: "Working out the SQL",
  sql_generator:     "Making sure it only reads data",
  safety_validator:  "Checking the columns and syntax exist",
  syntax_validator:  "Re-reading it against what you asked",
  semantic_critic:   "Querying the database",
  sql_executor:      "Making sense of the results",
};

/**
 * The in-flight label for a step, or "" when nothing follows it.
 *
 * `next` is authoritative INCLUDING when it is the empty string — that is the
 * backend saying "this turn is over, draw no pending row". `??` (not `||`) is
 * what preserves that: `||` would treat "" as absent and fall back to the map,
 * reinstating the phantom row on exactly the terminal steps.
 */
function nextLabel(step: ReasoningStep): string {
  return step.next ?? NEXT_STEP[step.node] ?? "";
}

interface Props {
  steps: ReasoningStep[];
  /** True while the turn is still streaming — drives auto-expand + live step. */
  running: boolean;
}

const CSS = `
@keyframes rt-shimmer { 0% { background-position: 200% 0; } 100% { background-position: -200% 0; } }
@keyframes rt-spin    { to { transform: rotate(360deg); } }
@keyframes rt-blink   { 0%,49% { opacity: 1; } 50%,100% { opacity: 0; } }
@keyframes rt-in      { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: none; } }
.rt-row      { animation: rt-in .22s ease-out both; }
/* Matches the app's existing ".thinking .dots" affordance rather than
   introducing a second, competing "loading" language. */
@keyframes rt-dot { 0%,80%,100% { opacity: .25; } 40% { opacity: 1; } }
.rt-live  { color: var(--text); }
.rt-dots  { display: inline-flex; gap: 3px; margin-left: 6px; vertical-align: middle; }
.rt-dots i { width: 4px; height: 4px; border-radius: 999px; background: var(--accent);
             display: block; animation: rt-dot 1.4s infinite ease-in-out both; }
.rt-dots i:nth-child(2) { animation-delay: .16s; }
.rt-dots i:nth-child(3) { animation-delay: .32s; }
.rt-spin     { animation: rt-spin .9s linear infinite; }
.rt-caret    { animation: rt-blink 1s step-end infinite; }
`;

function StepIcon({
  status, live,
}: { status: ReasoningStep["status"]; live: boolean }) {
  const box: React.CSSProperties = {
    width: 16, height: 16, flexShrink: 0, display: "inline-flex",
    alignItems: "center", justifyContent: "center", borderRadius: 999,
    fontSize: 10, fontWeight: 700, marginTop: 2,
  };
  // The step currently executing: a spinner, never a checkmark. Marking work
  // "done" before it is done is the thing that made the old version feel fake.
  if (live) {
    return (
      <span style={box} aria-label="in progress">
        <span
          className="rt-spin"
          style={{
            width: 11, height: 11, borderRadius: 999,
            border: "2px solid var(--accent)", borderTopColor: "transparent",
            display: "block",
          }}
        />
      </span>
    );
  }
  if (status === "error")
    return <span style={{ ...box, background: "var(--danger-soft)", color: "var(--danger)" }} aria-label="failed">!</span>;
  if (status === "retry")
    return <span style={{ ...box, background: "var(--warn-soft)", color: "var(--warn)" }} aria-label="corrected">↻</span>;
  return <span style={{ ...box, background: "var(--accent-soft)", color: "var(--accent)" }} aria-label="done">✓</span>;
}

export default function ReasoningTrace({ steps, running }: Props) {
  // `open === null` means "follow `running`" — expanded live, collapsed once
  // finished — while still letting an explicit user toggle win and persist.
  const [open, setOpen] = useState<boolean | null>(null);
  const expanded = open ?? running;
  const listRef = useRef<HTMLOListElement>(null);

  // Keep the newest step in view as the trace grows.
  useEffect(() => {
    if (expanded && running && listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [steps.length, expanded, running]);

  if (steps.length === 0) return null;

  const corrections = steps.filter((s) => s.status === "retry").length;
  const failed = steps.some((s) => s.status === "error");
  const last = steps[steps.length - 1];

  // What is running right now = the predicted next step if we have one,
  // otherwise the most recent event. Using `last.label` alone showed the step
  // that just COMPLETED, so the header and the spinning row disagreed
  // ("Re-reading it against what you asked" while the list showed
  // "Querying the database" in progress).
  const inFlight = nextLabel(last) || last?.label || "Thinking";

  const summary = running
    ? inFlight
    : failed
    ? "Could not complete this query"
    : corrections > 0
    ? `Thought through ${steps.length} steps · self-corrected ${corrections}×`
    : `Thought through ${steps.length} steps`;

  return (
    <div
      style={{
        marginBottom: 8, borderRadius: 10, fontSize: 13,
        border: "1px solid var(--border)",
        background: "var(--surface-2)",
      }}
    >
      <style>{CSS}</style>

      <button
        type="button"
        onClick={() => setOpen(!expanded)}
        aria-expanded={expanded}
        style={{
          display: "flex", alignItems: "center", gap: 8, width: "100%",
          padding: "8px 12px", background: "none", border: "none",
          cursor: "pointer", textAlign: "left",
          color: "var(--text-faint)",
        }}
      >
        <span
          style={{
            fontSize: 10, transition: "transform .15s ease",
            transform: expanded ? "rotate(90deg)" : "none",
          }}
        >
          ▶
        </span>
        {/* While running the summary itself shimmers, so the panel reads as
            alive even when a single slow node (SQL generation) is running for
            tens of seconds without emitting anything new. */}
        <span className={running ? "rt-live" : undefined}>{summary}</span>
        {running && <span className="rt-dots"><i /><i /><i /></span>}
        {!running && corrections > 0 && (
          <span
            style={{
              marginLeft: "auto", borderRadius: 999, padding: "1px 8px",
              fontSize: 11, background: "var(--warn-soft)", color: "var(--warn)",
            }}
          >
            {corrections} correction{corrections > 1 ? "s" : ""}
          </span>
        )}
      </button>

      {expanded && (
        <ol
          ref={listRef}
          style={{
            borderTop: "1px solid var(--border)",
            padding: "6px 12px", margin: 0, listStyle: "none",
            maxHeight: 260, overflowY: "auto",
          }}
        >
          {steps.map((s, i) => {
            // Only the final step is "live", and only while the turn runs.
            // If a predicted row is showing, the last REAL step is already
            // finished — don't spin two rows at once.
            const live =
              running && i === steps.length - 1 && !nextLabel(s);
            return (
              <li
                key={s.seq}
                className="rt-row"
                style={{ display: "flex", gap: 8, padding: "3px 0" }}
              >
                <StepIcon status={s.status} live={live} />
                <div style={{ minWidth: 0 }}>
                  <span
                    className={live ? "rt-live" : undefined}
                    style={{
                      // Completed steps recede so the active one leads the eye.
                      color: live ? undefined : "var(--text)",
                      opacity: live ? 1 : 0.85,
                    }}
                  >
                    {s.label}
                  </span>
                  {s.attempt > 1 && (
                    <span style={{ marginLeft: 6, fontSize: 11, color: "var(--warn)" }}>
                      · attempt {s.attempt}
                    </span>
                  )}
                  {s.detail && (
                    <div
                      title={s.detail}
                      style={{
                        fontSize: 11, color: "var(--text-faint)",
                        whiteSpace: "nowrap", overflow: "hidden",
                        textOverflow: "ellipsis", maxWidth: 460,
                      }}
                    >
                      {s.detail}
                    </div>
                  )}
                </div>
              </li>
            );
          })}

          {/* Predicted next step — pending, never complete. See NEXT_STEP. */}
          {running && nextLabel(last) && (
            <li
              className="rt-row"
              style={{ display: "flex", gap: 8, padding: "3px 0" }}
            >
              <StepIcon status="ok" live />
              <div style={{ minWidth: 0 }}>
                <span className="rt-live">{nextLabel(last)}</span>
              </div>
            </li>
          )}
        </ol>
      )}
    </div>
  );
}
