"use client";

/*
 * Schema Discovery — the human-review side of the schema-matching
 * pipeline (api/app/modules/knowledge_graph). Renders inside the Data
 * Source page's TableBrowserView as a peer tab of "Tables". Two areas:
 *   1. Trigger card at top — run the discovery pipeline for this
 *      datasource's default_schema. Long-running (embedding + live-data
 *      containment verification, typically minutes).
 *   2. Review queue below — every value-overlap-verified candidate
 *      currently awaiting a human approve/reject decision, ranked by
 *      containment strength. Approve writes into table_relationships
 *      (and gets picked up by the live SQL-generation pipeline on its
 *      next index run); reject discards.
 *
 * PERSISTENCE (v3):
 *   The "Last run" statistics card and the user's own approved/rejected
 *   counters are stored in localStorage keyed by (datasource_id, schema)
 *   so they survive page reloads and tab switches without needing a DB
 *   round-trip. Discovery runs relatively rarely and its stats are
 *   session-facing — losing them on refresh was annoying, storing them
 *   server-side is overkill. localStorage strikes the right balance.
 *
 * PAGINATION (v4 — server-side):
 *   Review queue paginates 10 per page with First/Prev/pages/Next/Last
 *   controls — same PAGE_SIZE and pattern the Tables tab already uses
 *   in TableBrowserView, so a reviewer switching between the two tabs
 *   sees identical navigation. Pagination is now driven by limit/offset
 *   query params (GET /{ds_id}/candidates?...&limit=&offset=), mapped to
 *   SQL LIMIT/OFFSET on the backend — only the current page's JSON
 *   crosses the wire, not the whole queue. (v3 fetched every verified
 *   candidate up front and paginated with Array.slice() client-side,
 *   which meant a schema with hundreds of candidates re-transferred the
 *   entire queue on every SWR re-fetch, e.g. after each approve/reject.)
 *
 * SEARCH (v5 — also server-side, for the same reason):
 *   Because only one page is ever in memory, a client-side filter would
 *   silently miss every match on pages 2..N while the pager kept reporting
 *   the unfiltered server total. The debounced term goes into the SWR key
 *   and reaches the backend as `&search=`, which applies it to BOTH the page
 *   and the count so the pager and the "Showing X-Y of Z" label stay honest.
 */

import { useEffect, useState } from "react";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import { get, post } from "@/lib/utils/fetch.utils";
import { pollJob, type JobAccepted } from "@/lib/utils/job.utils";
import { toast } from "@/lib/utils/toast.utils";
import {
  getKGCandidates,
  postKGApproveCandidate,
  postKGDiscover,
  postKGRejectCandidate,
  getKGDiscoverJob,
} from "@/config/url.config";
import type { DatasourceRecord } from "@/lib/types/interface/features/datasource.interface";
import type {
  CandidateItem,
  CandidateListResult,
  DiscoveryPayload,
  DiscoveryResult,
  ReviewDecisionResult,
} from "@/lib/types/interface/features/knowledgeGraph.interface";

interface Props {
  source: DatasourceRecord;
  schema: string;
}

/**
 * Shape stored in localStorage per (datasource, schema). Extending this
 * later (e.g. to remember which page the reviewer was on) is safe as
 * long as the loader tolerates missing fields — see `loadPersisted`
 * below, which defaults each field defensively.
 */
interface PersistedStats {
  lastResult: DiscoveryResult | null;
  /** Count of pairs the reviewer approved SINCE the last discovery run. Resets on re-run. */
  approvedCount: number;
  /** Count of pairs the reviewer rejected SINCE the last discovery run. Resets on re-run. */
  rejectedCount: number;
}

const EMPTY_STATS: PersistedStats = {
  lastResult: null,
  approvedCount: 0,
  rejectedCount: 0,
};

/**
 * Pagination page size for the review queue. Matches PAGE_SIZE = 10
 * used by TableBrowserView's tables grid so the two tabs behave
 * identically for a reviewer switching between them.
 */
const PAGE_SIZE = 10;

/** Neighbours-window size on the numeric-page pager. Matches TableBrowserView. */
const PAGE_WINDOW = 5;

/**
 * Debounce before a typed search term reaches the SWR key. Same 300ms the
 * Tables tab's table search uses (SEARCH_DEBOUNCE_MS in datasource/page.tsx),
 * so the two searches feel identical.
 *
 * No response-sequencing guard is needed here, unlike that one: the term is
 * part of the SWR KEY, and SWR only ever renders the data belonging to the
 * current key — a slow response for an earlier, shorter prefix resolves into
 * ITS OWN cache entry and can never overwrite the current one. The Tables tab
 * needs `searchSeqRef` precisely because it drives search through
 * useSWRMutation against a constant key, where nothing distinguishes one
 * response from another.
 */
const SEARCH_DEBOUNCE_MS = 300;

function storageKey(datasourceId: string, schema: string): string {
  return `insightx.kg.lastRun.${datasourceId}.${schema}`;
}

/**
 * Read the persisted stats blob for this (datasource, schema).
 * Defensive: any parse/read error falls back to EMPTY_STATS rather than
 * blowing up the tab render.
 */
function loadPersisted(key: string): PersistedStats {
  if (typeof window === "undefined") return EMPTY_STATS;
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return EMPTY_STATS;
    const parsed = JSON.parse(raw) as Partial<PersistedStats>;
    return {
      lastResult: parsed.lastResult ?? null,
      approvedCount: parsed.approvedCount ?? 0,
      rejectedCount: parsed.rejectedCount ?? 0,
    };
  } catch {
    return EMPTY_STATS;
  }
}

/** Format a 0-1 ratio as an integer percentage — used for containment pills. */
function pct(value: number): string {
  return `${Math.round(value * 100)}%`;
}

/** Format a 0-1 similarity as two-decimal — the industry-standard "0.82" look. */
function sim(value: number): string {
  return value.toFixed(2);
}

/**
 * Build the pill label + tooltip for one containment direction.
 *
 * The backend now distinguishes exact measurements (full population
 * fetched — the common case for small categorical columns) from
 * sampled estimates (random sample + one-sided 95% lower confidence
 * bound). A reviewer needs to see the difference so they don't treat
 * a "92% (estimated)" the same as a "92% (exact)".
 *
 * Backward compat: pre-v2 edges have `is_exact === null` — treat those
 * as effectively exact (that's how they were measured, just without
 * the metadata that would have said so).
 */
function containmentPillProps(
  ratio: number,
  lower: number | null | undefined,
  isExact: boolean | null | undefined,
  population: number | null | undefined,
  directionLabel: string,
): { label: string; tooltip: string } {
  const effectivelyExact = isExact === true || isExact == null;
  if (effectivelyExact) {
    return {
      label: `${directionLabel} ${pct(ratio)}`,
      tooltip:
        population && population > 0
          ? `Exact — full ${population.toLocaleString()}-value distinct set checked.`
          : `Exact — full distinct set checked.`,
    };
  }
  // Sampled path. Show tilde on point estimate + explicit lower bound.
  const lowerText = typeof lower === "number" ? ` (≥${pct(lower)})` : "";
  const populationText =
    population && population > 0
      ? ` out of ${population.toLocaleString()} distinct values`
      : "";
  return {
    label: `${directionLabel} ~${pct(ratio)}${lowerText}`,
    tooltip:
      `Estimated from a random 2000-value sample${populationText}. ` +
      (typeof lower === "number"
        ? `95% one-sided lower confidence bound: ${pct(lower)}. ` +
          `This is the number actually compared to the 75% promotion threshold.`
        : `95% one-sided lower confidence bound not available.`),
  };
}

export default function SchemaDiscoveryTab({ source, schema }: Props) {
  // ── Persisted stats (localStorage, per datasource+schema) ────────────
  const key = storageKey(source.id, schema);

  // Lazy initializer so the localStorage read happens exactly once at
  // mount, not on every render. Re-reads when (datasource, schema)
  // changes via the effect below.
  const [persisted, setPersisted] = useState<PersistedStats>(() =>
    loadPersisted(key),
  );

  // Persist every state change. try/catch protects against quota-exceeded
  // or private-browsing localStorage refusal — the stats are convenience,
  // not correctness, so a failed write is silent by design.
  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      window.localStorage.setItem(key, JSON.stringify(persisted));
    } catch {
      /* localStorage disabled or full — ignore */
    }
  }, [key, persisted]);

  const { lastResult, approvedCount, rejectedCount } = persisted;

  // ── Pagination state ────────────────────────────────────────────────
  const [currentPage, setCurrentPage] = useState(1);

  // ── Review-queue search ─────────────────────────────────────────────
  // Two pieces of state on purpose: `searchInput` is what the field shows
  // (updates on every keystroke, so typing stays responsive) and
  // `searchTerm` is the debounced value that actually goes into the SWR
  // key. Driving the key straight off the input would fire one request per
  // keystroke against the backend's Cypher queue query.
  const [searchInput, setSearchInput] = useState("");
  const [searchTerm, setSearchTerm] = useState("");

  useEffect(() => {
    const timer = setTimeout(() => {
      setSearchTerm(searchInput.trim());
      // A different filter means a different result set, so the page number
      // carried over from the previous one is meaningless — page 4 of the
      // unfiltered queue is very unlikely to exist once a term narrows it to
      // three rows. Reset here, alongside the term, rather than in a second
      // effect keyed on searchTerm: they must change together, and splitting
      // them leaves one render where the new term is paired with the old
      // offset, which the clamp effect below would then bounce again.
      setCurrentPage(1);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [searchInput]);

  // ── Reset everything view-scoped when the caller swaps datasource/schema ──
  //
  // Done DURING RENDER via a previous-value comparison — React's documented
  // "adjusting state when a prop changes" pattern — rather than in a
  // `useEffect(..., [key])`. Two reasons, and the second one is a real bug
  // this replaces:
  //
  //   1. An effect paints one frame of the OLD datasource's page number and
  //      search term against the NEW datasource's data before correcting.
  //   2. More seriously: the persist effect below also depends on `key`.
  //      Effects in one commit all run with the state as of THAT render, so
  //      on a key change it fired with the NEW key and the OLD `persisted`
  //      value — writing the previous datasource's run stats into the new
  //      one's localStorage entry. Resetting during render means `persisted`
  //      is already the new key's value by the time that effect runs.
  //
  // A term typed against one schema's tables almost never matches another's,
  // so carrying the search over would land the reviewer on an empty queue
  // that reads as "no candidates" rather than "your old filter is still on".
  const [prevKey, setPrevKey] = useState(key);
  if (prevKey !== key) {
    setPrevKey(key);
    setPersisted(loadPersisted(key));
    setCurrentPage(1);
    setSearchInput("");
    setSearchTerm("");
  }

  // ── Review queue (SWR) ───────────────────────────────────────────────
  // Server-paginated — the backend now takes limit/offset (Cypher
  // SKIP/LIMIT) instead of returning the entire verified-candidate queue
  // on every request. Only the current page's worth of JSON crosses the
  // wire, even after each approve/reject re-fetch. `count` in the
  // response is the TOTAL across all pages, not just this page's size.
  //
  // keepPreviousData: true — without this, clicking to an offset that
  // hasn't been fetched yet (e.g. jumping from page 4 to page 5) makes SWR
  // reset `data` to undefined for one render while the new page loads.
  // `totalItems` (below) would transiently read 0, `totalPages` would
  // transiently read 1, and the clamp effect further down — meant to pull
  // currentPage back only when the queue genuinely SHRANK — would misread
  // that transient collapse as "you're past the last page" and snap back
  // to page 1 before page 5's real data ever arrives. keepPreviousData
  // keeps serving the previous page's data (and its correct totalItems/
  // totalPages) until the new page's fetch resolves, so the clamp effect
  // never sees a spurious collapse. Side effect, and a net improvement:
  // the previous page's cards stay visible during the transition instead
  // of a blank "Loading review queue…" flash.
  const {
    data: queue,
    error: queueError,
    isLoading: queueLoading,
    mutate: mutateQueue,
  } = useSWR<CandidateListResult>(
    getKGCandidates(
      source.id,
      schema,
      PAGE_SIZE,
      (currentPage - 1) * PAGE_SIZE,
      searchTerm,
    ),
    get,
    { keepPreviousData: true },
  );

  // Total pages derived from the current queue count. Recomputed every
  // render — cheap.
  const totalItems = queue?.count ?? 0;
  const totalPages = Math.max(1, Math.ceil(totalItems / PAGE_SIZE));

  // Clamp currentPage when the queue shrinks (e.g. the reviewer just
  // approved the last item on this page). Without this, an empty page
  // would render mid-navigation and the pager would need an extra click
  // to move back to the last non-empty page.
  useEffect(() => {
    if (currentPage > totalPages) {
      setCurrentPage(totalPages);
    }
  }, [currentPage, totalPages]);

  // The current page's items ARE the fetched items now — no client-side
  // slicing needed, the backend already returned only this page.
  const paginatedItems = queue?.items ?? [];

  // ── Trigger discovery (mutation) ────────────────────────────────────
  // Discovery no longer runs inside this request. The POST returns 202 with a
  // job id and the work happens in a BackgroundTask, so `isMutating` only
  // covers the start call -- `discoveryPolling` is what represents the run.
  //
  // This replaces a 15-minute timeoutMs override. That existed because the run
  // was synchronous and the default 20s ceiling aborted it in the browser
  // while the server finished normally; raising it only moved the wall, and a
  // request held that long also tied up one of the browser's few per-origin
  // connections. The comment this replaces predicted exactly this fix. (It
  // cited POST /sync-relationships as precedent -- that endpoint is 202
  // fire-and-forget with no status endpoint and records no state, so there was
  // nothing to copy; see api/app/core/async_jobs.py for what was built.)
  const [discoveryPolling, setDiscoveryPolling] = useState(false);
  const [discoveryProgress, setDiscoveryProgress] = useState<string | null>(null);
  const { trigger: startDiscovery, isMutating: startingDiscovery } = useSWRMutation<
    JobAccepted,
    Error,
    string,
    DiscoveryPayload
  >(postKGDiscover(source.id), (url, { arg }) =>
    post<JobAccepted, DiscoveryPayload>(url, arg),
  );
  const isDiscovering = startingDiscovery || discoveryPolling;

  async function handleRunDiscovery() {
    setDiscoveryProgress(null);
    setDiscoveryPolling(true);
    try {
      const accepted = await startDiscovery({ schema_name: schema });
      if (accepted.reused) {
        toast.info("A discovery run was already in progress for this schema — watching that one.");
      }
      const result = await pollJob<DiscoveryResult>(
        (jobId) => getKGDiscoverJob(source.id, jobId),
        accepted.job_id,
        setDiscoveryProgress,
      );
      // A fresh run means the reviewer's counter starts over — the
      // approve/reject actions from before this run are already
      // reflected in table_relationships (approves) and the candidate's
      // 'rejected_by_reviewer' status (rejects), so restarting the
      // running-total counter matches the "since this run" mental model.
      setPersisted({ lastResult: result, approvedCount: 0, rejectedCount: 0 });
      // Reset the pager too — the new queue is different data.
      setCurrentPage(1);
      // Refresh the review queue so new promoted candidates appear.
      await mutateQueue();
      if (result.promoted > 0) {
        toast.success(
          `Discovery complete — ${result.promoted} candidate(s) ready to review.`,
        );
      } else if (result.candidates_found > 0) {
        toast.info(
          `Discovery complete — ${result.candidates_found} candidate(s) found, none passed value-overlap verification.`,
        );
      } else {
        toast.info(
          "Discovery complete — no candidates found. Are the schema's columns annotated?",
        );
      }
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : "Discovery failed.";
      toast.error(message);
    } finally {
      setDiscoveryPolling(false);
      setDiscoveryProgress(null);
    }
  }

  // ── Optimistic remove from queue + bump the appropriate counter ──
  // `decision` lets us both remove the card from the current page and
  // update the reviewer's running total shown in the stats card above.
  //
  // revalidate: true (not false) — now that the queue is server-paginated,
  // an optimistic-only removal would leave this page one item short until
  // the next unrelated fetch, instead of pulling up the next candidate
  // from the server. The optimistic update still removes the card
  // instantly for a snappy feel; the follow-up revalidate (cheap — one
  // page, not the whole queue) reconciles with the real next page.
  function handleDecided(
    candidateId: string,
    decision: "approved" | "rejected",
  ) {
    mutateQueue(
      (prev) => {
        if (!prev) return prev;
        return {
          items: prev.items.filter((item) => item.candidate_id !== candidateId),
          count: Math.max(0, prev.count - 1),
        };
      },
      { revalidate: true },
    );
    setPersisted((prev) => ({
      ...prev,
      approvedCount: prev.approvedCount + (decision === "approved" ? 1 : 0),
      rejectedCount: prev.rejectedCount + (decision === "rejected" ? 1 : 0),
    }));
  }

  // ── Empty-state discriminator ───────────────────────────────────────
  // Three states to disambiguate rather than showing a bare blank list:
  //   - Queue is empty AND no discovery has ever been recorded here:
  //     "No discovery run yet".
  //   - Queue is empty AND lastResult exists with promoted === 0:
  //     ran, but nothing survived verification.
  //   - Queue is empty AND lastResult exists with promoted > 0:
  //     reviewer cleared the queue.
  function renderEmptyState() {
    // Checked FIRST, ahead of every run-state branch: with a term active the
    // queue may be full and simply not contain a match, so any of the messages
    // below ("No discovery run yet", "All caught up") would be flatly untrue.
    if (searchTerm) {
      return (
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="search" size={22} />
          </div>
          <h3>No matching candidates</h3>
          <p>
            No pending candidate names a table or column containing{" "}
            <span className="mono">{searchTerm}</span>. Try a different search
            term, or clear the search to see the whole queue.
          </p>
        </div>
      );
    }
    if (!lastResult) {
      return (
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="search" size={22} />
          </div>
          <h3>No discovery run yet</h3>
          <p>
            Click <b>Run discovery</b> above to find suggested column
            relationships for <span className="mono">{schema}</span>.
          </p>
        </div>
      );
    }
    if (lastResult.promoted === 0) {
      return (
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="search" size={22} />
          </div>
          <h3>Nothing to review</h3>
          <p>
            Discovery ran, but no candidates survived the value-overlap
            verification step. The columns are semantically similar but their
            real values don&apos;t overlap enough to suggest a genuine
            relationship.
          </p>
        </div>
      );
    }
    return (
      <div className="empty-state">
        <div className="es-ic">
          <Icon name="check" size={22} />
        </div>
        <h3>All caught up</h3>
        <p>Every candidate from the last discovery run has been decided.</p>
      </div>
    );
  }

  const hasQueue = queue && queue.count > 0;

  // Range labels for the "Showing X-Y of Z" line under the pager.
  const startRange = totalItems === 0 ? 0 : (currentPage - 1) * PAGE_SIZE + 1;
  const endRange = Math.min(totalItems, currentPage * PAGE_SIZE);

  return (
    <div className="fade-up">
      {/* ── Trigger card ────────────────────────────────────────────── */}
      <div
        className={
          "card card-pad" + (isDiscovering ? " ai-border-wrapper" : "")
        }
        style={{ marginBottom: 16 }}
      >
        <div
          className="between"
          style={{ alignItems: "flex-start", gap: 16, flexWrap: "wrap" }}
        >
          <div style={{ flex: 1, minWidth: 260 }}>
            <h3 style={{ margin: 0, fontSize: 15, fontWeight: 600 }}>
              Schema Discovery
            </h3>
            <p
              className="muted"
              style={{ margin: "6px 0 0", fontSize: 12.5, lineHeight: 1.5 }}
            >
              Discover implicit column-to-column relationships in{" "}
              <span className="mono">{schema}</span> that aren&apos;t declared
              as foreign keys. Semantic similarity on annotations, then verified
              against real column values before anything reaches you for review.
            </p>
          </div>
          <button
            className="btn btn-primary"
            onClick={handleRunDiscovery}
            disabled={isDiscovering}
          >
            <Icon name="refresh" size={14} />
            {isDiscovering ? "Running discovery…" : "Run discovery"}
          </button>
        </div>
        {isDiscovering && (
          <p
            className="faint"
            style={{
              margin: "12px 0 0",
              fontSize: 12,
              lineHeight: 1.5,
            }}
          >
            {discoveryProgress ??
              "Batch-embedding annotations and running per-candidate live-data verification against your database."}{" "}
            This runs on the server rather than inside this request now, so it
            has no time limit — you can close the tab and the run will finish.
          </p>
        )}
      </div>

      {/* ── Results summary — persists across page reloads via localStorage.
             Renders whenever a run has ever been recorded for this
             (datasource, schema), NOT only immediately after a run this
             session. Suppressed only while a new run is in flight so
             the trigger card's animated border reads as the primary
             progress signal. */}
      {lastResult && !isDiscovering && (
        <div
          className="card card-pad"
          style={{ marginBottom: 16, background: "var(--surface-2)" }}
        >
          <div className="eyebrow" style={{ marginBottom: 10 }}>
            Last run
          </div>
          <div
            className="grid"
            style={{
              gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))",
              gap: 12,
            }}
          >
            <MetricTile
              label="Columns embedded"
              value={lastResult.columns_embedded}
            />
            <MetricTile
              label="Candidates found"
              value={lastResult.candidates_found}
            />
            <MetricTile
              label="Verified against data"
              value={lastResult.checked}
            />
            <MetricTile
              label="Promoted to review"
              value={lastResult.promoted}
              accent="green"
            />
            <MetricTile
              label="Rejected (low overlap)"
              value={lastResult.rejected}
            />
            <MetricTile
              label="Errors"
              value={lastResult.errors}
              accent={lastResult.errors > 0 ? "red" : undefined}
            />
            {/* User decision counters — persisted alongside the run
                stats. Reset to 0 on the next Run discovery click. */}
            <MetricTile
              label="Approved by you"
              value={approvedCount}
              accent="green"
            />
            <MetricTile
              label="Rejected by you"
              value={rejectedCount}
              accent="red"
            />
          </div>
          {lastResult.promoted > 0 && approvedCount + rejectedCount === 0 && (
            <p className="muted" style={{ margin: "12px 0 0", fontSize: 12.5 }}>
              {lastResult.promoted} new candidate
              {lastResult.promoted === 1 ? "" : "s"} ready below — approve to
              write them into the relationships table, reject to discard.
            </p>
          )}
        </div>
      )}

      {/* ── Review queue header ─────────────────────────────────────── */}
      <div style={{ marginBottom: 12 }}>
        <div
          className="row"
          style={{ alignItems: "center", gap: 10, flexWrap: "wrap" }}
        >
          <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>
            Review queue
          </h3>
          {/* With a term active `count` is the MATCH count, not the queue
              size, so the label has to say so — reading "3 pending" while a
              filter hides 40 others would be actively misleading. Mirrors the
              tables tab's "N results" vs "N tables" switch. */}
          {queue && (
            <span className="pill">
              {searchTerm
                ? `${queue.count} matching`
                : `${queue.count} pending`}
            </span>
          )}
          {/* Range label mirrors the tables tab's "Showing 1–10 of 42" hint. */}
          {hasQueue && (
            <span
              className="faint"
              style={{ marginLeft: "auto", fontSize: 12 }}
            >
              Showing {startRange.toLocaleString()}–{endRange.toLocaleString()}{" "}
              of {totalItems.toLocaleString()}
            </span>
          )}
        </div>
      </div>

      {/* ── Review-queue search ─────────────────────────────────────────
          Same markup and classes as the Tables tab's search bar, so the two
          peer tabs look and behave the same. Rendered unconditionally rather
          than only when the queue is non-empty: hiding it on a zero-result
          search would remove the only control that can clear the term. */}
      <div className="card card-pad" style={{ marginBottom: 12 }}>
        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          <Icon name="search" size={16} style={{ color: "var(--text-faint)" }} />
          <input
            className="input"
            placeholder="Search proposed relationships by table or column"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            style={{ flex: 1, padding: "8px 12px" }}
          />
          {searchInput && (
            <button
              type="button"
              title="Clear search"
              onClick={() => setSearchInput("")}
              style={{
                background: "none",
                border: "none",
                cursor: "pointer",
                color: "var(--text-faint)",
              }}
            >
              <Icon name="x" size={16} />
            </button>
          )}
        </div>
      </div>

      {queueLoading && (
        <div
          className="card card-pad"
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            color: "var(--text-faint)",
          }}
        >
          <Spinner size={14} />
          Loading review queue…
        </div>
      )}

      {queueError && !queueLoading && (
        <div
          className="card card-pad"
          style={{
            color: "var(--danger)",
            display: "flex",
            alignItems: "center",
            gap: 12,
          }}
        >
          <span>
            ⚠ Could not load review queue.{" "}
            {queueError instanceof Error ? queueError.message : ""}
          </span>
          <button
            className="btn btn-ghost btn-sm"
            onClick={() => mutateQueue()}
            style={{ marginLeft: "auto" }}
          >
            Retry
          </button>
        </div>
      )}

      {!queueLoading && !queueError && !hasQueue && renderEmptyState()}

      {!queueLoading && !queueError && hasQueue && (
        <>
          <div className="grid" style={{ gap: 12 }}>
            {paginatedItems.map((item) => (
              <CandidateCard
                key={item.candidate_id}
                item={item}
                datasourceId={source.id}
                schema={schema}
                onDecided={handleDecided}
              />
            ))}
          </div>

          {/* Pagination controls — mirrors TableBrowserView exactly so
              a reviewer switching tabs sees identical navigation. Only
              rendered when the queue overflows a single page. */}
          {totalPages > 1 && (
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                gap: "8px",
                padding: "16px",
                borderTop: "1px solid var(--border-soft)",
                marginTop: 12,
              }}
            >
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setCurrentPage(1)}
                disabled={currentPage === 1}
                aria-label="First page"
              >
                ⟨⟨
              </button>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                disabled={currentPage === 1}
                aria-label="Previous page"
              >
                ⟨
              </button>

              <div
                style={{ display: "flex", gap: "4px", alignItems: "center" }}
              >
                {Array.from(
                  { length: Math.min(PAGE_WINDOW, totalPages) },
                  (_, i) => {
                    const startPage = Math.max(
                      1,
                      currentPage - Math.floor(PAGE_WINDOW / 2),
                    );
                    const page = startPage + i;
                    if (page > totalPages) return null;
                    return (
                      <button
                        key={page}
                        className={`btn btn-sm ${
                          currentPage === page ? "btn-primary" : "btn-ghost"
                        }`}
                        onClick={() => setCurrentPage(page)}
                        style={{ minWidth: "32px" }}
                        aria-label={`Page ${page}`}
                        aria-current={currentPage === page ? "page" : undefined}
                      >
                        {page}
                      </button>
                    );
                  },
                )}
              </div>

              <button
                className="btn btn-ghost btn-sm"
                onClick={() =>
                  setCurrentPage((p) => Math.min(totalPages, p + 1))
                }
                disabled={currentPage === totalPages}
                aria-label="Next page"
              >
                ⟩
              </button>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setCurrentPage(totalPages)}
                disabled={currentPage === totalPages}
                aria-label="Last page"
              >
                ⟩⟩
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────
// One metric tile in the results-summary grid.
// ─────────────────────────────────────────────────────────────────────────
function MetricTile({
  label,
  value,
  accent,
}: {
  label: string;
  value: number;
  accent?: "green" | "red";
}) {
  const valueColor =
    accent === "green"
      ? "var(--success)"
      : accent === "red"
        ? "var(--danger)"
        : "var(--text)";
  return (
    <div
      className="card"
      style={{
        padding: "12px 14px",
        background: "var(--surface)",
      }}
    >
      <div
        className="muted"
        style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: 0.5 }}
      >
        {label}
      </div>
      <div
        style={{
          fontSize: 22,
          fontWeight: 700,
          color: valueColor,
          marginTop: 4,
        }}
      >
        {value.toLocaleString()}
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────
// One candidate card in the review queue — the whole point of this pipeline:
// every piece of evidence a reviewer needs, laid out for a fast decision.
// ─────────────────────────────────────────────────────────────────────────
function CandidateCard({
  item,
  datasourceId,
  schema,
  onDecided,
}: {
  item: CandidateItem;
  datasourceId: string;
  schema: string;
  onDecided: (candidateId: string, decision: "approved" | "rejected") => void;
}) {
  const { trigger: triggerApprove, isMutating: isApproving } = useSWRMutation<
    ReviewDecisionResult,
    Error,
    string
  >(postKGApproveCandidate(datasourceId, item.candidate_id, schema), (url) =>
    post<ReviewDecisionResult, undefined>(url),
  );
  const { trigger: triggerReject, isMutating: isRejecting } = useSWRMutation<
    ReviewDecisionResult,
    Error,
    string
  >(postKGRejectCandidate(datasourceId, item.candidate_id, schema), (url) =>
    post<ReviewDecisionResult, undefined>(url),
  );

  const busy = isApproving || isRejecting;

  async function handleApprove() {
    try {
      const result = await triggerApprove();
      onDecided(item.candidate_id, "approved");
      toast.success(
        result.detail?.startsWith("Already")
          ? "Already promoted — no duplicate row created."
          : "Approved — will be picked up on the next SQL-index rebuild.",
      );
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : "Approve failed.";
      toast.error(message);
    }
  }

  async function handleReject() {
    try {
      await triggerReject();
      onDecided(item.candidate_id, "rejected");
      toast.success("Rejected.");
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : "Reject failed.";
      toast.error(message);
    }
  }

  return (
    <div className="card card-pad">
      {/* Proposed relationship — the header line. */}
      <div
        className="mono"
        style={{
          fontSize: 13.5,
          fontWeight: 600,
          color: "var(--text)",
          marginBottom: 10,
          wordBreak: "break-all",
        }}
      >
        <span style={{ color: "var(--accent-text)" }}>
          {item.from_table}.{item.from_column}
        </span>
        <span
          style={{
            color: "var(--text-faint)",
            padding: "0 8px",
            fontWeight: 400,
          }}
        >
          →
        </span>
        <span style={{ color: "var(--slate)" }}>
          {item.to_table}.{item.to_column}
        </span>
      </div>

      {/* Evidence pills — the strongest signal a reviewer has.
          The containment pills now distinguish exact measurements from
          sampled estimates (with a confidence bound). Point estimate
          appears in the pill body; hover for full context. */}
      {(() => {
        const abPill = containmentPillProps(
          item.containment_ab,
          item.containment_ab_lower,
          item.is_exact_ab,
          item.population_size_ab,
          "Contains A→B",
        );
        const baPill = containmentPillProps(
          item.containment_ba,
          item.containment_ba_lower,
          item.is_exact_ba,
          item.population_size_ba,
          "Contains B→A",
        );
        // A sampled measurement earns a subtly different pill colour
        // (blue-tinted vs. green) so the difference reads at a glance
        // without needing to open the tooltip.
        const abIsSampled = item.is_exact_ab === false;
        const baIsSampled = item.is_exact_ba === false;
        return (
          <div
            className="row"
            style={{ gap: 6, flexWrap: "wrap", marginBottom: 14 }}
          >
            <span className="pill pill-blue">
              Similarity {sim(item.similarity_score)}
            </span>
            <span
              className={"pill " + (abIsSampled ? "pill-blue" : "pill-green")}
              title={abPill.tooltip}
              style={{ cursor: "help" }}
            >
              {abPill.label}
            </span>
            <span
              className={"pill " + (baIsSampled ? "pill-blue" : "pill-slate")}
              title={baPill.tooltip}
              style={{ cursor: "help" }}
            >
              {baPill.label}
            </span>
          </div>
        );
      })()}

      {/* Both annotations side-by-side — the business context. */}
      <div
        className="grid"
        style={{
          gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
          gap: 12,
          marginBottom: 14,
        }}
      >
        <AnnotationBlock
          label={`${item.from_table}.${item.from_column}`}
          text={item.from_annotation}
        />
        <AnnotationBlock
          label={`${item.to_table}.${item.to_column}`}
          text={item.to_annotation}
        />
      </div>

      {/* Decision buttons. */}
      <div className="row" style={{ gap: 8, justifyContent: "flex-end" }}>
        <button
          className="btn btn-ghost btn-sm"
          onClick={handleReject}
          disabled={busy}
        >
          {isRejecting ? "Rejecting…" : "Reject"}
        </button>
        <button
          className="btn btn-primary btn-sm"
          onClick={handleApprove}
          disabled={busy}
        >
          {isApproving ? "Approving…" : "Approve"}
        </button>
      </div>
    </div>
  );
}

function AnnotationBlock({
  label,
  text,
}: {
  label: string;
  text: string | null;
}) {
  return (
    <div className="field">
      <label className="mono" style={{ fontSize: 11.5 }}>
        {label}
      </label>
      {text ? (
        <div
          style={{
            fontSize: 12.5,
            lineHeight: 1.5,
            color: "var(--text-muted)",
          }}
        >
          {text}
        </div>
      ) : (
        <div className="faint" style={{ fontSize: 12, fontStyle: "italic" }}>
          (not yet annotated)
        </div>
      )}
    </div>
  );
}
