"use client";

import {
  useState,
  useEffect,
  useMemo,
  useCallback,
  Suspense,
  useRef,
  Fragment,
} from "react";
import { useSearchParams, usePathname } from "next/navigation";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import ErrorNotice from "@/app/component/common/ErrorNotice";
import DBLogo from "@/app/component/datasource/DBLogo";
import SchemaDiscoveryTab from "@/app/component/datasource/SchemaDiscoveryTab";
import SchemaDriftTab from "@/app/component/datasource/SchemaDriftTab";
import CodeDomainsTab from "@/app/component/datasource/CodeDomainsTab";
import LookupDataGrid from "@/app/component/datasource/LookupDataGrid";
import { useCodeLookupSources } from "@/lib/hooks/useCodeLookups";
import QueryRulesTab from "@/app/component/datasource/QueryRulesTab";
import FeedbackReviewTab from "@/app/component/datasource/FeedbackReviewTab";
import ConnectionModal from "@/app/component/datasource/ConnectionModal";
import MetadataAccordion, { MetadataToggleChip } from "@/app/component/datasource/MetadataAccordion";
import { annotationMetadataDraft, annotationMetadataPatch, mergeSuggestedMetadata, type MetadataDraft } from "@/lib/utils/annotation-metadata.utils";
import { useAuth } from "@/app/component/auth/AuthProvider";
import {
  getAllowedTableNames,
  hasRole,
  isNameAllowed,
} from "@/lib/utils/roles.utils";
import { DB_TYPES, WAREHOUSE_TYPES } from "@/lib/dummy-data";
import type { DbType } from "@/lib/types";
import {
  postDatasourceRetest,
  getDatasourceTables,
  getDatasourceSearch,
  deleteDatasourceUrl,
  patchDatasourceDeactivate,
  getDatasourceColumns,
  getTableAnnotations,
  putTableAnnotations,
  getSchemaRelationships,
  postSchemaRelationship,
  deleteSchemaRelationship,
  patchSchemaRelationshipJoinRule,
  postSyncRelationships,
  postGenerateAnnotations,
  getDriftSummary,
  getAnnotationExport,
  postAnnotationImport,
  getTableAnnotationExport,
  deleteTableAnnotation,
  deleteColumnAnnotation,
  getDatasourceAnnotationSummary,
} from "@/config/url.config";

import { toast } from "@/lib/utils/toast.utils";
import { postEventStream } from "@/lib/utils/sse.utils";
import type {
  ColumnMetaListResult,
  ColumnAnnotationItem,
  TableAnnotationPutPayload,
  TableAnnotationResult,
  Relationship,
  RelationshipCreatePayload,
  RelationshipListResult,
  RelationshipType,
  SensitivityTag,
  DataQualityFlag,
  RelationshipJoinRulePatch,
  DriftSummaryResult,
  AnnotationImportResult,
  DriftSummaryTable,
} from "@/lib/types/interface/features/annotation.interface";
import { get, post, put, patch, del } from "@/lib/utils/fetch.utils";
import { useDatasources } from "@/lib/hooks/useDatasources";
import type {
  DatasourceRecord,
  TestConnectionResult,
  SchemaObject,
  TableBrowseResult,
  SearchTableResult,
  AnnotationSummaryResult,
} from "@/lib/types/interface/features/datasource.interface";
import { ENGINE_DISPLAY } from "@/config/engines";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import ColumnCommentImportModal from "@/app/component/datasource/ColumnCommentImportModal";
import TableAnnotationImportModal from "@/app/component/datasource/TableAnnotationImportModal";

/* ─── Table Card ─── */

function formatRowCount(count: number): string {
  if (count <= 0) return "—";
  if (count >= 1_000_000) return `${(count / 1_000_000).toFixed(2)}M`;
  if (count >= 1_000) return `${(count / 1_000).toFixed(1)}K`;
  return count.toLocaleString();
}

function TableCard({
  obj,
  onClick,
  locked,
  drift,
  isLookup,
}: {
  obj: SchemaObject;
  /** Declared as a lookup table in the Code Annotations tab (0026) — its rows
   *  can be browsed and annotated from the table's "Data" sub-tab. */
  isLookup?: boolean;
  onClick?: () => void;
  /** No table:{name}:read role — shown but not enterable. Backend enforces
   *  this independently (datasources/router.py, annotations/router.py); this
   *  is only so the UI doesn't invite a click that the API will just reject. */
  locked?: boolean;
  /** Schema-drift flags for this table (US 116892), or undefined if none. */
  drift?: DriftSummaryTable;
}) {
  const isView = obj.type === "VIEW";
  const isStale = !!drift?.is_stale;
  const hasDroppedColumns = (drift?.stale_column_count ?? 0) > 0;
  const needsReview =
    !isStale &&
    (!!drift?.needs_review || (drift?.needs_review_column_count ?? 0) > 0);
  // Distinct from needsReview — a stub table (reconciled in, but never
  // described) rather than a confirmed schema change. Lower-key nudge, not
  // an alert, so it only shows once nothing more urgent already applies.
  const isUndocumented = !isStale && !needsReview && !!drift?.is_undocumented;

  // A VIEW gets the neutral slate tint, a TABLE gets the blue accent — the
  // blue marks the common case so the eye can skip past it, and both come
  // from design.css tokens so a re-theme carries them.
  const iconBg = locked
    ? "var(--surface-3)"
    : isView
      ? "var(--slate-soft)"
      : "var(--accent-soft-2)";
  const iconColor = locked
    ? "var(--text-faint)"
    : isView
      ? "var(--slate)"
      : "var(--accent-text)";
  // A stale table no longer exists in the source database, so there is nothing
  // live to browse — but its annotations are still there to read, which is why
  // it stays on screen at all (US 116892: stale items are greyed out, not
  // hidden). Entering it would 404 the live column fetch, so it isn't clickable.
  const clickable = onClick && !locked && !isStale;

  // Red border for tables with dropped columns to highlight need for review
  const borderColor = hasDroppedColumns
    ? "var(--danger)"
    : "var(--border-soft)";

  return (
    <div
      onClick={clickable ? onClick : undefined}
      title={
        locked
          ? "You don't have permission to access this table."
          : isStale
            ? "This table no longer exists in the source database. Its annotations are kept for audit."
            : undefined
      }
      style={{
        padding: "18px 20px",
        borderRadius: 14,
        border: `1px solid ${borderColor}`,
        backgroundColor: "var(--surface)",
        display: "flex",
        alignItems: "center",
        gap: 16,
        cursor: clickable
          ? "pointer"
          : locked || isStale
            ? "not-allowed"
            : undefined,
        opacity: locked ? 0.55 : isStale ? 0.6 : 1,
        filter: isStale ? "grayscale(0.6)" : undefined,
        transition: "border-color 0.15s, box-shadow 0.15s",
      }}
      onMouseEnter={(e) => {
        if (!clickable) return;
        const el = e.currentTarget as HTMLDivElement;
        el.style.borderColor = hasDroppedColumns
          ? "var(--danger)"
          : "var(--accent)";
        el.style.boxShadow = hasDroppedColumns
          ? "0 0 0 2px var(--danger-soft)"
          : "0 0 0 2px var(--accent-ring)";
      }}
      onMouseLeave={(e) => {
        if (!clickable) return;
        const el = e.currentTarget as HTMLDivElement;
        el.style.borderColor = borderColor;
        el.style.boxShadow = "none";
      }}
    >
      {/* Icon */}
      <div
        style={{
          width: 44,
          height: 44,
          borderRadius: 10,
          background: iconBg,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          flexShrink: 0,
        }}
      >
        <Icon
          name={locked ? "lock" : "table"}
          size={20}
          style={{ color: iconColor }}
        />
      </div>

      {/* Name + meta */}
      <div style={{ flex: 1, minWidth: 0 }}>
        <div
          style={{
            fontWeight: 700,
            fontSize: 13,
            letterSpacing: "0.05em",
            color: "var(--text)",
            marginBottom: 6,
            wordBreak: "break-word",
            textDecoration: isStale ? "line-through" : undefined,
          }}
        >
          {obj.name}
        </div>
        <div style={{ fontSize: 12, color: "var(--text-faint)" }}>
          {locked ? (
            "No access"
          ) : isStale ? (
            "Dropped from source"
          ) : (
            <>
              {formatRowCount(obj.row_count)} rows
              <span style={{ margin: "0 5px", opacity: 0.35 }}>·</span>
              {obj.column_count} cols
              {(drift?.stale_column_count ?? 0) > 0 && (
                <>
                  <span style={{ margin: "0 5px", opacity: 0.35 }}>·</span>
                  <span style={{ color: "var(--danger)" }}>
                    {drift?.stale_column_count} dropped
                  </span>
                </>
              )}
            </>
          )}
        </div>
      </div>

      {/* Drift badges (US 116892) — take precedence over the VIEW pill,
          which is cosmetic; a review-pending table is actionable. */}
      {isStale && (
        <span className="pill" style={{ fontSize: 10.5, flexShrink: 0 }}>
          Stale
        </span>
      )}
      {needsReview && (
        <span
          className="pill pill-amber"
          style={{ fontSize: 10.5, flexShrink: 0 }}
          title="Schema changes were reconciled here — confirm the annotations are still accurate."
        >
          Needs review
        </span>
      )}
      {isUndocumented && (
        <span
          className="pill"
          style={{
            fontSize: 10.5,
            flexShrink: 0,
            background: "var(--slate-soft)",
            color: "var(--slate)",
            border: "none",
          }}
          title="Discovered by schema drift detection — no description yet."
        >
          Undocumented
        </span>
      )}

      {isLookup && !locked && !isStale && (
        <span
          className="pill pill-blue"
          style={{ fontSize: 10.5, flexShrink: 0 }}
          title="Declared lookup table — open it and use the Data tab to browse and annotate its rows."
        >
          Lookup
        </span>
      )}

      {/* Type badge */}
      {isView && !locked && !isStale && !needsReview && !isUndocumented && (
        <span
          className="pill"
          style={{
            fontSize: 10.5,
            flexShrink: 0,
            background: "var(--slate-soft)",
            color: "var(--slate)",
            border: "none",
          }}
        >
          VIEW
        </span>
      )}
    </div>
  );
}

/* ─── Table Browser — Card Grid with Pagination & Search ─── */

/**
 * The peer tabs of the table browser. Stored in the `tab` query param (see the
 * page's setNav) so refresh/Back land on the same sub-view. "codes" is the
 * value-grounding Code Annotations tab (ORBHRM accuracy plan, Phase B1); "rules"
 * is the datasource Query Rules tab (curated conventions rendered into the
 * SQL prompt — see QueryRulesTab.tsx).
 */
type BrowserTab = "tables" | "discovery" | "drift" | "codes" | "rules" | "feedback";

/**
 * Sub-tabs of one table's annotation view, stored in `?sub=`. "data" (0026)
 * exists only for a DECLARED lookup table: a TOAD-like grid of its rows with
 * per-row annotation (LookupDataGrid).
 */
type TableSubTab = "columns" | "relationships" | "data";

/** openMeta key for the table's own structured-metadata card (column names are the other keys). */
const TABLE_META = "\u0000table";

/**
 * Per-column governance draft in the annotation editor: PII + sensitivity,
 * plus the data-quality flag and its note (ORBHRM accuracy plan, Phase C1).
 * All four are loaded together and saved together via "Save annotations".
 */
type GovernanceDraft = {
  pii_flag: boolean;
  sensitivity_tag: SensitivityTag | null;
  data_quality_flag: DataQualityFlag | null;
  coverage_note: string;
};

const EMPTY_GOVERNANCE: GovernanceDraft = {
  pii_flag: false,
  sensitivity_tag: null,
  data_quality_flag: null,
  coverage_note: "",
};

/** Labels for the data-quality select (Phase C1). */
const DATA_QUALITY_OPTIONS: { value: DataQualityFlag; label: string }[] = [
  { value: "masked_constant", label: "Masked (constant)" },
  { value: "stale", label: "Stale" },
  { value: "deprecated", label: "Deprecated" },
];

/**
 * `{ds}_{schema}[_{table}]_annotations_{date}.json` — mirrors the backend's
 * transfer_service.build_export_filename. Built here because the browser
 * cannot read the server's Content-Disposition (CORS exposes no headers).
 */
function buildAnnotationExportFilename(dsName: string, schema: string, table?: string): string {
  const stem = (value: string, fallback: string) =>
    (value || fallback)
      .replace(/[^A-Za-z0-9 _-]/g, "_")
      .trim()
      .replace(/\s+/g, "_")
      .replace(/^[_-]+|[_-]+$/g, "")
      .slice(0, 60) || fallback;
  const stamp = new Date().toISOString().slice(0, 10);
  const tablePart = table ? `_${stem(table, "table")}` : "";
  return `${stem(dsName, "datasource")}_${stem(schema, "schema")}${tablePart}_annotations_${stamp}.json`;
}

/** Save a downloaded Blob under `filename` via a temporary object URL. */
function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function TableBrowserView({
  source,
  onBack,
  onRetested,
  onTableSelected,
  tab,
  onTabChange,
  page,
  onPageChange,
  lookup,
  onLookupChange,
}: {
  source: DatasourceRecord;
  onBack: () => void;
  onRetested: (updated: DatasourceRecord) => void;
  onTableSelected: (obj: SchemaObject) => void;
  /** Controlled by the page, which stores it in the `tab` query param so a
   *  refresh or a Back press lands on the same sub-view. Also what the
   *  schema_drift notification deep link targets. */
  tab: BrowserTab;
  onTabChange: (next: BrowserTab) => void;
  /** Controlled by the page via the `page` query param — same reasoning as
   *  `tab` above: this component unmounts whenever a table is opened (the
   *  parent swaps in TableAnnotationView) and remounts fresh on Back, so a
   *  plain `useState` here forgot which page you were on and always bounced
   *  you back to page 1. */
  page: number;
  onPageChange: (next: number) => void;
  /** The lookup table open in the Code Annotations tab (`?lookup=`), or null. */
  lookup: string | null;
  onLookupChange: (next: string | null) => void;
}) {
  const meta = ENGINE_DISPLAY[source.engine] ?? {
    slug: "oracle",
    letter: "?",
    color: "var(--engine-unknown)",
    label: source.engine,
  };
  // `?? ""` because default_schema is nullable on the backend. Every use
  // below feeds a URL builder, a display label, or a localStorage key, and
  // an unguarded null rendered literally: `?schema_name=null`, "No objects
  // in null", and a drift key ending ".null". An empty string keeps those
  // honest; a datasource with no default schema is a misconfiguration and
  // the browse call's existing error path surfaces it.
  const schema = source.default_schema ?? "";

  const { user } = useAuth();
  const allowedTables = getAllowedTableNames(user.roles, source.name);
  // Import writes annotations, so it needs the same role every other write in
  // this module needs. Export deliberately does NOT — a reviewer who can
  // already read these annotations one table at a time gains nothing new by
  // downloading them together, and gating it would block exactly the person
  // you want handing a curated file to an admin. `canEdit` lives in
  // TableAnnotationView too, but not in this component.
  const canEdit = hasRole(user.roles, "feat:annotation:edit");
  // Declared lookup tables (0026) — drives the "Lookup" badge on table cards.
  // Shared hook, so this and the Code Annotations tab read one cache entry.
  const { findByTable: findLookup } = useCodeLookupSources(source.id, schema);

  const [allObjects, setAllObjects] = useState<SchemaObject[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [retesting, setRetesting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [importing, setImporting] = useState(false);
  // The picked file, held while the confirm dialog is open.
  const [pendingImport, setPendingImport] = useState<File | null>(null);
  const [replaceOnImport, setReplaceOnImport] = useState(false);
  // Kept after the request so skipped tables and warnings stay on screen — a
  // toast cannot carry 40 names, and "nothing was checked against the live
  // schema" must not disappear on a timer.
  const [importResult, setImportResult] = useState<AnnotationImportResult | null>(null);
  const importInputRef = useRef<HTMLInputElement | null>(null);
  // "Import from comments" modal (schema-wide).
  const [showCommentImport, setShowCommentImport] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<SchemaObject[] | null>(
    null,
  );
  const [isSearching, setIsSearching] = useState(false);
  // Which sub-view is active inside the browser: the tables grid (default),
  // the schema-matching discovery pipeline's review queue, or the schema
  // deviation detection/reconcile view (US 116892).
  //
  // Deliberately NOT local state any more. It lives in the URL (owned by the
  // page) so refreshing the Drift tab keeps you on the Drift tab instead of
  // silently resetting to Tables.
  const setTab = onTabChange;

  // API mutations — imperative triggers (useSWRMutation) over the common fetcher.
  const { trigger: triggerBrowse } = useSWRMutation(
    "datasource-browse",
    (_key: string, { arg }: { arg: { offset: number } }) =>
      get<TableBrowseResult>(
        getDatasourceTables(source.id, schema, arg.offset, 100),
      ),
  );
  const { trigger: triggerSearch } = useSWRMutation(
    "datasource-search",
    (_key: string, { arg }: { arg: string }) =>
      get<SearchTableResult>(getDatasourceSearch(source.id, schema, arg)),
  );
  const { trigger: triggerRetest } = useSWRMutation(
    "datasource-retest",
    (_key: string, { arg }: { arg: string }) =>
      post<TestConnectionResult>(postDatasourceRetest(arg)),
  );
  const { trigger: triggerSyncRelationships } = useSWRMutation(
    "datasource-sync-relationships",
    () => post(postSyncRelationships(source.id, schema)),
  );

  const PAGE_SIZE = 12;

  // ── Schema drift (US 116892) ──────────────────────────────────────────────
  // Refetched after a reconcile so the grid reflects it without a page reload.
  const { data: driftData, mutate: mutateDrift } = useSWR<DriftSummaryResult>(
    getDriftSummary(source.id, schema),
    get,
  );
  const driftByTable = useMemo(() => {
    const map: Record<string, DriftSummaryTable> = {};
    (driftData?.tables ?? []).forEach((t) => {
      map[t.table_name] = t;
    });
    return map;
  }, [driftData]);

  // Stale tables are absent from the live browse by definition, so they'd drop
  // out of the dictionary entirely. The AC requires the opposite — stale items
  // stay visible, greyed out. Synthesise a card for each one that the live
  // browse didn't return, so annotation history for a dropped table remains
  // discoverable instead of silently vanishing.
  const staleOnlyObjects: SchemaObject[] = useMemo(() => {
    const liveNames = new Set(allObjects.map((o) => o.name));
    return (driftData?.tables ?? [])
      .filter((t) => t.is_stale && !liveNames.has(t.table_name))
      .map(
        (t) =>
          ({
            name: t.table_name,
            type: "TABLE",
            row_count: 0,
            column_count: t.stale_column_count,
          }) as SchemaObject,
      );
  }, [driftData, allObjects]);

  const displayObjects = searchResults ?? [...allObjects, ...staleOnlyObjects];
  const totalPages = Math.ceil(displayObjects.length / PAGE_SIZE);
  const startIdx = (page - 1) * PAGE_SIZE;
  const endIdx = startIdx + PAGE_SIZE;
  const pageObjects = displayObjects.slice(startIdx, endIdx);

  // Clamp only — never force back to page 1 on a fresh load (that's what
  // broke Back navigation: this component remounts every time you return
  // from a table's detail view, and unconditionally resetting here fought
  // the page restored from the URL). This only fires when the current page
  // has become genuinely invalid, e.g. the table count shrank underneath it.
  useEffect(() => {
    if (totalPages > 0 && page > totalPages) onPageChange(totalPages);
  }, [totalPages, page, onPageChange]);

  async function loadAllTables() {
    setLoading(true);
    setError(null);
    setSearchResults(null);

    try {
      let allData: SchemaObject[] = [];
      let offset = 0;
      let hasMore = true;

      while (hasMore) {
        const data = await triggerBrowse({ offset });
        if (!data) break;
        allData = allData.concat(data.objects);
        hasMore = data.has_more;
        offset += 100;
      }

      setAllObjects(allData);
    } catch (err) {
      // No toast here: this runs on mount/Retry, not a one-off user action, and
      // the inline error card below already surfaces this same message
      // persistently with its own Retry button — a toast on top would just
      // duplicate it (see the "Failed" datasource card, which showed the exact
      // same connection error as both a toast and an inline card at once).
      const msg = err instanceof Error ? err.message : "Failed to load tables";
      setError(msg);
    } finally {
      setLoading(false);
    }
  }

  // Debounce + response-ordering guard for table search.
  //
  // The input called handleSearch on EVERY keystroke with neither, so typing
  // "ACCOUNT" fired seven concurrent `/search` calls — each an
  // information_schema query against the production database holding a pooled
  // connection — and applied whichever landed last. If "ACCO" came back after
  // "ACCOUNT", the grid showed results for "ACCO" while the box read
  // "ACCOUNT". This is the same connection-pressure class of problem the pool
  // telemetry work exists for.
  //
  // Refs, not state: both must be read/written synchronously from the async
  // callback without re-rendering.
  const searchTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const searchSeqRef = useRef(0);
  const SEARCH_DEBOUNCE_MS = 300;

  // Clear a pending debounce on unmount so it cannot fire into a dead component.
  useEffect(() => {
    return () => {
      if (searchTimerRef.current) clearTimeout(searchTimerRef.current);
    };
  }, []);

  async function runSearch(query: string, seq: number) {
    setIsSearching(true);
    try {
      const result = await triggerSearch(query);
      // Drop a stale response: triggerSearch is keyed on a constant SWR string
      // so nothing dedupes or cancels per-term.
      if (seq !== searchSeqRef.current) return;
      setSearchResults(result?.objects ?? []);
      onPageChange(1);
    } catch (err) {
      if (seq !== searchSeqRef.current) return;
      toast.error(err instanceof Error ? err.message : "Unable to complete the search. Please try again.");
    } finally {
      // Only the newest request may clear the spinner — otherwise an early
      // response turns it off while a later one is still in flight.
      if (seq === searchSeqRef.current) setIsSearching(false);
    }
  }

  function handleSearch(query: string) {
    setSearchQuery(query);
    if (searchTimerRef.current) clearTimeout(searchTimerRef.current);

    if (!query.trim()) {
      // Invalidate any in-flight request so it cannot repopulate the grid
      // after the user cleared the box.
      searchSeqRef.current++;
      setSearchResults(null);
      setIsSearching(false);
      onPageChange(1);
      return;
    }

    const seq = ++searchSeqRef.current;
    searchTimerRef.current = setTimeout(
      () => runSearch(query.trim(), seq),
      SEARCH_DEBOUNCE_MS,
    );
  }

  useEffect(() => {
    loadAllTables();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [source.id]);

  async function handleRetest() {
    setRetesting(true);
    try {
      const result = await triggerRetest(source.id);

      // POST /{id}/test ALWAYS returns HTTP 200 — success or failure is in
      // the body ("Always returns HTTP 200; success/failure is in the
      // response body", per the endpoint's own description). So `await`
      // succeeding proves nothing, and the catch below only fires for
      // transport/5xx errors. Reading result.success is the only way to tell
      // a working connection from a broken one; without this, a failed
      // reconnect reported itself as "Connected".
      const ok = result?.success === true;

      onRetested({
        ...source,
        last_tested_at: new Date().toISOString(),
        last_test_status: ok ? "success" : "failed",
        // The backend flips is_active back to true on a successful re-test
        // (retest_saved_datasource), and re-test is the documented way to
        // reactivate a deactivated datasource. Mirroring that here matters:
        // without it the local record stayed is_active=false, so the header
        // kept reading "Inactive" and every table read kept failing even
        // though the server had already reactivated it.
        ...(ok ? { is_active: true } : {}),
      });

      if (ok) {
        // Reload what the user actually came here for. Previously a
        // successful reconnect left the stale error card on screen and the
        // user had to navigate away and back to see any tables.
        toast.success("Connection restored successfully.");
        await loadAllTables();
      } else {
        toast.error(result?.message || "Unable to connect to the data source.");
      }
    } catch (err) {
      onRetested({
        ...source,
        last_tested_at: new Date().toISOString(),
        last_test_status: "failed",
      });
      toast.error(err instanceof Error ? err.message : "Unable to reconnect to the data source. Please try again.");
    } finally {
      setRetesting(false);
    }
  }

  /**
   * Build the download filename on the CLIENT.
   *
   * The server sends a correct RFC 5987 Content-Disposition, but the browser
   * cannot read it: main.py's CORSMiddleware sets no `expose_headers`, and
   * Content-Disposition is not CORS-safelisted. Mirroring the server's pattern
   * here is the fix; the header still matters for anyone hitting the URL
   * directly. Do not "simplify" this into reading the header back.
   */
  function annotationExportFilename(): string {
    return buildAnnotationExportFilename(source.name, schema);
  }

  async function handleExportAnnotations() {
    setExporting(true);
    try {
      const blob = await get<Blob>(getAnnotationExport(source.id, schema), {
        responseFormat: "blob",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = annotationExportFilename();
      a.click();
      URL.revokeObjectURL(url);
      toast.success("Annotations exported.");
    } catch (exc) {
      toast.error(
        exc instanceof Error ? exc.message : "Could not export annotations.",
      );
    } finally {
      setExporting(false);
    }
  }

  function handleImportFilePicked(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0] ?? null;
    // Reset the input so re-picking the SAME file fires change again — without
    // this, a failed import cannot be retried with the same file.
    e.target.value = "";
    if (!file) return;
    setReplaceOnImport(false);
    setImportResult(null);
    setPendingImport(file);
  }

  async function handleImportAnnotations(file: File, replace: boolean) {
    setImporting(true);
    setPendingImport(null);
    try {
      const form = new FormData();
      form.append("file", file);
      form.append("mode", replace ? "replace" : "merge");
      const result = await post<AnnotationImportResult, FormData>(
        postAnnotationImport(source.id, schema),
        form,
        // The default 20s abort ceiling is not enough: the import introspects
        // the target's live schema to avoid writing annotations for tables that
        // are not there, and that was measured at ~18s on the 118-table Oracle
        // instance. See fetchWithTimeout in auth-fetch.utils.ts.
        { timeoutMs: 120_000 },
      );
      setImportResult(result);

      const wrote =
        result.tables_created + result.tables_updated +
        result.columns_created + result.columns_updated +
        result.relationships_created;
      const skipped =
        result.skipped_unknown_tables.length +
        result.skipped_unauthorized_tables.length +
        result.skipped_unknown_columns;

      const relsSkipped =
        result.skipped_relationships_unresolved.length +
        result.skipped_relationships_unauthorized.length +
        result.skipped_relationships_duplicate;

      if (
        skipped === 0 && relsSkipped === 0 &&
        result.validated_against_live_schema && !result.warnings.length
      ) {
        toast.success(
          `Imported ${wrote} change${wrote === 1 ? "" : "s"}` +
            (result.relationships_created
              ? `, including ${result.relationships_created} relationship${
                  result.relationships_created === 1 ? "" : "s"
                }.`
              : "."),
        );
      } else {
        // Anything skipped, or an unvalidated import, gets the panel below
        // instead of a toast that vanishes before it is read.
        toast.info("Import finished with items skipped — see the summary.");
      }

      await loadAllTables();
      mutateDrift();
    } catch (exc) {
      toast.error(
        exc instanceof Error ? exc.message : "Could not import annotations.",
      );
    } finally {
      setImporting(false);
    }
  }

  async function handleSync() {
    setSyncing(true);
    try {
      await loadAllTables();

      // FK discovery now runs ONLY from this explicit button.
      //
      // It used to fire automatically at the end of every loadAllTables(),
      // i.e. on every mount of this view, with no de-duplication — and in
      // React StrictMode's dev double-invoke, twice. Each run is a
      // whole-schema constraint query against the target database that holds
      // a pooled connection for up to 30s (_SCHEMA_TIMEOUT), so simply
      // opening the table browser repeatedly queued up long-running work
      // nobody asked for. Foreign keys change on DDL timescales, not on
      // page-view timescales, so tying this to a deliberate action is both
      // cheaper and more honest about what it does.
      //
      // Fire-and-forget: the endpoint returns 202 (accepted, runs in the
      // background), so there is no result to await.
      triggerSyncRelationships().catch(() => {
        /* silent — background job, failure is logged server-side */
      });
    } finally {
      setSyncing(false);
    }
  }

  // is_active is checked FIRST, matching the connections list. Without it
  // this header showed a green "Connected" pill for a deactivated datasource
  // while every read below it failed with "Datasource is inactive" — the
  // status badge and the error contradicted each other on the same screen,
  // which sent people looking for a connection fault that didn't exist.
  const isSourceActive = source.is_active !== false;
  const statusClass = !isSourceActive
    ? "pill-amber dot"
    : source.last_test_status === "success"
      ? "pill-green dot"
      : source.last_test_status === "failed"
        ? "pill-red dot"
        : "";
  const statusLabel = !isSourceActive
    ? "Inactive"
    : source.last_test_status === "success"
      ? "Connected"
      : source.last_test_status === "failed"
        ? "Failed"
        : "Not tested";

  return (
    <div className="page-inner fade-up">
      <button className="back-link" onClick={onBack}>
        <Icon name="chevronL" /> Data sources
      </button>

      <div className="between" style={{ margin: "6px 0 22px" }}>
        <div className="row" style={{ alignItems: "center", gap: 14 }}>
          <DBLogo
            slug={meta.slug}
            size={44}
            radius={12}
            letter={meta.letter}
            color={meta.color}
          />
          <div>
            <h1 className="section-title">{source.name}</h1>
            <div
              className="faint mono"
              style={{ fontSize: 12.5, marginTop: 3 }}
            >
              {source.host}:{source.port}/{source.database_name}
            </div>
          </div>
        </div>

        {/* Two clusters — connection, then annotation portability — that wrap
            as units and stay right-aligned (.header-actions has
            margin-left:auto), so six buttons never drift to the left edge or
            break mid-group. */}
        <div className="header-actions">
          <div className="btn-cluster">
            <span className={`pill ${statusClass}`}>{statusLabel}</span>
            <button
              className="btn btn-ghost btn-sm"
              onClick={handleRetest}
              disabled={retesting}
            >
              <Icon name="refresh" size={14} />
              {retesting ? "Testing…" : "Reconnect"}
            </button>
            <button
              className="btn btn-ghost btn-sm"
              onClick={handleSync}
              disabled={syncing || loading}
            >
              <Icon name="refresh" size={14} />
              {syncing ? "Syncing…" : "Sync"}
            </button>
          </div>

          {/* Annotation portability. Export needs only read access — see
              canEdit's comment above; both imports write, so they are gated. */}
          <div className="btn-cluster">
            <button
              className="btn btn-ghost btn-sm"
              onClick={handleExportAnnotations}
              disabled={exporting || !schema}
              title="Download this schema's table and column annotations as a JSON file"
            >
              <Icon name="download" size={14} />
              {exporting ? "Exporting…" : "Export annotations"}
            </button>
            {canEdit && (
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => importInputRef.current?.click()}
                disabled={importing || !schema}
                title="Load annotations from a file exported by InsightX"
              >
                <Icon name="arrowUp" size={14} />
                {importing ? "Importing…" : "Import annotations"}
              </button>
            )}
            {canEdit && (
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setShowCommentImport(true)}
                disabled={!schema}
                title="Copy the database's own DDL column comments into the column annotations"
              >
                <Icon name="doc" size={14} />
                Import from comments
              </button>
            )}
          </div>
          <input
            ref={importInputRef}
            type="file"
            accept="application/json,.json"
            onChange={handleImportFilePicked}
            hidden
          />
        </div>
      </div>

      {showCommentImport && schema && (
        <ColumnCommentImportModal
          datasourceId={source.id}
          schema={schema}
          onClose={() => setShowCommentImport(false)}
          onDone={() => {
            // New annotation text changes which tables count as documented and
            // their drift/needs-review badges; reload both.
            void loadAllTables();
            mutateDrift();
          }}
        />
      )}

      {pendingImport && (
        <ConfirmModal
          title="Import annotations"
          // danger only while Replace is armed — the one genuinely destructive
          // path here should look like one.
          variant={replaceOnImport ? "danger" : "primary"}
          message={
            <>
              Load annotations from <strong>{pendingImport.name}</strong> (
              {Math.max(1, Math.round(pendingImport.size / 1024))} KB) into{" "}
              <strong>{schema}</strong>.
              <div className="faint" style={{ fontSize: 12.5, marginTop: 8 }}>
                Tables and columns that do not exist in this database are skipped
                and listed afterwards, never written.
              </div>
              <label
                className="row"
                style={{ alignItems: "flex-start", gap: 8, marginTop: 12, cursor: "pointer" }}
              >
                <input
                  type="checkbox"
                  checked={replaceOnImport}
                  onChange={(e) => setReplaceOnImport(e.target.checked)}
                  style={{ marginTop: 2 }}
                />
                <span style={{ fontSize: 12.5 }}>
                  <strong>Replace existing annotations</strong>
                  <div className="faint" style={{ marginTop: 2 }}>
                    {replaceOnImport ? (
                      <span style={{ color: "var(--danger)" }}>
                        Permanently deletes every table and column annotation in{" "}
                        {schema}, and every manually-created or approved
                        relationship, before importing. Relationships discovered by
                        Sync are not affected. This cannot be undone.
                      </span>
                    ) : (
                      <>
                        Leave unchecked to merge: anything already annotated but
                        absent from the file is left alone.
                      </>
                    )}
                  </div>
                </span>
              </label>
            </>
          }
          confirmLabel={replaceOnImport ? "Replace and import" : "Import"}
          onConfirm={() => handleImportAnnotations(pendingImport, replaceOnImport)}
          onCancel={() => setPendingImport(null)}
        />
      )}

      {/* Import summary. Deliberately a persistent panel and not a toast:
          it can carry 40 skipped table names, and "nothing was checked against
          the live schema" must not disappear on a timer. Only rendered when
          something needs saying — a clean, fully-validated import just toasts. */}
      {importResult &&
        (!importResult.validated_against_live_schema ||
          importResult.warnings.length > 0 ||
          importResult.skipped_unknown_tables.length > 0 ||
          importResult.skipped_unauthorized_tables.length > 0 ||
          importResult.skipped_unknown_columns > 0 ||
          importResult.skipped_relationships_unresolved.length > 0 ||
          importResult.skipped_relationships_unauthorized.length > 0 ||
          importResult.imported_unverified_relationships.length > 0 ||
          importResult.skipped_query_rules.length > 0 ||
          (importResult.skipped_rule_required_tables ?? []).length > 0 ||
          importResult.skipped_relationships_duplicate > 0) && (
          <div
            className="card card-pad"
            style={{
              marginBottom: 16,
              borderColor: "var(--status-warn-border, var(--border-strong))",
            }}
          >
            <div className="row" style={{ alignItems: "center", gap: 8, marginBottom: 8 }}>
              <Icon name="alert" size={16} />
              {/* The panel also opens for things that were WRITTEN but are
                  worth reviewing, so the heading must not always claim a skip. */}
              <strong style={{ fontSize: 14 }}>
                {importResult.skipped_unknown_tables.length > 0 ||
                importResult.skipped_unauthorized_tables.length > 0 ||
                importResult.skipped_unknown_columns > 0 ||
                importResult.skipped_relationships_unresolved.length > 0 ||
                importResult.skipped_relationships_unauthorized.length > 0
                  ? "Annotations imported with items skipped"
                  : "Annotations imported — worth a look"}
              </strong>
              <span className="pill" style={{ fontSize: 10.5 }}>
                {importResult.mode}
              </span>
              <button
                className="btn btn-ghost btn-sm"
                style={{ marginLeft: "auto" }}
                onClick={() => setImportResult(null)}
              >
                Dismiss
              </button>
            </div>

            <div className="faint" style={{ fontSize: 12.5, marginBottom: 8 }}>
              Wrote {importResult.tables_created + importResult.tables_updated} table
              {" "}and {importResult.columns_created + importResult.columns_updated} column
              {" "}annotation(s), {importResult.relationships_created} relationship(s).
              {importResult.mode === "replace" &&
                ` Replaced ${importResult.tables_deleted} table and ${importResult.columns_deleted} column annotation(s).`}
            </div>

            {!importResult.validated_against_live_schema && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                <strong>Not checked against the live schema.</strong> Annotations may
                have been written for tables or columns that no longer exist — run
                Schema Drift to confirm.
              </div>
            )}

            {importResult.skipped_unknown_tables.length > 0 && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                <strong>
                  {importResult.skipped_unknown_tables.length} table(s) skipped
                </strong>{" "}
                — not present in this database:{" "}
                <span className="mono">
                  {importResult.skipped_unknown_tables.slice(0, 12).join(", ")}
                  {importResult.skipped_unknown_tables.length > 12 ? " …" : ""}
                </span>
              </div>
            )}

            {importResult.skipped_unauthorized_tables.length > 0 && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                <strong>
                  {importResult.skipped_unauthorized_tables.length} table(s) skipped
                </strong>{" "}
                — you do not have access to them.
              </div>
            )}

            {importResult.skipped_unknown_columns > 0 && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                {importResult.skipped_unknown_columns} column(s) skipped — not present
                on their table here.
              </div>
            )}

            {/* Relationships were previously invisible here, so a dropped join
                looked like the import had silently ignored it. Name them. */}
            {importResult.skipped_relationships_unresolved.length > 0 && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                <strong>
                  {importResult.skipped_relationships_unresolved.length} discovered
                  relationship(s) skipped
                </strong>{" "}
                — an endpoint table or column is not present here, and a discovered
                edge&apos;s value-overlap evidence does not carry to a database that
                lacks it:{" "}
                <span className="mono">
                  {importResult.skipped_relationships_unresolved.slice(0, 8).join(", ")}
                  {importResult.skipped_relationships_unresolved.length > 8 ? " …" : ""}
                </span>
              </div>
            )}

            {importResult.skipped_relationships_unauthorized.length > 0 && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                <strong>
                  {importResult.skipped_relationships_unauthorized.length}{" "}
                  relationship(s) skipped
                </strong>{" "}
                — they name a table you do not have access to.
              </div>
            )}

            {/* Written, not skipped. A relationship you typed by hand is kept
                even when its endpoint is missing, because the relationships
                editor accepts exactly the same names without checking — but a
                typo should still be visible rather than becoming a silent
                phantom join hint. */}
            {importResult.imported_unverified_relationships.length > 0 && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                <strong>
                  {importResult.imported_unverified_relationships.length}{" "}
                  relationship(s) imported but unverified
                </strong>{" "}
                — kept because you created them by hand, though an endpoint table
                or column was not found in this database:{" "}
                <span className="mono">
                  {importResult.imported_unverified_relationships
                    .slice(0, 8)
                    .join(", ")}
                  {importResult.imported_unverified_relationships.length > 8
                    ? " …"
                    : ""}
                </span>
              </div>
            )}

            {/* Query rules (export format v5) whose trigger tables are not in
                this database are dropped rather than written — a rule that
                could never fire. Named, like skipped tables. */}
            {/* Rule-required tables this database lacks were removed from
                their rule's list (format v6); the rules themselves were kept. */}
            {(importResult.skipped_rule_required_tables ?? []).length > 0 && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                <strong>Required tables removed from {importResult.skipped_rule_required_tables.length} rule(s)</strong>
                {" "}— not present in this database:{" "}
                <span className="mono">{importResult.skipped_rule_required_tables.slice(0, 6).join("; ")}</span>
              </div>
            )}

            {importResult.skipped_query_rules.length > 0 && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                <strong>{importResult.skipped_query_rules.length} query rule(s) skipped</strong>
                {" "}— <span className="mono">
                  {importResult.skipped_query_rules.slice(0, 6).join("; ")}
                  {importResult.skipped_query_rules.length > 6 ? " …" : ""}
                </span>
              </div>
            )}

            {importResult.skipped_relationships_duplicate > 0 && (
              <div style={{ fontSize: 12.5, marginBottom: 6 }}>
                {importResult.skipped_relationships_duplicate} relationship(s) already
                existed here and were left as they are.
              </div>
            )}

            {importResult.warnings.map((w, i) => (
              <div key={i} className="faint" style={{ fontSize: 12.5, marginBottom: 4 }}>
                {w}
              </div>
            ))}
          </div>
        )}

      {/* Tab bar — mirrors the pattern used inside TableAnnotationView.
          Left tab is the existing table grid; right tab is the new schema-
          matching discovery pipeline's review queue. */}
      <div className="tabs">
        <button
          className={`tab${tab === "tables" ? " active" : ""}`}
          onClick={() => setTab("tables")}
        >
          Tables{allObjects.length ? ` (${allObjects.length})` : ""}
        </button>
        <button
          className={`tab${tab === "discovery" ? " active" : ""}`}
          onClick={() => setTab("discovery")}
        >
          Schema Discovery
        </button>
        <button
          className={`tab${tab === "drift" ? " active" : ""}`}
          onClick={() => setTab("drift")}
        >
          Schema Drift
          {(driftData?.drift_table_count ?? 0) > 0 && (
            <span
              className="pill pill-amber"
              style={{ fontSize: 10, marginLeft: 6 }}
            >
              {driftData?.drift_table_count}
            </span>
          )}
        </button>
        {/* Value grounding (ORBHRM accuracy plan, B1): declared code-lookup
            tables and their domain catalog. */}
        <button
          className={`tab${tab === "codes" ? " active" : ""}`}
          onClick={() => setTab("codes")}
        >
          Code Annotations
        </button>
        {/* Datasource query rules: short conventions the data team writes
            once and every SQL prompt for this schema then reads. */}
        <button
          className={`tab${tab === "rules" ? " active" : ""}`}
          onClick={() => setTab("rules")}
        >
          Query Rules
        </button>
        {/* Thumbs-down review queue: a curator turns user feedback into a
            known mistake or a rule (nothing reaches a prompt unreviewed). */}
        <button
          className={`tab${tab === "feedback" ? " active" : ""}`}
          onClick={() => setTab("feedback")}
        >
          Feedback
        </button>
      </div>

      {/* Page-level drift banner (US 116892). The per-table banner inside
          TableAnnotationView only appears once you've already opened the
          affected table — which you can't do if you don't know which one it
          is. This is the entry point the acceptance criteria ask for. */}
      {tab === "tables" && (driftData?.drift_table_count ?? 0) > 0 && (
        <div
          className="card card-pad row"
          style={{
            gap: 13,
            alignItems: "flex-start",
            marginBottom: 16,
            background: "var(--warn-soft)",
            border: "none",
          }}
        >
          <Icon
            name="refresh"
            size={18}
            style={{ color: "var(--warn)", marginTop: 1, flexShrink: 0 }}
          />
          <div style={{ flex: 1 }}>
            <b style={{ fontSize: 13.5 }}>Schema drift detected</b>
            <p className="muted" style={{ margin: "3px 0 0", fontSize: 13 }}>
              {driftData?.drift_table_count} table
              {driftData?.drift_table_count === 1 ? " has" : "s have"} dropped
              or review-pending changes. Tables marked <b>Stale</b> no longer
              exist in the source database; <b>Needs review</b> means
              annotations may no longer match the live schema.
            </p>
          </div>
          <button
            className="btn btn-subtle btn-sm"
            onClick={() => setTab("drift")}
          >
            Review drift
          </button>
        </div>
      )}

      {tab === "discovery" ? (
        <SchemaDiscoveryTab source={source} schema={schema} />
      ) : tab === "codes" ? (
        <CodeDomainsTab
          source={source}
          schema={schema}
          lookup={lookup}
          onLookupChange={onLookupChange}
          canEdit={canEdit}
        />
      ) : tab === "rules" ? (
        <QueryRulesTab source={source} schema={schema} canEdit={canEdit} />
      ) : tab === "feedback" ? (
        <FeedbackReviewTab source={source} schema={schema} canEdit={canEdit} />
      ) : tab === "drift" ? (
        <SchemaDriftTab
          source={source}
          schema={schema}
          onReconciled={() => mutateDrift()}
          driftSummary={driftData ?? null}
          onTableSelected={onTableSelected}
        />
      ) : (
        <>
          {/* Search bar */}
          <div className="card card-pad" style={{ marginBottom: 16 }}>
            <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
              <Icon
                name="search"
                size={16}
                style={{ color: "var(--text-faint)" }}
              />
              <input
                className="input"
                placeholder={`Search tables`}
                value={searchQuery}
                onChange={(e) => handleSearch(e.target.value)}
                style={{ flex: 1, padding: "8px 12px" }}
              />
              {searchQuery && (
                <button
                  type="button"
                  title="Clear search"
                  onClick={() => handleSearch("")}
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

          {/* Loading state */}
          {loading && (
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
              Loading tables
            </div>
          )}

          {/* Error state */}
          {error && !loading && (
            <ErrorNotice
              error={error}
              action={
                <button className="btn btn-ghost btn-sm" onClick={() => loadAllTables()}>
                  Retry
                </button>
              }
            />
          )}

          {/* Empty state.
              Gated on displayObjects, NOT totalObjects. totalObjects counts
              only LIVE tables, while displayObjects also includes the
              synthesized stale-only cards — so repointing at a schema that
              retains none of the annotated tables made both this card and the
              results grid true at once, rendering "No objects in {schema}"
              directly above a grid of stale tables. */}
          {!loading &&
            !error &&
            (searchResults !== null
              ? searchResults.length === 0
              : displayObjects.length === 0) && (
              <div className="empty-state">
                <div className="es-ic">
                  <Icon name="table" size={22} />
                </div>
                <h3>
                  {searchResults !== null
                    ? "No matching tables"
                    : `No objects in ${schema}`}
                </h3>
                <p>
                  {searchResults !== null
                    ? "Try a different search term"
                    : "The schema may be empty or the credentials may have limited permissions."}
                </p>
              </div>
            )}

          {/* Results grid */}
          {!loading && !error && displayObjects.length > 0 && (
            <>
              {/* Summary + filter row */}
              <div className="between" style={{ marginBottom: 16 }}>
                <span
                  style={{
                    fontSize: 14,
                    fontWeight: 600,
                    color: "var(--text)",
                  }}
                >
                  {searchResults !== null
                    ? `${displayObjects.length} result${displayObjects.length !== 1 ? "s" : ""}`
                    : `${displayObjects.length} table${displayObjects.length !== 1 ? "s" : ""}`}
                </span>
                {/* Shown for searches too. The grid slices search results to
                    PAGE_SIZE exactly like the browse list, so hiding the range
                    meant a search reporting "37 results" rendered 12 cards with
                    nothing indicating the other 25 existed. */}
                {displayObjects.length > 0 && (
                  <span style={{ fontSize: 12, color: "var(--text-faint)" }}>
                    {`Showing ${startIdx + 1}–${Math.min(endIdx, displayObjects.length)}`}
                  </span>
                )}
              </div>

              {/* Card grid — .tables-grid (design.css) rather than an inline
                `repeat(2, 1fr)`. The inline version was fixed at two columns
                at every width, so on a phone each table card was ~150px wide
                and its monospace table name overflowed; it also ignored the
                responsive rule that already existed for this exact grid. */}
              <div className="tables-grid" style={{ marginBottom: 24 }}>
                {pageObjects.map((obj) => (
                  <TableCard
                    key={`${obj.type}-${obj.name}`}
                    obj={obj}
                    onClick={() => onTableSelected(obj)}
                    locked={!isNameAllowed(allowedTables, obj.name)}
                    drift={driftByTable[obj.name]}
                    isLookup={!!findLookup(obj.name)}
                  />
                ))}
              </div>

              {/* Pagination controls */}
              {/* Was `!searchResults && …`, which hid the pager for ANY
                  search (an empty array is truthy, so even a no-result search
                  suppressed it). displayObjects is already the search results
                  when a search is active and is paginated identically, so the
                  controls apply verbatim — the remaining pages were simply
                  unreachable. */}
              {totalPages > 1 && (
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: "8px",
                    padding: "16px",
                    borderTop: "1px solid var(--border-soft)",
                  }}
                >
                  <button
                    className="btn btn-ghost btn-sm"
                    onClick={() => onPageChange(1)}
                    disabled={page === 1}
                  >
                    ⟨⟨
                  </button>
                  <button
                    className="btn btn-ghost btn-sm"
                    onClick={() => onPageChange(Math.max(1, page - 1))}
                    disabled={page === 1}
                  >
                    ⟨
                  </button>

                  {/* Page numbers */}
                  <div
                    style={{
                      display: "flex",
                      gap: "4px",
                      alignItems: "center",
                    }}
                  >
                    {Array.from(
                      {
                        length: Math.min(5, totalPages),
                      },
                      (_, i) => {
                        const startPage = Math.max(
                          1,
                          page - Math.floor(5 / 2),
                        );
                        const pageNum = startPage + i;
                        if (pageNum > totalPages) return null;
                        return (
                          <button
                            key={pageNum}
                            className={`btn btn-sm ${
                              page === pageNum ? "btn-primary" : "btn-ghost"
                            }`}
                            onClick={() => onPageChange(pageNum)}
                            style={{
                              minWidth: "32px",
                            }}
                          >
                            {pageNum}
                          </button>
                        );
                      },
                    )}
                  </div>

                  <button
                    className="btn btn-ghost btn-sm"
                    onClick={() =>
                      onPageChange(Math.min(totalPages, page + 1))
                    }
                    disabled={page === totalPages}
                  >
                    ⟩
                  </button>
                  <button
                    className="btn btn-ghost btn-sm"
                    onClick={() => onPageChange(totalPages)}
                    disabled={page === totalPages}
                  >
                    ⟩⟩
                  </button>
                </div>
              )}
            </>
          )}
        </>
      )}
    </div>
  );
}

/* ─── Table Annotation View ─── */

function TableAnnotationView({
  source,
  table,
  schema,
  onBack,
  activeTab,
  onTabChange,
}: {
  source: DatasourceRecord;
  table: SchemaObject;
  schema: string;
  onBack: () => void;
  /** Controlled by the page via the `sub` query param, so a refresh while
   *  reviewing relationships doesn't silently drop you back to Columns. */
  activeTab: TableSubTab;
  onTabChange: (next: TableSubTab) => void;
}) {
  const { user } = useAuth();
  // Declared lookup table? (0026) Only those get the "Data" sub-tab: this is a
  // lookup-row annotator, not a general data viewer, and the backend refuses
  // to read rows of an undeclared table anyway.
  const { findByTable: findLookup } = useCodeLookupSources(source.id, schema);
  const lookupSource = findLookup(table.name);
  // Whole-datasource/table read access already got the user here (locked
  // table cards block entry otherwise) — this is the SEPARATE permission for
  // triggering AI generation specifically, checked again by the backend
  // (annotations/router.py::generate_table_annotations) regardless of this
  // client-side gate.
  const canGenerate = hasRole(user.roles, "feat:annotation:generate");
  // Gates every WRITE action on this page (save annotations, relationships,
  // stale-metadata delete) — separate from canGenerate above, and separate
  // from the table-level read access that got the user into this view at
  // all. Mirrors annotations/router.py's EditPerm dependency exactly; the
  // backend re-checks this independently on every mutating request
  // regardless of this client-side gate.
  const canEdit = hasRole(user.roles, "feat:annotation:edit");

  // URL-owned (see the prop docs above) rather than local state.
  const setActiveTab = onTabChange;
  const [annotationDrafts, setAnnotationDrafts] = useState<
    Record<string, string>
  >({});
  // PII flag + sensitivity tag, keyed by column name — mirrors annotationDrafts'
  // shape/lifecycle exactly (loaded together, saved together via the same
  // "Save annotations" button and PUT endpoint) so the two stay in sync.
  const [governanceDrafts, setGovernanceDrafts] = useState<
    Record<string, GovernanceDraft>
  >({});
  const [tableDesc, setTableDesc] = useState("");
  const [tableMetadataDraft, setTableMetadataDraft] = useState<MetadataDraft>(() => annotationMetadataDraft());
  const [columnMetadataDrafts, setColumnMetadataDrafts] = useState<Record<string, MetadataDraft>>({});
  // Which structured-metadata cards are open: column names, plus TABLE_META
  // for the table's own card. Several stay open at once on purpose —
  // annotators compare columns side by side. Not persisted: a fresh table
  // starts collapsed.
  const [openMeta, setOpenMeta] = useState<Set<string>>(() => new Set());
  const toggleMeta = (key: string) =>
    setOpenMeta((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  // Table-level data-quality flag + note (Phase C1) — e.g. a table that stopped
  // receiving data. Saved with the description.
  const [tableDqFlag, setTableDqFlag] = useState<DataQualityFlag | null>(null);
  const [tableDqNote, setTableDqNote] = useState("");
  // Join rule being edited on an EXISTING relationship (Phase C2): id -> draft.
  const [editingRule, setEditingRule] = useState<{ id: string; text: string } | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [generating, setGenerating] = useState(false);
  const [generateError, setGenerateError] = useState<string | null>(null);
  // "Generate with AI" (2026-10-27): suggestions land as UNSAVED drafts.
  // generateInfo feeds the review banner; aiTouched marks the columns (and
  // TABLE_META) that received suggestions, cleared on the next Save.
  const [generateInfo, setGenerateInfo] = useState<{
    fields: number;
    skipped: number;
    sampledRows: number;
    method: string;
    governed: string[];
    warnings: string[];
    done: boolean;
  } | null>(null);
  const [aiTouched, setAiTouched] = useState<Set<string>>(() => new Set());
  const [generatingColumn, setGeneratingColumn] = useState<string | null>(null);
  const [overwriteExisting, setOverwriteExisting] = useState(false);
  const [savedOk, setSavedOk] = useState(false);
  const [addingRel, setAddingRel] = useState(false);
  const [relSaving, setRelSaving] = useState(false);
  // The relationship awaiting delete confirmation.
  const [pendingDeleteRel, setPendingDeleteRel] = useState<Relationship | null>(
    null,
  );
  // The stale column annotation awaiting delete confirmation (US 116892
  // follow-up — permanently purges a dropped column's tracking metadata).
  const [pendingDeleteColumn, setPendingDeleteColumn] = useState<string | null>(
    null,
  );
  const [deletingColumn, setDeletingColumn] = useState(false);
  // Whether the whole (stale) table's annotation metadata delete is pending
  // confirmation — same permanent-purge action, scoped to the table.
  const [confirmDeleteTable, setConfirmDeleteTable] = useState(false);
  const [deletingTable, setDeletingTable] = useState(false);
  // Single-table export / import and DDL-comment import (2026-10-27).
  const [exportingTable, setExportingTable] = useState(false);
  const [pendingTableImport, setPendingTableImport] = useState<File | null>(null);
  const [showCommentImport, setShowCommentImport] = useState(false);
  // Which import the unsaved-edits warning is holding back, if any.
  const [confirmDiscard, setConfirmDiscard] = useState<"file" | "comments" | null>(null);
  const tableImportInputRef = useRef<HTMLInputElement | null>(null);
  const [newRel, setNewRel] = useState<RelationshipCreatePayload>({
    from_table: table.name,
    from_column: "",
    to_table: "",
    to_column: "",
    relationship_type: "many-to-one",
  });

  // Reads — SWR keyed by source/schema/table, so switching tables just
  // switches keys (a fresh loading/error cycle per key) instead of a manual
  // Promise.all + loading/error useState trio.
  const {
    data: columnsData,
    isLoading: columnsLoading,
    error: columnsError,
    mutate: mutateColumns,
  } = useSWR<ColumnMetaListResult>(
    getDatasourceColumns(source.id, schema, table.name),
    get,
  );
  const {
    data: annotData,
    isLoading: annotLoading,
    error: annotError,
    mutate: mutateAnnotations,
  } = useSWR<TableAnnotationResult>(
    getTableAnnotations(source.id, schema, table.name),
    get,
    // Switching to reference material and back must not reseed unsaved edits.
    { revalidateOnFocus: false, revalidateOnReconnect: false },
  );
  const {
    data: relData,
    isLoading: relsLoading,
    mutate: mutateRelationships,
  } = useSWR<RelationshipListResult>(
    getSchemaRelationships(source.id, schema),
    get,
  );

  const columnMeta = columnsData?.columns ?? [];
  const relationships = relData?.relationships ?? [];
  const metaLoading = columnsLoading || annotLoading;
  // A genuinely-dropped table (is_stale=true) has no live row left to browse
  // at all, so the live-columns fetch 404s by design — that's expected, not
  // a real error, and previously blocked the whole view (including the
  // stale-only column rows below and the delete-metadata action) behind an
  // error card. Only surface columnsError once annotData has loaded AND
  // confirmed the table is NOT stale.
  const loadError =
    (annotData && annotData.is_stale ? null : columnsError) ?? annotError;
  const metaError = loadError
    ? loadError instanceof Error
      ? loadError.message
      : "Failed to load table data"
    : null;

  // Schema deviation tracking (US 116892) — derived straight from annotData,
  // already fetched above, so the drift banner needs zero extra network calls.
  const tableNeedsReview = annotData?.needs_review ?? false;
  const tableIsStale = annotData?.is_stale ?? false;
  const anyColumnNeedsReview = (annotData?.column_annotations ?? []).some(
    (c) => c.needs_review,
  );

  // Columns whose annotation row is stale (dropped from the live schema) but
  // absent from the live column list — these would otherwise vanish
  // entirely from the table below instead of rendering greyed out.
  const liveColumnNames = new Set(columnMeta.map((c) => c.name));
  const staleOnlyColumns = (annotData?.column_annotations ?? []).filter(
    (a) => a.is_stale && !liveColumnNames.has(a.column_name),
  );
  // Lookup so live rows can show a "needs review" badge without a second pass.
  const annotationByColumn: Record<string, ColumnAnnotationItem> = {};
  (annotData?.column_annotations ?? []).forEach((a) => {
    annotationByColumn[a.column_name] = a;
  });

  // Annotation/description drafts are user-editable, so they're local state
  // seeded from the SWR data (re-seeded whenever it changes — i.e. on first
  // load and whenever the table/schema/source key changes) rather than
  // rendered directly from `annotData`.
  useEffect(() => {
    if (!annotData) return;
    setTableDesc(annotData.description ?? "");
    setTableMetadataDraft(annotationMetadataDraft(annotData));
    setTableDqFlag(annotData.data_quality_flag ?? null);
    setTableDqNote(annotData.coverage_note ?? "");
    const drafts: Record<string, string> = {};
    const governance: Record<string, GovernanceDraft> = {};
    const structured: Record<string, MetadataDraft> = {};
    annotData.column_annotations.forEach((a) => {
      structured[a.column_name] = annotationMetadataDraft(a);
      drafts[a.column_name] = a.annotation ?? "";
      governance[a.column_name] = {
        pii_flag: a.pii_flag ?? false,
        sensitivity_tag: a.sensitivity_tag ?? null,
        data_quality_flag: a.data_quality_flag ?? null,
        coverage_note: a.coverage_note ?? "",
      };
    });
    setAnnotationDrafts(drafts);
    setGovernanceDrafts(governance);
    setColumnMetadataDrafts(structured);
  }, [annotData]);

  const { trigger: triggerSaveAnnotations, isMutating: saving } =
    useSWRMutation(
      putTableAnnotations(source.id, schema, table.name),
      (url: string, { arg }: { arg: TableAnnotationPutPayload }) =>
        put<TableAnnotationResult, TableAnnotationPutPayload>(url, arg),
    );
  const { trigger: triggerAddRelationship } = useSWRMutation(
    postSchemaRelationship(source.id, schema),
    (url: string, { arg }: { arg: RelationshipCreatePayload }) =>
      post<Relationship, RelationshipCreatePayload>(url, arg),
  );
  // Keyed on a constant string, not the target URL — which relationship is
  // deleted varies per row/call (same convention as the Shared-files drawer's
  // per-artifact download/delete triggers in component/modal/Modals.tsx).
  const { trigger: triggerDeleteRelationship } = useSWRMutation(
    "relationship-delete",
    (_key: string, { arg }: { arg: string }) =>
      del(deleteSchemaRelationship(source.id, schema, arg)),
  );
  // Permanently purge a dropped column's/table's annotation metadata
  // (US 116892 follow-up) — only ever valid while the target is is_stale;
  // the backend 409s otherwise.
  const { trigger: triggerDeleteColumnAnnotation } = useSWRMutation(
    "column-annotation-delete",
    (_key: string, { arg }: { arg: string }) =>
      del(deleteColumnAnnotation(source.id, schema, table.name, arg)),
  );
  const { trigger: triggerDeleteTableAnnotation } = useSWRMutation(
    "table-annotation-delete",
    () => del(deleteTableAnnotation(source.id, schema, table.name)),
  );

  const tableRelationships = relationships.filter(
    (r) => r.from_table === table.name || r.to_table === table.name,
  );

  async function handleDeleteColumnAnnotation(columnName: string) {
    setPendingDeleteColumn(null);
    setDeletingColumn(true);
    try {
      await triggerDeleteColumnAnnotation(columnName);
      mutateAnnotations();
    } catch (err) {
      toast.error(
        err instanceof Error
          ? err.message
          : "Failed to delete column annotation",
      );
    } finally {
      setDeletingColumn(false);
    }
  }

  async function handleDeleteTableAnnotation() {
    setConfirmDeleteTable(false);
    setDeletingTable(true);
    try {
      await triggerDeleteTableAnnotation();
      toast.success(`Deleted annotation metadata for ${table.name}.`);
      // Nothing left to show — the table's whole annotation record is gone.
      onBack();
    } catch (err) {
      toast.error(
        err instanceof Error
          ? err.message
          : "Failed to delete table annotation",
      );
      setDeletingTable(false);
    }
  }

  /**
   * Only what the drafts change relative to the stored annotations. Shared by
   * Save and by the unsaved-edits guard below, so "is anything unsaved?" is
   * answered by exactly the comparison Save would send. Throws on invalid
   * structured metadata (e.g. malformed value-semantics JSON).
   */
  function buildSavePayload(): TableAnnotationPutPayload {
    return {
      ...annotationMetadataPatch(tableMetadataDraft, annotData, "table"),
      ...(tableDesc !== (annotData?.description ?? "") ? { description: tableDesc.trim() || null } : {}),
      ...(tableDqFlag !== (annotData?.data_quality_flag ?? null) ? { data_quality_flag: tableDqFlag } : {}),
      ...(tableDqNote !== (annotData?.coverage_note ?? "") ? { coverage_note: tableDqNote.trim() || null } : {}),
      annotations: columnMeta.flatMap((col) => {
        const stored = annotationByColumn[col.name];
        const governance = governanceDrafts[col.name] ?? EMPTY_GOVERNANCE;
        let structured;
        try {
          structured = annotationMetadataPatch(columnMetadataDrafts[col.name] ?? annotationMetadataDraft(), stored, "column");
        } catch (error) {
          throw new Error(`${col.name}: ${error instanceof Error ? error.message : "Invalid metadata"}`);
        }
        const annotation = annotationDrafts[col.name] ?? "";
        const patch = {
          ...structured,
          ...(annotation !== (stored?.annotation ?? "") ? { annotation: annotation.trim() || null } : {}),
          ...(governance.pii_flag !== (stored?.pii_flag ?? false) ? { pii_flag: governance.pii_flag } : {}),
          ...(governance.sensitivity_tag !== (stored?.sensitivity_tag ?? null) ? { sensitivity_tag: governance.sensitivity_tag } : {}),
          ...(governance.data_quality_flag !== (stored?.data_quality_flag ?? null) ? { data_quality_flag: governance.data_quality_flag } : {}),
          ...(governance.coverage_note !== (stored?.coverage_note ?? "") ? { coverage_note: governance.coverage_note.trim() || null } : {}),
        };
        return Object.keys(patch).length ? [{ column_name: col.name, ...patch }] : [];
      }),
    };
  }

  /** True when Save would send something — the import paths warn first,
   *  because reloading after an import reseeds every draft. A draft that
   *  cannot even be serialised (invalid JSON) counts as unsaved work. */
  function hasUnsavedChanges(): boolean {
    if (!annotData) return false;
    try {
      const { annotations, ...tableFields } = buildSavePayload();
      return annotations.length > 0 || Object.keys(tableFields).length > 0;
    } catch {
      return true;
    }
  }

  /** Download this table's annotations. Exports the SAVED state. */
  async function handleExportTable() {
    setExportingTable(true);
    try {
      const blob = await get<Blob>(getTableAnnotationExport(source.id, schema, table.name), {
        responseFormat: "blob",
      });
      saveBlob(blob, buildAnnotationExportFilename(source.name, schema, table.name));
      if (hasUnsavedChanges()) {
        toast.info("Exported the saved annotations — your unsaved edits are not in the file.");
      } else {
        toast.success("Table annotations exported.");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Export failed");
    } finally {
      setExportingTable(false);
    }
  }

  /** Both imports reload the table afterwards, which reseeds every draft —
   *  so with unsaved edits, ask first. */
  function startTableImport(kind: "file" | "comments") {
    if (hasUnsavedChanges()) setConfirmDiscard(kind);
    else openTableImport(kind);
  }

  function openTableImport(kind: "file" | "comments") {
    // A programmatic click is allowed here: we are still inside the user's
    // click (the button, or the ConfirmModal's Continue).
    if (kind === "file") tableImportInputRef.current?.click();
    else setShowCommentImport(true);
  }

  function handleTableFilePicked(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    // Reset so picking the same file again still fires onChange.
    e.target.value = "";
    if (file) setPendingTableImport(file);
  }

  async function handleSave() {
    setSaveError(null);
    setSavedOk(false);
    try {
      const payload = buildSavePayload();
      const saved = await triggerSaveAnnotations(payload);
      if (saved) mutateAnnotations(saved, { revalidate: false });
      setAiTouched(new Set());
      setGenerateInfo(null);
      setSavedOk(true);
      setTimeout(() => setSavedOk(false), 2500);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Save failed";
      setSaveError(msg);
      toast.error(msg);
    }
  }

  /**
   * Apply one "Generate with AI" event to the drafts. Nothing is saved here —
   * the server no longer writes either; Save does, after review.
   *
   * `overwriteText` decides whether a description the user already has in the
   * draft is replaced; `overwriteMeta` does the same for structured fields.
   * The server only asked the model for fields that were EMPTY when it read
   * them, but the user may have typed since, so the draft is re-checked here.
   */
  function applyGeneratedEvent(
    event: string,
    data: {
      description?: string | null;
      column_name?: string;
      annotation?: string | null;
      metadata?: Record<string, unknown>;
      sampled_rows?: number;
      method?: string;
      governed?: string[];
      warnings?: string[];
      skipped_count?: number;
      message?: string;
    },
    overwriteText: boolean,
    overwriteMeta: boolean,
  ) {
    if (event === "profile") {
      setGenerateInfo((prev) => ({
        fields: prev?.fields ?? 0,
        skipped: prev?.skipped ?? 0,
        sampledRows: data.sampled_rows ?? 0,
        method: data.method ?? "none",
        governed: data.governed ?? [],
        warnings: data.warnings ?? [],
        done: false,
      }));
    } else if (event === "table") {
      const description = (data.description ?? "").trim();
      if (description) {
        setTableDesc((prev) => (overwriteText || !prev.trim() ? description : prev));
      }
      if (data.metadata && Object.keys(data.metadata).length) {
        setTableMetadataDraft((prev) => mergeSuggestedMetadata(prev, data.metadata, overwriteMeta).draft);
        setOpenMeta((prev) => new Set(prev).add(TABLE_META));
      }
      const count = (description ? 1 : 0) + Object.keys(data.metadata ?? {}).length;
      setGenerateInfo((prev) => (prev ? { ...prev, fields: prev.fields + count } : prev));
      setAiTouched((prev) => new Set(prev).add(TABLE_META));
    } else if (event === "column" && data.column_name) {
      const name = data.column_name;
      const text = (data.annotation ?? "").trim();
      if (text) {
        setAnnotationDrafts((p) => (overwriteText || !(p[name] ?? "").trim() ? { ...p, [name]: text } : p));
      }
      if (data.metadata && Object.keys(data.metadata).length) {
        setColumnMetadataDrafts((p) => ({
          ...p,
          [name]: mergeSuggestedMetadata(p[name] ?? annotationMetadataDraft(), data.metadata, overwriteMeta).draft,
        }));
        // Open the card so the suggestion is reviewed, not just accepted.
        setOpenMeta((prev) => new Set(prev).add(name));
      }
      const count = (text ? 1 : 0) + Object.keys(data.metadata ?? {}).length;
      setGenerateInfo((prev) => (prev ? { ...prev, fields: prev.fields + count } : prev));
      setAiTouched((prev) => new Set(prev).add(name));
    } else if (event === "done") {
      setGenerateInfo((prev) => ({
        fields: prev?.fields ?? 0,
        sampledRows: prev?.sampledRows ?? 0,
        method: prev?.method ?? "none",
        governed: prev?.governed ?? [],
        warnings: prev?.warnings ?? [],
        skipped: data.skipped_count ?? 0,
        done: true,
      }));
    } else if (event === "error") {
      setGenerateError(data.message ?? "Generation failed");
    }
  }

  /** Whole table: every empty field (or every field with "Overwrite existing"). */
  async function handleGenerateWithAI() {
    setGenerating(true);
    setGenerateError(null);
    setGenerateInfo(null);
    try {
      await postEventStream(
        postGenerateAnnotations,
        {
          datasource_id: source.id,
          schema_name: schema,
          table_name: table.name,
          overwrite: overwriteExisting,
        },
        (event, data) => applyGeneratedEvent(event, data, overwriteExisting, overwriteExisting),
      );
    } catch (err) {
      setGenerateError(
        err instanceof Error ? err.message : "Generation failed",
      );
    } finally {
      setGenerating(false);
    }
  }

  /** Per-row "regenerate with AI" icon — one column. Its description is always
   *  replaced (clicking the icon is the request); its structured fields only
   *  where empty, unless "Overwrite existing" is ticked. */
  async function handleGenerateColumn(columnName: string) {
    setGeneratingColumn(columnName);
    setGenerateError(null);
    try {
      await postEventStream(
        postGenerateAnnotations,
        {
          datasource_id: source.id,
          schema_name: schema,
          table_name: table.name,
          overwrite: overwriteExisting,
          column_name: columnName,
        },
        (event, data) => applyGeneratedEvent(event, data, true, overwriteExisting),
      );
    } catch (err) {
      setGenerateError(
        err instanceof Error ? err.message : "Generation failed",
      );
    } finally {
      setGeneratingColumn(null);
    }
  }

  async function handleAddRelationship() {
    if (
      !newRel.from_column.trim() ||
      !newRel.to_table.trim() ||
      !newRel.to_column.trim()
    )
      return;
    setRelSaving(true);
    try {
      const created = await triggerAddRelationship({
        ...newRel,
        join_condition: newRel.join_condition?.trim() || null,
      });
      if (created) {
        // The backend is idempotent: re-adding an existing relationship (e.g.
        // to attach a join rule) returns THAT row, so replace rather than
        // append or the list shows a duplicate.
        mutateRelationships(
          (prev) =>
            prev && {
              ...prev,
              relationships: prev.relationships.some((r) => r.id === created.id)
                ? prev.relationships.map((r) => (r.id === created.id ? created : r))
                : [...prev.relationships, created],
            },
          { revalidate: false },
        );
      }
      setAddingRel(false);
      setNewRel({
        from_table: table.name,
        from_column: "",
        to_table: "",
        to_column: "",
        relationship_type: "many-to-one",
        join_condition: "",
      });
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "Failed to add relationship";
      setSaveError(msg);
      toast.error(msg);
    } finally {
      setRelSaving(false);
    }
  }

  async function doDeleteRelationship(id: string) {
    setPendingDeleteRel(null);
    try {
      await triggerDeleteRelationship(id);
      mutateRelationships(
        (prev) =>
          prev && {
            ...prev,
            relationships: prev.relationships.filter((r) => r.id !== id),
          },
        { revalidate: false },
      );
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "Failed to delete relationship";
      setSaveError(msg);
      toast.error(msg);
    }
  }

  /**
   * Phase C2 — save (or clear, when blank) one relationship's join rule. Takes
   * effect immediately; it is not part of "Save annotations".
   */
  async function saveJoinRule(relId: string, text: string) {
    try {
      const updated = await patch<Relationship, RelationshipJoinRulePatch>(
        patchSchemaRelationshipJoinRule(source.id, schema, relId),
        { join_condition: text.trim() || null },
      );
      mutateRelationships(
        (prev) =>
          prev && {
            ...prev,
            relationships: prev.relationships.map((r) => (r.id === relId ? updated : r)),
          },
        { revalidate: false },
      );
      setEditingRule(null);
      toast.success(text.trim() ? "Join rule saved." : "Join rule cleared.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to save join rule");
    }
  }

  /** Patches one column's governance draft (PII, sensitivity, data quality) — not yet saved. */
  function updateGovernance(
    columnName: string,
    patch: Partial<GovernanceDraft>,
  ) {
    setGovernanceDrafts((prev) => ({
      ...prev,
      [columnName]: {
        ...EMPTY_GOVERNANCE,
        ...prev[columnName],
        ...patch,
      },
    }));
  }

  const rowsLabel =
    table.row_count > 0 ? table.row_count.toLocaleString() : "—";

  return (
    <div className="page-inner fade-up">
      {/* Back link */}
      <button className="back-link" onClick={onBack}>
        <Icon name="chevronL" /> {source.name}
      </button>

      {/* Header */}
      <div
        className="between"
        style={{ margin: "6px 0 22px", alignItems: "flex-start" }}
      >
        <div className="row" style={{ alignItems: "center", gap: 12 }}>
          <div>
            <h1 className="section-title mono" style={{ marginBottom: 2 }}>
              {table.name}
            </h1>
            <span className="faint" style={{ fontSize: 12.5 }}>
              {rowsLabel} rows · <span className="mono">{schema}</span>
            </span>
          </div>
        </div>
        <div className="header-actions">
          {/* Schema drift banner (US 116892) — derived from annotData, no
              extra network call. is_stale takes priority over needs_review:
              a dropped table has nothing left to "review", it's just gone.
              "⚠" glyph matches this component's existing saveError/generateError pills. */}
          {tableIsStale && (
            <>
              <span className="pill" style={{ padding: "6px 12px" }}>
                ⚠ This table was dropped from the source database
              </span>
              <button
                type="button"
                className="btn btn-danger btn-sm"
                disabled={deletingTable || !canEdit}
                onClick={() => setConfirmDeleteTable(true)}
                title="Permanently delete this table's annotation metadata"
              >
                <Icon name="trash" size={13} />
                {deletingTable ? "Deleting…" : "Delete metadata"}
              </button>
            </>
          )}
          {!tableIsStale && (tableNeedsReview || anyColumnNeedsReview) && (
            <span className="pill pill-amber" style={{ padding: "6px 12px" }}>
              ⚠ Schema drift detected — review pending changes
            </span>
          )}
          {savedOk && (
            <span className="pill pill-green" style={{ padding: "6px 12px" }}>
              <Icon name="check" size={13} /> Saved
            </span>
          )}
          {/* Single-table portability (2026-10-27): the schema export/import
              narrowed to this table, plus the DDL-comment import. Export is
              read-only; the two imports write, so they need the edit role.
              A dropped table cannot take new annotations. */}
          <div className="btn-cluster">
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={handleExportTable}
              disabled={exportingTable}
              title="Download this table's annotations as a JSON file"
            >
              <Icon name="download" size={14} />
              {exportingTable ? "Exporting…" : "Export"}
            </button>
            {canEdit && !tableIsStale && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => startTableImport("file")}
                title="Load this table's annotations from an exported file — with a preview of what changes"
              >
                <Icon name="arrowUp" size={14} />
                Import
              </button>
            )}
            {canEdit && !tableIsStale && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => startTableImport("comments")}
                title="Copy this table's DDL column comments into the column annotations"
              >
                <Icon name="doc" size={14} />
                From comments
              </button>
            )}
            <input
              ref={tableImportInputRef}
              type="file"
              accept="application/json,.json"
              onChange={handleTableFilePicked}
              hidden
            />
          </div>

          <div className="btn-cluster">
          {canGenerate && (
            <>
              <label
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 5,
                  fontSize: 12,
                  color: "var(--text-faint)",
                  cursor: "pointer",
                  whiteSpace: "nowrap",
                }}
                title="If off, columns/description that already have manual text are left untouched"
              >
                <input
                  type="checkbox"
                  checked={overwriteExisting}
                  onChange={(e) => setOverwriteExisting(e.target.checked)}
                />
                Overwrite existing
              </label>
              <button
                className={`btn btn-ai-generate ${generating ? "generating" : ""}`}
                onClick={handleGenerateWithAI}
                disabled={generating || metaLoading || !!generatingColumn}
                title="Generate table and column descriptions with AI"
              >
                <Icon name="sparkle" size={14} />
                {generating ? "Generating…" : "Generate with AI"}
              </button>
            </>
          )}
          <button
            className="btn btn-primary"
            onClick={handleSave}
            disabled={saving || metaLoading || !canEdit}
          >
            <Icon name="check" size={14} />
            {saving ? "Saving…" : "Save annotations"}
          </button>
          </div>
        </div>
      </div>

      {/* Save / AI-generation errors live BELOW the header, full width — not
          as pills inside the button row, where a long message (an LLM
          provider error once arrived as a raw dump with a URL in it) spilled
          over the buttons. ErrorNotice shows only the readable message and
          wraps on any screen width. */}
      {(saveError || generateError) && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8, margin: "-10px 0 18px" }}>
          {saveError && <ErrorNotice error={saveError} fallback="Save failed" />}
          {generateError && <ErrorNotice error={generateError} fallback="Generation failed" />}
        </div>
      )}

      {/* AI suggestions are drafts until Save — say so, and say what the
          model was (and was not) shown. */}
      {generateInfo?.done && (
        <div className="inline-banner info" style={{ marginBottom: 16 }}>
          <Icon name="sparkle" size={15} />
          <div style={{ flex: 1 }}>
            <div>
              {generateInfo.fields > 0 ? (
                <>
                  AI filled <b>{generateInfo.fields}</b> field{generateInfo.fields === 1 ? "" : "s"}
                  {generateInfo.sampledRows > 0
                    ? ` using a sample of ${generateInfo.sampledRows.toLocaleString()} rows${
                        generateInfo.method === "first_rows" ? " (first rows, not random)" : ""
                      }`
                    : " from column names and types only"}
                  . Nothing is saved yet — review the highlighted columns, then press Save annotations.
                </>
              ) : (
                <>AI had nothing to add{generateInfo.skipped ? ` — ${generateInfo.skipped} columns were already complete` : ""}.</>
              )}
            </div>
            {generateInfo.governed.length > 0 && (
              <div className="field-hint" style={{ marginTop: 4 }}>
                Values withheld for {generateInfo.governed.length} governed column
                {generateInfo.governed.length === 1 ? "" : "s"} (PII / confidential — statistics only):{" "}
                <span className="mono">{generateInfo.governed.slice(0, 8).join(", ")}</span>
                {generateInfo.governed.length > 8 ? " …" : ""}
              </div>
            )}
            {generateInfo.warnings.map((w) => (
              <div key={w} className="field-hint" style={{ marginTop: 4 }}>{w}</div>
            ))}
          </div>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setGenerateInfo(null)}>
            Dismiss
          </button>
        </div>
      )}

      {/* Unsaved edits would be overwritten when the import reloads the table. */}
      {confirmDiscard && (
        <ConfirmModal
          title="Unsaved changes"
          message={
            <>
              This table has edits that are not saved yet. Importing reloads the table&apos;s annotations
              afterwards, and those edits will be lost. Save first, or continue without them.
            </>
          }
          confirmLabel="Continue without saving"
          cancelLabel="Keep editing"
          onConfirm={() => {
            const kind = confirmDiscard;
            setConfirmDiscard(null);
            openTableImport(kind);
          }}
          onCancel={() => setConfirmDiscard(null)}
        />
      )}

      {pendingTableImport && (
        <TableAnnotationImportModal
          datasourceId={source.id}
          schema={schema}
          tableName={table.name}
          file={pendingTableImport}
          onClose={() => setPendingTableImport(null)}
          onDone={() => {
            // Reseeds every draft from the imported state (the annData effect).
            void mutateAnnotations();
            void mutateRelationships();
          }}
        />
      )}

      {showCommentImport && (
        <ColumnCommentImportModal
          datasourceId={source.id}
          schema={schema}
          tableName={table.name}
          onClose={() => setShowCommentImport(false)}
          onDone={() => void mutateAnnotations()}
        />
      )}

      {/* Table description */}
      <div className={generating ? "ai-border-wrapper" : ""}>
        <div className="card card-pad" style={{ marginBottom: 20 }}>
          <div
            style={{
              fontSize: 11.5,
              fontWeight: 700,
              color: "var(--text-faint)",
              textTransform: "uppercase",
              letterSpacing: "0.06em",
              marginBottom: 10,
            }}
          >
            Table description
          </div>
          <textarea
            className="input"
            rows={3}
            placeholder="Describe this table in plain language. This helps the AI understand the table's purpose…"
            value={tableDesc}
            onChange={(e) => setTableDesc(e.target.value)}
            disabled={!canEdit}
            style={{ width: "100%", resize: "vertical", fontSize: 13 }}
          />
          {/* Phase C1 — table-level data quality. A stale or deprecated table
              gets a warning in the SQL prompt and a caveat on any answer
              computed from it. */}
          <div className="row" style={{ gap: 8, marginTop: 10, alignItems: "center" }}>
            <span className="faint" style={{ fontSize: 12 }}>Data quality</span>
            <select
              className="select"
              style={{ fontSize: 12, padding: "4px 8px" }}
              value={tableDqFlag ?? ""}
              onChange={(e) => setTableDqFlag((e.target.value || null) as DataQualityFlag | null)}
              disabled={!canEdit}
            >
              <option value="">No known issue</option>
              {DATA_QUALITY_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
            {tableDqFlag && (
              <input
                className="input"
                style={{ flex: 1, minWidth: 220, fontSize: 12, padding: "4px 8px" }}
                placeholder="e.g. No data after 2023-11 — use PYATNYER instead"
                value={tableDqNote}
                onChange={(e) => setTableDqNote(e.target.value)}
                disabled={!canEdit}
              />
            )}
          </div>
          {!metaLoading && !metaError && (
            <div style={{ marginTop: 16 }}>
              <MetadataAccordion
                kind="table"
                title="Structured table metadata"
                draft={tableMetadataDraft}
                open={openMeta.has(TABLE_META)}
                onToggle={() => toggleMeta(TABLE_META)}
                disabled={!canEdit || tableIsStale || saving}
                onChange={patch => setTableMetadataDraft(prev => ({ ...prev, ...patch }))}
              />
            </div>
          )}
        </div>
      </div>

      {/* Tabs */}
      <div className="tabs">
        <button
          className={`tab${activeTab === "columns" ? " active" : ""}`}
          onClick={() => setActiveTab("columns")}
        >
          Columns{columnMeta.length ? ` (${columnMeta.length})` : ""}
        </button>
        <button
          className={`tab${activeTab === "relationships" ? " active" : ""}`}
          onClick={() => setActiveTab("relationships")}
        >
          Relationships ({tableRelationships.length})
        </button>
        {lookupSource && (
          <button
            className={`tab${activeTab === "data" ? " active" : ""}`}
            onClick={() => setActiveTab("data")}
            title="Browse this lookup table's rows and annotate them"
          >
            Data
          </button>
        )}
      </div>

      {activeTab === "data" && lookupSource && (
        <LookupDataGrid datasourceId={source.id} schema={schema} source={lookupSource} canEdit={canEdit} />
      )}
      {activeTab === "data" && !lookupSource && (
        <div className="card card-pad muted" style={{ fontSize: 13 }}>
          {table.name} is not a declared lookup table. Declare it on the Code Annotations tab to browse and
          annotate its rows.
        </div>
      )}

      {/* ── Columns tab ── */}
      {activeTab === "columns" && (
        <>
          {metaLoading && (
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
              Loading columns…
            </div>
          )}
          {metaError && !metaLoading && (
            <ErrorNotice
              error={metaError}
              action={
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => {
                    // Refresh only failed requests: reloading successful
                    // annotations would overwrite unsaved editor drafts.
                    if (columnsError) void mutateColumns();
                    if (annotError) void mutateAnnotations();
                  }}
                >
                  Retry
                </button>
              }
            />
          )}
          {/* staleOnlyColumns also counts here (US 116892) — a table whose
              live columns were all dropped still has history to show. */}
          {!metaLoading &&
            !metaError &&
            columnMeta.length === 0 &&
            staleOnlyColumns.length === 0 && (
              <div className="empty-state">
                <div className="es-ic">
                  <Icon name="table" size={22} />
                </div>
                <h3>No columns found</h3>
                <p>
                  The table may be empty or the credentials may have limited
                  permissions.
                </p>
              </div>
            )}
          {!metaLoading &&
            !metaError &&
            (columnMeta.length > 0 || staleOnlyColumns.length > 0) && (
              <div className={generating ? "ai-border-wrapper" : ""}>
                {/* Open or close every column's structured-metadata card at
                    once — handy when reviewing a whole table. */}
                {columnMeta.length > 0 && (
                  <div className="row" style={{ justifyContent: "flex-end", gap: 6, marginBottom: 8 }}>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() =>
                        setOpenMeta((prev) => new Set([...prev, ...columnMeta.map((c) => c.name)]))
                      }
                    >
                      <Icon name="chevronD" size={13} /> Expand all metadata
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() =>
                        setOpenMeta((prev) => new Set([...prev].filter((k) => k === TABLE_META)))
                      }
                    >
                      <Icon name="chevronR" size={13} /> Collapse all
                    </button>
                  </div>
                )}
                {/* .table-scroll, not overflow:hidden. Six columns (three of
                  them fixed-width) have a real minimum readable width, so
                  below ~900px the table must SCROLL inside the card. With
                  overflow:hidden the Sensitivity/Status columns were simply
                  clipped away with no way to reach them. */}
                <div className="card table-scroll">
                  <table className="annot-table" style={{ minWidth: 900 }}>
                    <thead>
                      <tr>
                        <th style={{ width: "22%", minWidth: 140 }}>Column</th>
                        <th style={{ width: "14%", minWidth: 90 }}>Type</th>
                        <th style={{ minWidth: 220 }}>Annotation</th>
                        <th
                          style={{ width: 64, textAlign: "center" }}
                          title="Personally identifiable information"
                        >
                          PII
                        </th>
                        <th style={{ width: 150, minWidth: 130 }}>
                          Sensitivity
                        </th>
                        <th
                          style={{ width: 180, minWidth: 160 }}
                          title="Masked / stale / deprecated data — warns the SQL model and caveats answers"
                        >
                          Data quality
                        </th>
                        <th style={{ width: 80, textAlign: "center" }}>
                          Status
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {columnMeta.map((col) => {
                        const val = annotationDrafts[col.name] ?? "";
                        const governance: GovernanceDraft =
                          governanceDrafts[col.name] ?? EMPTY_GOVERNANCE;
                        // Schema deviation tracking (US 116892) — read straight
                        // from the fetched annotation row, not the editable drafts.
                        const rowNeedsReview =
                          annotationByColumn[col.name]?.needs_review;
                        const metaDraft = columnMetadataDrafts[col.name] ?? annotationMetadataDraft();
                        const metaOpen = openMeta.has(col.name);
                        return (
                          // A Fragment so an open metadata card can render as
                          // a FULL-WIDTH row under its column, instead of
                          // being squeezed into the Annotation cell.
                          <Fragment key={col.name}>
                          <tr
                            className={
                              generatingColumn === col.name
                                ? "annot-row-generating"
                                : ""
                            }
                          >
                            <td>
                              <div
                                className="row"
                                style={{
                                  gap: 6,
                                  flexWrap: "wrap",
                                  alignItems: "center",
                                }}
                              >
                                <span
                                  className="mono"
                                  style={{ fontSize: 13, fontWeight: 600 }}
                                >
                                  {col.name}
                                </span>
                                {col.is_primary_key && (
                                  <span className="col-key pk">PK</span>
                                )}
                                {col.is_foreign_key && (
                                  <span className="col-key fk">FK</span>
                                )}
                                {/* Red PII badge — matches US 111857's "PII-tagged columns are
                                  visually flagged with a red badge in the column list". */}
                                {governance.pii_flag && (
                                  <span
                                    className="pill pill-red"
                                    style={{ fontSize: 10 }}
                                    title="Contains PII"
                                  >
                                    <Icon name="shield" size={10} /> PII
                                  </span>
                                )}
                                {rowNeedsReview && (
                                  <span
                                    className="pill pill-amber"
                                    style={{ fontSize: 10 }}
                                    title="Flagged by schema deviation detection — new or retyped, needs review"
                                  >
                                    Needs review
                                  </span>
                                )}
                              </div>
                            </td>
                            <td
                              className="mono"
                              style={{
                                color: "var(--text-faint)",
                                fontSize: 12,
                              }}
                            >
                              {col.type}
                            </td>
                            <td>
                              <div className="annot-input-wrap">
                                {/* Textarea (not <input>) so an annotation
                                  can grow beyond one line without needing
                                  a modal or truncation. Collapses to a
                                  single-line at rest, expands into a
                                  card-sized editor on focus — see
                                  design.css's textarea.annot-input rules.
                                  Auto-grow onInput is the fallback for
                                  browsers without `field-sizing: content`. */}
                                <textarea
                                  className="annot-input"
                                  value={val}
                                  placeholder="Describe this column…"
                                  rows={1}
                                  disabled={!canEdit}
                                  onChange={(e) => {
                                    setAnnotationDrafts((p) => ({
                                      ...p,
                                      [col.name]: e.target.value,
                                    }));
                                    // Auto-grow up to the CSS max-height (220px).
                                    // Runs even in browsers that support
                                    // `field-sizing: content` — that CSS rule
                                    // just makes this a no-op there.
                                    const el = e.currentTarget;
                                    el.style.height = "auto";
                                    el.style.height =
                                      Math.min(220, el.scrollHeight) + "px";
                                  }}
                                  onKeyDown={(e) => {
                                    // Ctrl/Cmd+Enter saves — same as pressing
                                    // Save Annotations. Enter alone keeps
                                    // adding a newline (this IS a textarea).
                                    if (
                                      (e.ctrlKey || e.metaKey) &&
                                      e.key === "Enter"
                                    ) {
                                      e.preventDefault();
                                      (
                                        e.currentTarget as HTMLTextAreaElement
                                      ).blur();
                                    }
                                  }}
                                />
                                {canGenerate && (
                                  <button
                                    type="button"
                                    className={`annot-row-ai-btn${generatingColumn === col.name ? " spinning" : ""}`}
                                    onClick={() =>
                                      handleGenerateColumn(col.name)
                                    }
                                    disabled={generating || !!generatingColumn}
                                    title="Regenerate this column's annotation with AI"
                                  >
                                    <Icon
                                      name="sparkle"
                                      size={14}
                                      stroke={2.2}
                                    />
                                  </button>
                                )}
                              </div>
                              <MetadataToggleChip
                                draft={metaDraft}
                                open={metaOpen}
                                onToggle={() => toggleMeta(col.name)}
                              />
                              {aiTouched.has(col.name) && (
                                <span
                                  className="pill pill-blue"
                                  style={{ marginLeft: 6, fontSize: 10.5 }}
                                  title="Filled by Generate with AI — not saved yet"
                                >
                                  AI · unsaved
                                </span>
                              )}
                            </td>
                            <td style={{ textAlign: "center" }}>
                              {/* PII flag toggle — persisted via the same "Save annotations"
                                PUT call as the free-text description (see handleSave). */}
                              <input
                                type="checkbox"
                                checked={governance.pii_flag}
                                onChange={(e) =>
                                  updateGovernance(col.name, {
                                    pii_flag: e.target.checked,
                                  })
                                }
                                disabled={!canEdit}
                                title="Flag this column as containing PII"
                                style={{
                                  width: 16,
                                  height: 16,
                                  cursor: canEdit ? "pointer" : "not-allowed",
                                }}
                              />
                            </td>
                            <td>
                              <select
                                className="select"
                                style={{ fontSize: 12, padding: "4px 8px" }}
                                value={governance.sensitivity_tag ?? ""}
                                onChange={(e) =>
                                  updateGovernance(col.name, {
                                    sensitivity_tag: (e.target.value ||
                                      null) as SensitivityTag | null,
                                  })
                                }
                                disabled={!canEdit}
                              >
                                {/* Public / Internal were removed (migration 0033):
                                    they behaved exactly like Unclassified. */}
                                <option value="">Unclassified</option>
                                <option value="confidential">
                                  Confidential
                                </option>
                                <option value="restricted">Restricted</option>
                              </select>
                            </td>
                            <td>
                              {/* Phase C1 — data-quality flag + note, saved with
                                the rest of the row via "Save annotations". */}
                              <select
                                className="select"
                                style={{ fontSize: 12, padding: "4px 8px", width: "100%" }}
                                value={governance.data_quality_flag ?? ""}
                                onChange={(e) =>
                                  updateGovernance(col.name, {
                                    data_quality_flag: (e.target.value || null) as DataQualityFlag | null,
                                  })
                                }
                                disabled={!canEdit}
                              >
                                <option value="">No known issue</option>
                                {DATA_QUALITY_OPTIONS.map((o) => (
                                  <option key={o.value} value={o.value}>{o.label}</option>
                                ))}
                              </select>
                              {governance.data_quality_flag && (
                                <input
                                  className="input"
                                  style={{ fontSize: 11.5, padding: "3px 6px", width: "100%", marginTop: 4 }}
                                  placeholder="Note, e.g. constant 1 for every row"
                                  value={governance.coverage_note}
                                  onChange={(e) =>
                                    updateGovernance(col.name, { coverage_note: e.target.value })
                                  }
                                  disabled={!canEdit}
                                />
                              )}
                            </td>
                            <td style={{ textAlign: "center" }}>
                              {val.trim() || Object.values(columnMetadataDrafts[col.name] ?? {}).some(value => value.trim()) ? (
                                <Icon
                                  name="check"
                                  size={15}
                                  style={{ color: "var(--success)" }}
                                />
                              ) : (
                                <span
                                  className="pill pill-amber"
                                  style={{ fontSize: 10.5 }}
                                >
                                  Empty
                                </span>
                              )}
                            </td>
                          </tr>
                          {metaOpen && (
                            <tr className="meta-row">
                              <td colSpan={7}>
                                <MetadataAccordion
                                  kind="column"
                                  title={<>Structured metadata — <span className="mono">{col.name}</span></>}
                                  draft={metaDraft}
                                  open
                                  onToggle={() => toggleMeta(col.name)}
                                  disabled={!canEdit || saving}
                                  onChange={patch => setColumnMetadataDrafts(prev => ({ ...prev,
                                    [col.name]: { ...(prev[col.name] ?? annotationMetadataDraft()), ...patch },
                                  }))}
                                />
                              </td>
                            </tr>
                          )}
                          </Fragment>
                        );
                      })}
                      {/* Stale columns (US 116892) — dropped from the live
                        schema by reconciliation, but never hard-deleted.
                        Rendered greyed out/struck through rather than
                        disappearing, per the story's acceptance criteria.
                        Inputs are disabled — a dropped column's annotation
                        text/PII/sensitivity tag is history, not editable. */}
                      {staleOnlyColumns.map((a) => (
                        <tr
                          key={`stale-${a.column_name}`}
                          style={{
                            filter: "grayscale(0.6)",
                            opacity: 0.7,
                            boxShadow: "inset 3px 0 0 var(--danger)",
                          }}
                        >
                          <td>
                            <div
                              className="row"
                              style={{
                                gap: 6,
                                flexWrap: "wrap",
                                alignItems: "center",
                              }}
                            >
                              <span
                                className="mono"
                                style={{
                                  fontSize: 13,
                                  fontWeight: 600,
                                  textDecoration: "line-through",
                                }}
                              >
                                {a.column_name}
                              </span>
                              {a.pii_flag && (
                                <span
                                  className="pill pill-red"
                                  style={{ fontSize: 10 }}
                                  title="Contains PII"
                                >
                                  <Icon name="shield" size={10} /> PII
                                </span>
                              )}
                            </div>
                          </td>
                          <td
                            className="mono"
                            style={{ color: "var(--text-faint)", fontSize: 12 }}
                          >
                            {a.data_type ?? "—"}
                          </td>
                          <td>
                            {a.annotation ? (
                              <span
                                style={{
                                  fontSize: 12.5,
                                  color: "var(--text-faint)",
                                }}
                              >
                                {a.annotation}
                              </span>
                            ) : (
                              <span
                                className="faint"
                                style={{ fontSize: 12, fontStyle: "italic" }}
                              >
                                (no annotation)
                              </span>
                            )}
                          </td>
                          <td style={{ textAlign: "center" }}>
                            <input
                              type="checkbox"
                              checked={a.pii_flag ?? false}
                              disabled
                              style={{ width: 16, height: 16 }}
                            />
                          </td>
                          <td
                            className="mono"
                            style={{ fontSize: 12, color: "var(--text-faint)" }}
                          >
                            {a.sensitivity_tag ?? "Unclassified"}
                          </td>
                          <td
                            className="mono"
                            style={{ fontSize: 12, color: "var(--text-faint)" }}
                          >
                            {a.data_quality_flag ?? "—"}
                          </td>
                          <td style={{ textAlign: "center" }}>
                            <div
                              className="row"
                              style={{
                                gap: 6,
                                justifyContent: "center",
                                alignItems: "center",
                              }}
                            >
                              <span
                                className="pill"
                                style={{ fontSize: 10.5 }}
                                title="No longer exists in the live schema"
                              >
                                Stale
                              </span>
                              <button
                                type="button"
                                className="icon-btn"
                                title="Permanently delete this column's annotation metadata"
                                disabled={deletingColumn || !canEdit}
                                onClick={() =>
                                  setPendingDeleteColumn(a.column_name)
                                }
                              >
                                <Icon
                                  name="trash"
                                  size={13}
                                  style={{ color: "var(--danger)" }}
                                />
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
        </>
      )}

      {/* ── Relationships tab ── */}
      {activeTab === "relationships" && (
        <div className="card card-pad">
          <div className="between" style={{ marginBottom: 16 }}>
            <span style={{ fontSize: 13, fontWeight: 600 }}>
              Relationships involving <span className="mono">{table.name}</span>
            </span>
            <button
              className="btn btn-ghost btn-sm"
              onClick={() => setAddingRel(true)}
              disabled={!canEdit}
            >
              + Add
            </button>
          </div>

          {relsLoading && (
            <div
              style={{
                color: "var(--text-faint)",
                fontSize: 13,
                display: "flex",
                alignItems: "center",
              }}
            >
              <Spinner size={12} />
              Loading…
            </div>
          )}

          {!relsLoading && tableRelationships.length === 0 && !addingRel && (
            <div style={{ color: "var(--text-faint)", fontSize: 13 }}>
              No relationships defined for this table yet.
            </div>
          )}

          {tableRelationships.map((r) => (
            <div key={r.id}>
            <div className="rel-row">
              <span className="mono" style={{ flex: 1 }}>
                {r.from_table}
                <span style={{ color: "var(--text-faint)" }}>.</span>
                {r.from_column}
                <span className="rel-arrow"> → </span>
                {r.to_table}
                <span style={{ color: "var(--text-faint)" }}>.</span>
                {r.to_column}
              </span>
              <span className="pill">{r.relationship_type}</span>
              {r.is_discovered ? (
                <span
                  className="pill pill-blue"
                  style={{ fontSize: 10.5 }}
                  title="Discovered automatically from FK constraints"
                >
                  auto
                </span>
              ) : (
                <button
                  className="icon-btn"
                  title="Delete relationship"
                  onClick={() => setPendingDeleteRel(r)}
                  disabled={!canEdit}
                  style={{
                    color: "var(--text-faint)",
                    padding: "3px 6px",
                    borderRadius: 5,
                    border: "1px solid transparent",
                    background: "none",
                    cursor: canEdit ? "pointer" : "not-allowed",
                  }}
                  onMouseEnter={(e) => {
                    const b = e.currentTarget as HTMLButtonElement;
                    b.style.color = "var(--danger)";
                    b.style.borderColor = "var(--danger)";
                  }}
                  onMouseLeave={(e) => {
                    const b = e.currentTarget as HTMLButtonElement;
                    b.style.color = "var(--text-faint)";
                    b.style.borderColor = "transparent";
                  }}
                >
                  <Icon name="x" size={13} />
                </button>
              )}
              {/* Phase C2 — attach / edit a transformed-join rule. */}
              <button
                className="icon-btn"
                title={r.join_condition ? "Edit join rule" : "Add a join rule (for transformed joins)"}
                onClick={() => setEditingRule({ id: r.id, text: r.join_condition ?? "" })}
                disabled={!canEdit}
                style={{ color: "var(--text-faint)", background: "none", border: "none", padding: "3px 6px" }}
              >
                <Icon name="edit" size={13} />
              </button>
            </div>
            {editingRule?.id === r.id ? (
              <div style={{ margin: "4px 0 10px" }}>
                <textarea
                  className="input mono"
                  rows={3}
                  style={{ width: "100%", fontSize: 12 }}
                  placeholder="e.g. PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYEMPMAS.PYCATCDE AND PYCODMAS.PYHDRCDE = 'CT'"
                  value={editingRule.text}
                  onChange={(e) => setEditingRule({ id: r.id, text: e.target.value })}
                />
                <div className="row" style={{ gap: 8, justifyContent: "flex-end", marginTop: 6 }}>
                  <button className="btn btn-ghost btn-sm" onClick={() => setEditingRule(null)}>Cancel</button>
                  <button className="btn btn-primary btn-sm" onClick={() => saveJoinRule(r.id, editingRule.text)}>
                    Save rule
                  </button>
                </div>
              </div>
            ) : r.join_condition ? (
              <div
                className="mono faint"
                style={{ fontSize: 11.5, margin: "0 0 8px 4px", whiteSpace: "pre-wrap" }}
                title="Shown to the SQL model instead of the plain column equality"
              >
                join rule: {r.join_condition}
              </div>
            ) : null}
            </div>
          ))}

          {addingRel && (
            <div
              style={{
                borderTop:
                  tableRelationships.length > 0
                    ? "1px solid var(--border-soft)"
                    : "none",
                paddingTop: tableRelationships.length > 0 ? 16 : 0,
                marginTop: tableRelationships.length > 0 ? 4 : 0,
              }}
            >
              <div
                style={{
                  fontSize: 12,
                  fontWeight: 600,
                  color: "var(--text-faint)",
                  marginBottom: 12,
                  textTransform: "uppercase",
                  letterSpacing: "0.05em",
                }}
              >
                New relationship
              </div>
              {/* .rel-form-grid is `1fr auto 1fr` on wide screens and stacks
                  to a single column below 700px — four inputs across three
                  columns left each field ~70px wide on a phone. */}
              <div className="rel-form-grid" style={{ marginBottom: 12 }}>
                <div className="field" style={{ margin: 0 }}>
                  <label style={{ fontSize: 11.5 }}>From table · column</label>
                  <div className="row" style={{ gap: 6 }}>
                    <input
                      className="input mono"
                      style={{ flex: 1, fontSize: 12 }}
                      placeholder="table"
                      value={newRel.from_table}
                      onChange={(e) =>
                        setNewRel((p) => ({ ...p, from_table: e.target.value }))
                      }
                    />
                    <input
                      className="input mono"
                      style={{ flex: 1, fontSize: 12 }}
                      placeholder="column"
                      value={newRel.from_column}
                      onChange={(e) =>
                        setNewRel((p) => ({
                          ...p,
                          from_column: e.target.value,
                        }))
                      }
                    />
                  </div>
                </div>
                <div
                  className="rel-form-arrow"
                  style={{
                    color: "var(--text-faint)",
                    fontSize: 18,
                    paddingBottom: 6,
                  }}
                >
                  →
                </div>
                <div className="field" style={{ margin: 0 }}>
                  <label style={{ fontSize: 11.5 }}>To table · column</label>
                  <div className="row" style={{ gap: 6 }}>
                    <input
                      className="input mono"
                      style={{ flex: 1, fontSize: 12 }}
                      placeholder="table"
                      value={newRel.to_table}
                      onChange={(e) =>
                        setNewRel((p) => ({ ...p, to_table: e.target.value }))
                      }
                    />
                    <input
                      className="input mono"
                      style={{ flex: 1, fontSize: 12 }}
                      placeholder="column"
                      value={newRel.to_column}
                      onChange={(e) =>
                        setNewRel((p) => ({ ...p, to_column: e.target.value }))
                      }
                    />
                  </div>
                </div>
              </div>
              <div className="field" style={{ margin: "0 0 12px" }}>
                <label style={{ fontSize: 11.5 }}>
                  Join rule (optional) — for joins that are not a plain column equality
                </label>
                <textarea
                  className="input mono"
                  rows={2}
                  style={{ width: "100%", fontSize: 12 }}
                  placeholder="e.g. PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYEMPMAS.PYCATCDE AND PYCODMAS.PYHDRCDE = 'CT'"
                  value={newRel.join_condition ?? ""}
                  onChange={(e) => setNewRel((p) => ({ ...p, join_condition: e.target.value }))}
                />
              </div>
              <div className="between">
                <div className="field" style={{ margin: 0 }}>
                  <label style={{ fontSize: 11.5 }}>Relationship type</label>
                  <select
                    className="select"
                    value={newRel.relationship_type}
                    onChange={(e) =>
                      setNewRel((p) => ({
                        ...p,
                        relationship_type: e.target.value as RelationshipType,
                      }))
                    }
                  >
                    <option value="many-to-one">Many-to-one</option>
                    <option value="one-to-one">One-to-one</option>
                    <option value="many-to-many">Many-to-many</option>
                  </select>
                </div>
                <div className="row" style={{ gap: 8, alignSelf: "flex-end" }}>
                  <button
                    className="btn btn-ghost btn-sm"
                    onClick={() => setAddingRel(false)}
                  >
                    Cancel
                  </button>
                  <button
                    className="btn btn-primary btn-sm"
                    onClick={handleAddRelationship}
                    disabled={
                      relSaving ||
                      !newRel.from_column.trim() ||
                      !newRel.to_table.trim() ||
                      !newRel.to_column.trim()
                    }
                  >
                    {relSaving ? "Saving…" : "Add"}
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Only MANUAL relationships get a delete button (auto-discovered FKs
          render an "auto" pill instead), so what this removes is someone's
          hand-entered join — and the NL-to-SQL pipeline's join paths degrade
          silently once it's gone. Worth one click of friction. */}
      {pendingDeleteRel && (
        <ConfirmModal
          title="Delete relationship"
          message={
            <>
              <strong>
                {pendingDeleteRel.from_table}.{pendingDeleteRel.from_column} →{" "}
                {pendingDeleteRel.to_table}.{pendingDeleteRel.to_column}
              </strong>{" "}
              will be removed. Queries that relied on this join path may stop
              resolving correctly until it is re-added.
            </>
          }
          confirmLabel="Delete"
          onConfirm={() => doDeleteRelationship(pendingDeleteRel.id)}
          onCancel={() => setPendingDeleteRel(null)}
        />
      )}

      {/* Permanently purges one dropped column's annotation row (US 116892
          follow-up) — distinct from is_stale, which just soft-deletes it. */}
      {pendingDeleteColumn && (
        <ConfirmModal
          title="Delete column annotation"
          message={
            <>
              The annotation metadata for{" "}
              <strong className="mono">
                {table.name}.{pendingDeleteColumn}
              </strong>{" "}
              will be permanently deleted. This column no longer exists in the
              live schema — its description, PII flag, and sensitivity tag
              cannot be recovered once removed. This cannot be undone.
            </>
          }
          confirmLabel="Delete"
          onConfirm={() => handleDeleteColumnAnnotation(pendingDeleteColumn)}
          onCancel={() => setPendingDeleteColumn(null)}
        />
      )}

      {/* Permanently purges the WHOLE table's annotation record (table row +
          every column row) — only offered once the table itself is is_stale. */}
      {confirmDeleteTable && (
        <ConfirmModal
          title="Delete table annotation"
          message={
            <>
              All annotation metadata for{" "}
              <strong className="mono">{table.name}</strong> — its description
              and every column annotation, PII flag, and sensitivity tag — will
              be permanently deleted. This table no longer exists in the live
              schema. This cannot be undone.
            </>
          }
          confirmLabel="Delete"
          onConfirm={handleDeleteTableAnnotation}
          onCancel={() => setConfirmDeleteTable(false)}
        />
      )}
    </div>
  );
}

/* ─── Main Data Source page ─── */

// `useSearchParams()` below (for the schema_drift notification deep link)
// requires a Suspense boundary in the App Router — the default export at the
// bottom of this file provides it, matching web/app/insight/page.tsx's
// existing InsightPage/InsightChat split for the same reason.
function DataSourcePageInner() {
  const { user } = useAuth();
  const [credDb, setCredDb] = useState<DbType | null>(null);
  // The data source whose connection is being repointed (edit mode).
  const [editConn, setEditConn] = useState<DatasourceRecord | null>(null);
  // Where you are in the drill-down (list → source → table) is URL state, not
  // React state.
  //
  // It used to be plain useState, which meant a refresh dumped you back on
  // the connections list and browser Back left the page entirely instead of
  // stepping up one level — you could not link to, bookmark, or reload a
  // table you were annotating. /insight already does this correctly with
  // ?chat= / ?insight=; this brings the data-source page up to the same
  // pattern rather than inventing a new one.
  //
  // Derived, NOT mirrored into state via an effect: one source of truth means
  // the URL and the view cannot disagree.
  //
  // The one piece the URL can't carry is the FULL SchemaObject (row/column
  // counts), so `tableDetail` caches it for in-app navigation. On a cold load
  // we synthesise a name-only object; row_count 0 already renders as "—".
  const [tableDetail, setTableDetail] = useState<SchemaObject | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  // The connection awaiting delete confirmation.
  const [confirmDelete, setConfirmDelete] = useState<DatasourceRecord | null>(
    null,
  );
  // Real annotation counts for the confirm-delete dialog, fetched only while
  // that dialog is open (conditional SWR key: null when confirmDelete is
  // null, so nothing is fetched otherwise). Metadata-DB only, so it still
  // resolves even for a datasource whose live connection is currently
  // failing — see get_annotation_summary's docstring for why that matters.
  const { data: deleteImpact, isLoading: loadingDeleteImpact } = useSWR<
    AnnotationSummaryResult
  >(
    confirmDelete ? getDatasourceAnnotationSummary(confirmDelete.id) : null,
    get,
  );
  const [deactivatingId, setDeactivatingId] = useState<string | null>(null);
  const [retestingId, setRetestingId] = useState<string | null>(null);
  // Track which datasource's kebab menu is open
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  // Track menu position (above or below)
  const [menuPositionBelow, setMenuPositionBelow] = useState(true);

  // Close menu when clicking outside
  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      const target = event.target as HTMLElement;
      // Close menu if click is not on the menu button or within a dropdown
      if (
        !target.closest("[data-kebab-menu]") &&
        !target.closest("[data-kebab-button]")
      ) {
        setOpenMenuId(null);
      }
    }

    if (openMenuId) {
      document.addEventListener("mousedown", handleClickOutside);
      return () => {
        document.removeEventListener("mousedown", handleClickOutside);
      };
    }
  }, [openMenuId]);

  // ── URL is the source of truth for "where am I" ───────────────────────
  //   ?ds=<id>       which connection is open
  //   ?table=<name>  which table's annotations are open
  //   ?tab=<name>    which sub-view inside the browser
  //   ?page=<n>      which page of the table grid (Tables sub-view only)
  // A schema_drift notification (US 116898) links straight to
  // /datasource?ds=<id>&tab=drift, which is just a special case of the same
  // scheme rather than a separate mechanism.
  const pathname = usePathname();
  const searchParams = useSearchParams();

  const deepLinkDsId = searchParams.get("ds");
  const tableParam = searchParams.get("table");
  const tabParam = searchParams.get("tab");
  const activeTab: BrowserTab =
    tabParam === "drift" || tabParam === "discovery" || tabParam === "codes" || tabParam === "rules" ||
    tabParam === "feedback"
      ? tabParam
      : "tables";
  // Columns/Relationships inside the annotation view. Its own param so it
  // can't collide with the browser's `tab`.
  const subParam = searchParams.get("sub");
  const activeSubTab: TableSubTab =
    subParam === "relationships" || subParam === "data" ? subParam : "columns";
  // The lookup table open in the Code Annotations tab (0026) — its own param, so
  // it cannot collide with `table` (the schema browser's annotation view).
  const lookupParam = searchParams.get("lookup");
  // Parsed defensively — a hand-edited or stale URL ("?page=abc" or "?page=0")
  // must fall back to page 1 rather than rendering an empty/NaN slice.
  const pageParam = searchParams.get("page");
  const parsedPage = pageParam ? parseInt(pageParam, 10) : 1;
  const activeTablesPage =
    Number.isFinite(parsedPage) && parsedPage > 0 ? parsedPage : 1;

  /**
   * Write the drill-down into the URL.
   *
   * push vs replace matters for the Back button: entering a source or a
   * table is a navigation step worth reversing, but flipping between the
   * Tables/Discovery/Drift tabs is not — pushing there would make Back
   * walk through every tab you'd glanced at before leaving the page.
   *
   * Uses window.history.pushState/replaceState directly, NOT
   * router.push/replace from next/navigation — deliberately. Every
   * router.push/replace call, even one that only changes search params on
   * an already-mounted client page, dispatches Next's ACTION_NAVIGATE and
   * can issue a real RSC fetch to the frontend's own origin
   * (fetch-server-response.js's createFetch — verified against the
   * installed Next 16.2.7 source). That fetch has NO internal timeout or
   * abort wiring; if it stalls, the promise never settles and nothing in
   * application code can recover it. This was root-caused as the mechanism
   * behind a Docker-only bug where switching tabs on this page froze with
   * no console error — the app's own authFetch fetches (backend API calls)
   * already got a timeout fix, but Next's OWN internal navigation fetch is
   * a separate, unreachable code path.
   *
   * Since every tab view here (TableBrowserView / SchemaDiscoveryTab /
   * SchemaDriftTab) is a "use client" component that fetches its own data
   * via SWR — none of them are Server Components needing a fresh RSC
   * payload per navigation — there is nothing for that fetch to usefully
   * deliver anyway. The native History API is Next's own documented,
   * sanctioned way to update the URL without a router-cache/RSC round
   * trip: useSearchParams()/usePathname() stay reactive to it (confirmed
   * against node_modules/next/dist/docs/01-app/01-getting-started/
   * 04-linking-and-navigating.md's "Native History API" section), so
   * nothing about the URL-is-source-of-truth pattern this page relies on
   * changes — only the unbounded network round-trip goes away.
   */
  const setNav = useCallback(
    (
      next: {
        ds?: string | null;
        table?: string | null;
        tab?: string | null;
        sub?: string | null;
        page?: string | null;
        lookup?: string | null;
      },
      opts?: { replace?: boolean },
    ) => {
      const params = new URLSearchParams(searchParams.toString());
      for (const [key, value] of Object.entries(next)) {
        if (value) params.set(key, value);
        else params.delete(key);
      }
      const qs = params.toString();
      const url = qs ? `${pathname}?${qs}` : pathname;
      if (opts?.replace) window.history.replaceState(null, '', url);
      else window.history.pushState(null, '', url);
    },
    [pathname, searchParams],
  );

  // List (GET) — via the shared useDatasources hook, NOT a local useSWR.
  //
  // This page used to declare its own fetcher that unwrapped the { data,
  // count } envelope, while /insight and the glossary modal used the bare
  // `get` on the SAME SWR key. Since SWR's cache identity is the key alone,
  // those three fought over one entry and this page could receive the raw
  // envelope OBJECT — making `datasources.find(...)` below throw. The hook
  // owns the key, the unwrap and an Array.isArray guard in one place; see
  // its module docstring for the full story.
  const {
    datasources,
    error: listFetchError,
    isLoading: loadingList,
    mutate: mutateDatasources,
  } = useDatasources();

  useEffect(() => {
    if (listFetchError) {
      toast.error("Unable to load data sources. Please try again or contact your administrator.", {
        toastId: "datasource-list-error",
      });
    }
  }, [listFetchError]);

  // Derived from the URL + the loaded list. No effect, no mirrored state:
  // an effect that copied the match into useState would leave a window where
  // the URL says one thing and the view shows another, and would need extra
  // care not to fight the user's own navigation.
  const selectedSource = useMemo(
    () =>
      deepLinkDsId
        ? (datasources.find((d) => d.id === deepLinkDsId) ?? null)
        : null,
    [deepLinkDsId, datasources],
  );

  // The URL carries only the table NAME. When the user got here by clicking
  // a card we still have the full SchemaObject (row/column counts) cached in
  // `tableDetail`; on a cold load (refresh, pasted link) we synthesise a
  // name-only object, and row_count 0 already renders as "—" rather than a
  // misleading zero.
  const selectedTable: SchemaObject | null = useMemo(() => {
    if (!tableParam) return null;
    if (tableDetail && tableDetail.name === tableParam) return tableDetail;
    return { name: tableParam, type: "TABLE", column_count: 0, row_count: 0 };
  }, [tableParam, tableDetail]);

  // A ?ds= that resolves to nothing used to fail SILENTLY — the user
  // arrived from a notification and got the plain connections list with no
  // hint that the link was broken. That happens for real: the datasource may have been
  // deleted since the notification fired, or it may be filtered out of this
  // response by the caller's RBAC scope (get_allowed_datasources), in which
  // case it is invisible here but very much alive.
  //
  // Only meaningful once the list has actually loaded — before that, "not
  // found" is indistinguishable from "not fetched yet".
  const deepLinkMissing =
    !!deepLinkDsId &&
    !selectedSource &&
    !loadingList &&
    !listFetchError &&
    !datasources.some((d) => d.id === deepLinkDsId);

  useEffect(() => {
    if (!deepLinkMissing) return;
    toast.error("That data source is no longer available.", {
      // Stable id so a re-render can't stack duplicate toasts — same dedupe
      // idiom as the list-fetch error above.
      toastId: "datasource-deeplink-missing",
    });
  }, [deepLinkMissing]);

  const { trigger: triggerDelete } = useSWRMutation(
    "datasource-delete",
    (_key: string, { arg }: { arg: string }) => del(deleteDatasourceUrl(arg)),
  );

  const { trigger: triggerDeactivate } = useSWRMutation(
    "datasource-deactivate",
    (_key: string, { arg }: { arg: string }) =>
      patch<DatasourceRecord>(patchDatasourceDeactivate(arg)),
  );

  const { trigger: triggerRetestList } = useSWRMutation(
    "datasource-retest-list",
    (_key: string, { arg }: { arg: string }) =>
      post<TestConnectionResult>(postDatasourceRetest(arg)),
  );

  function handleRetested(updated: DatasourceRecord) {
    // Optimistic cache update (no refetch) — matches the previous local update.
    // Array.isArray, not `prev ?? []` — `??` only guards null/undefined, so a
    // non-array cache entry (see useDatasources) would still hit .map().
    mutateDatasources(
      (prev) =>
        (Array.isArray(prev) ? prev : []).map((s) =>
          s.id === updated.id ? updated : s,
        ),
      { revalidate: false },
    );
    // No setSelectedSource here any more: selectedSource is derived from
    // `datasources`, so the cache update above already refreshes the open
    // view. Keeping a manual copy was how the two could drift apart.
  }

  async function handleDeactivate(
    e: React.MouseEvent,
    source: DatasourceRecord,
  ) {
    e.stopPropagation();
    setDeactivatingId(source.id);
    try {
      await triggerDeactivate(source.id);
      mutateDatasources(
        (prev) =>
          (Array.isArray(prev) ? prev : []).map((s) =>
            s.id === source.id ? { ...s, is_active: false } : s,
          ),
        { revalidate: false },
      );
    } catch (err) {
      // toast, not alert() — the only native browser dialog left in the app
      // after the ConfirmModal migration, and every other error path in this
      // file already reports through the toast layer.
      toast.error(
        err instanceof Error
          ? err.message
          : "Unable to deactivate the connection. Please try again.",
      );
    } finally {
      setDeactivatingId(null);
    }
  }

  async function handleRetestFromList(
    e: React.MouseEvent,
    source: DatasourceRecord,
  ) {
    e.stopPropagation();
    setRetestingId(source.id);
    try {
      // POST /{id}/test ALWAYS returns HTTP 200 — success or failure is in
      // the response body, so `await` succeeding proves nothing on its own.
      // This mirrors handleReconnect's own fix for the exact same bug: this
      // code path was previously marking every non-throwing response
      // "Connected" regardless of whether the connection test actually
      // passed, which is a dangerous lie for the "Connected sources" list to
      // tell — see TestConnectionResult.success.
      const result = await triggerRetestList(source.id);
      const ok = result?.success === true;
      mutateDatasources(
        (prev) =>
          (prev ?? []).map((s) =>
            s.id === source.id
              ? {
                  ...s,
                  ...(ok ? { is_active: true } : {}),
                  last_test_status: ok ? "success" : "failed",
                  last_tested_at: new Date().toISOString(),
                }
              : s,
          ),
        { revalidate: false },
      );
      if (ok) {
        toast.success("Connection restored successfully.");
      } else {
        toast.error(result?.message || "Unable to connect to the data source.");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Unable to reconnect to the data source. Please try again.");
      mutateDatasources(
        (prev) =>
          (prev ?? []).map((s) =>
            s.id === source.id
              ? {
                  ...s,
                  last_test_status: "failed",
                  last_tested_at: new Date().toISOString(),
                }
              : s,
          ),
        { revalidate: false },
      );
    } finally {
      setRetestingId(null);
    }
  }

  async function handleDelete(e: React.MouseEvent, source: DatasourceRecord) {
    e.stopPropagation();
    setConfirmDelete(source);
  }

  async function doDelete(source: DatasourceRecord) {
    setConfirmDelete(null);
    setDeletingId(source.id);
    try {
      await triggerDelete(source.id);
      mutateDatasources(
        (prev) => (prev ?? []).filter((s) => s.id !== source.id),
        { revalidate: false },
      );
      // Deleting the connection you're currently inside must also leave
      // its view — otherwise the URL still points at a datasource that no
      // longer exists and renders the "no longer available" notice.
      if (selectedSource?.id === source.id) {
        setNav(
          { ds: null, table: null, tab: null, sub: null, lookup: null },
          { replace: true },
        );
      }
    } catch (err) {
      toast.error(
        err instanceof Error
          ? err.message
          : "Unable to delete the connection. Please try again.",
      );
    } finally {
      setDeletingId(null);
    }
  }

  if (selectedSource && selectedTable) {
    return (
      <TableAnnotationView
        source={selectedSource}
        table={selectedTable}
        schema={selectedSource.default_schema ?? ""}
        onBack={() => setNav({ table: null, sub: null })}
        activeTab={activeSubTab}
        onTabChange={(next) =>
          setNav({ sub: next === "columns" ? null : next }, { replace: true })
        }
      />
    );
  }

  if (selectedSource) {
    return (
      <TableBrowserView
        source={selectedSource}
        onBack={() =>
          setNav({ ds: null, table: null, tab: null, sub: null, page: null, lookup: null })
        }
        onRetested={handleRetested}
        onTableSelected={(obj) => {
          // Stash the rich object so the annotation view can show real
          // row/column counts; the URL only carries the name. Note `page` is
          // deliberately left untouched here — opening a table must not
          // disturb which page the grid was on, or Back has nothing to
          // restore.
          setTableDetail(obj);
          setNav({ table: obj.name, sub: null });
        }}
        tab={activeTab}
        onTabChange={(next) =>
          // replace, not push — see setNav's note on Back-button behaviour.
          // An open lookup grid belongs to the Code Annotations tab only.
          setNav({ tab: next === "tables" ? null : next, lookup: null }, { replace: true })
        }
        lookup={activeTab === "codes" ? lookupParam : null}
        onLookupChange={(next) =>
          // push when OPENING a lookup (a real drill-down step Back should
          // undo), replace when closing it.
          setNav({ lookup: next }, { replace: next === null })
        }
        page={activeTablesPage}
        onPageChange={(next) =>
          // replace — paging through the grid isn't a navigation step worth
          // walking back through one page at a time, same reasoning as tab.
          setNav({ page: next === 1 ? null : String(next) }, { replace: true })
        }
      />
    );
  }

  return (
    <div className="page-inner fade-up">
      <div className="eyebrow">Connections</div>
      <h1 className="section-title" style={{ margin: "4px 0 4px" }}>
        Data Source
      </h1>
      <p className="muted" style={{ margin: "0 0 24px", fontSize: 14 }}>
        Connect a database to start generating insights. InsightX connects to
        one source at a time.
      </p>

      <h3
        style={{
          fontSize: 14,
          margin: "0 0 13px",
          color: "var(--text-muted)",
        }}
      >
        Add a connection
      </h3>

      {/* ── Relational databases — the engines that actually connect today ── */}
      <div className="conn-group">
        <div className="conn-group-head">
          <h4>
            <span className="conn-group-rule" aria-hidden="true" />
            Relational databases
            <span className="pill">Available</span>
          </h4>
          <p>Transactional systems. Pick one to enter credentials.</p>
        </div>
        <div className="conn-cards">
          {DB_TYPES.map((db) => (
            <div
              className="card conn-card"
              key={db.id}
              onClick={() => setCredDb(db)}
            >
              <div className="between" style={{ alignItems: "flex-start" }}>
                <DBLogo
                  slug={db.id}
                  size={46}
                  radius={12}
                  letter={db.letter}
                  color={db.color}
                />
                <span className="pill">{db.tag}</span>
              </div>
              <h3>{db.name}</h3>
              <p className="blurb">{db.blurb}</p>
              <div className="conn-cta">
                Enter credentials <Icon name="chevronR" />
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* ── Data warehouse — ROADMAP ONLY ──
          Presentation-only cards, rendered from WAREHOUSE_TYPES. There is no
          EngineType, no entry in config/engines.ts and no backend driver for
          either engine, so these deliberately have no onClick and never open
          the credential modal. Everything here is one `aria-disabled` card:
          if a connector ships, move its entry into DB_TYPES and it picks up
          the interactive treatment automatically. */}
      <div className="conn-group">
        <div className="conn-group-head">
          <h4>
            <span className="conn-group-rule" aria-hidden="true" />
            Data warehouse
            <span className="pill pill-slate">Coming soon</span>
          </h4>
          <p>
            Column-store engines for analytical workloads. On the roadmap — not
            connectable yet.
          </p>
        </div>
        <div className="conn-cards">
          {WAREHOUSE_TYPES.map((db) => (
            <div
              className="card conn-card conn-card-soon"
              key={db.id}
              aria-disabled="true"
            >
              <div className="between" style={{ alignItems: "flex-start" }}>
                <DBLogo
                  slug={db.id}
                  size={46}
                  radius={12}
                  letter={db.letter}
                  color={db.color}
                />
                <span className="pill">{db.tag}</span>
              </div>
              <h3>{db.name}</h3>
              <p className="blurb">{db.blurb}</p>
              <div className="conn-cta conn-cta-soon">
                <Icon name="clock" size={14} />
                Connector in development
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Broken deep link (usually from a notification). A toast alone isn't
          enough here — it disappears, and the user is left staring at a list
          that simply doesn't contain what they clicked. */}
      {deepLinkMissing && (
        <div
          className="card card-pad"
          style={{
            marginTop: 24,
            display: "flex",
            alignItems: "flex-start",
            gap: 12,
            borderColor: "var(--danger)",
          }}
        >
          <span style={{ color: "var(--danger)", lineHeight: 1.5 }}>⚠</span>
          <div>
            <div style={{ fontWeight: 600, marginBottom: 4 }}>
              That data source is no longer available
            </div>
            <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
              It may have been deleted since this link was created, or you may
              not have access to it. Pick another connection below.
            </div>
          </div>
        </div>
      )}

      <div className="between" style={{ margin: "34px 0 13px" }}>
        <h3 style={{ fontSize: 14, margin: 0, color: "var(--text-muted)" }}>
          Connected sources
          {!loadingList && (
            <span className="pill" style={{ marginLeft: 6 }}>
              {datasources.length}
            </span>
          )}
        </h3>
      </div>

      {loadingList && (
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
          Loading…
        </div>
      )}

      {!loadingList && !listFetchError && datasources.length === 0 && (
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="database" size={22} />
          </div>
          <h3>No connections yet</h3>
          <p>Add your first database above to start generating insights.</p>
        </div>
      )}

      {!loadingList && !listFetchError && datasources.length > 0 && (
        <div className="card">
          {/* Same per-action roles the backend requires on each endpoint
              (datasources/router.py) — Deactivate needs feat:datasource:create,
              Edit needs api:datasource:create (PUT .../connection), Delete
              needs api:datasource:delete. hasRole()'s admin bypass means an
              insightx-admin still sees all three; anyone else without those
              specific roles sees only Reconnect, which needs none of them. */}
          {datasources.map((source) => {
            const m = ENGINE_DISPLAY[source.engine] ?? {
              slug: "oracle",
              letter: "?",
              color: "var(--engine-unknown)",
              label: source.engine,
            };
            const isActive = source.is_active !== false;
            const statusClass = !isActive
              ? "pill-amber dot"
              : source.last_test_status === "success"
                ? "pill-green dot"
                : source.last_test_status === "failed"
                  ? "pill-red dot"
                  : "";
            const statusLabel = !isActive
              ? "Inactive"
              : source.last_test_status === "success"
                ? "Connected"
                : source.last_test_status === "failed"
                  ? "Failed"
                  : "Not tested";
            const isDeleting = deletingId === source.id;
            const isDeactivating = deactivatingId === source.id;
            const isRetesting = retestingId === source.id;
            const isBusy = isDeleting || isDeactivating || isRetesting;
            const canDeactivate = hasRole(user.roles, "feat:datasource:create");
            const canEditConnection = hasRole(user.roles, "api:datasource:create");
            const canDelete = hasRole(user.roles, "api:datasource:delete");

            return (
              <div
                className="connected-row"
                key={source.id}
                onClick={() =>
                  !isBusy &&
                  setNav({
                    ds: source.id,
                    table: null,
                    tab: null,
                    sub: null,
                    page: null,
                  })
                }
                style={{ opacity: isDeleting ? 0.5 : 1 }}
              >
                <div
                  style={
                    !isActive
                      ? { filter: "grayscale(0.6)", opacity: 0.7 }
                      : undefined
                  }
                >
                  <DBLogo
                    slug={m.slug}
                    size={38}
                    radius={10}
                    letter={m.letter}
                    color={m.color}
                  />
                </div>
                <div className="connected-meta">
                  <b>{source.name}</b>
                  <div className="host">
                    {source.host}:{source.port}/{source.database_name}
                    <span className="faint" style={{ marginLeft: 6 }}>
                      · schema:{" "}
                      <span className="mono">{source.default_schema}</span>
                    </span>
                  </div>
                </div>
                <div style={{ textAlign: "right", flexShrink: 0 }}>
                  <div
                    className="faint"
                    style={{ fontSize: 11.5, fontWeight: 600 }}
                  >
                    {m.label}
                  </div>
                  {source.last_tested_at && (
                    <div
                      className="faint"
                      style={{ fontSize: 11, marginTop: 2 }}
                    >
                      {new Date(source.last_tested_at).toLocaleDateString()}
                    </div>
                  )}
                </div>
                <span className={`pill ${statusClass}`}>{statusLabel}</span>

                {/* Kebab menu dropdown button */}
                <div style={{ position: "relative", flexShrink: 0 }}>
                  <button
                    data-kebab-button
                    className="icon-btn"
                    title="Options"
                    disabled={isBusy}
                    onClick={(e) => {
                      e.stopPropagation();
                      if (openMenuId === source.id) {
                        setOpenMenuId(null);
                      } else {
                        // Calculate if there's enough space below
                        const btn = e.currentTarget as HTMLButtonElement;
                        const btnRect = btn.getBoundingClientRect();
                        const menuHeight = 200; // approximate dropdown height
                        const spaceBelowButton =
                          window.innerHeight - btnRect.bottom;
                        const positionBelow = spaceBelowButton > menuHeight;
                        setMenuPositionBelow(positionBelow);
                        setOpenMenuId(source.id);
                      }
                    }}
                    style={{
                      color: "var(--text-faint)",
                      padding: "4px 6px",
                      borderRadius: 6,
                      border: "1px solid transparent",
                      background: "none",
                      cursor: "pointer",
                      transition: "color 0.15s, border-color 0.15s",
                    }}
                    onMouseEnter={(e) => {
                      const btn = e.currentTarget as HTMLButtonElement;
                      btn.style.color = "var(--accent)";
                      btn.style.borderColor = "var(--accent-ring)";
                    }}
                    onMouseLeave={(e) => {
                      const btn = e.currentTarget as HTMLButtonElement;
                      btn.style.color = "var(--text-faint)";
                      btn.style.borderColor = "transparent";
                    }}
                  >
                    <Icon name="dots" size={13} />
                  </button>

                  {/* Dropdown menu */}
                  {openMenuId === source.id && (
                    <div
                      data-kebab-menu
                      style={{
                        position: "absolute",
                        ...(menuPositionBelow
                          ? { top: "100%", marginTop: 6 }
                          : { bottom: "100%", marginBottom: 6 }),
                        right: 0,
                        backgroundColor: "var(--surface)",
                        border: "1px solid var(--border-soft)",
                        borderRadius: 8,
                        // --shadow-pop, not an rgba literal: globals.css is
                        // the single source of truth for colour, and the
                        // sibling .ss-pop popover already uses this token.
                        boxShadow: "var(--shadow-pop)",
                        zIndex: 1000,
                        minWidth: 200,
                      }}
                    >
                      {/* Reconnect option */}
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          handleRetestFromList(e, source);
                          setOpenMenuId(null);
                        }}
                        disabled={isBusy}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 10,
                          width: "100%",
                          padding: "10px 14px",
                          border: "none",
                          background: "none",
                          color: "var(--text)",
                          cursor: "pointer",
                          fontSize: 13,
                          textAlign: "left",
                          transition: "background-color 0.15s",
                        }}
                        onMouseEnter={(e) => {
                          (
                            e.currentTarget as HTMLButtonElement
                          ).style.backgroundColor = "var(--surface-2)";
                        }}
                        onMouseLeave={(e) => {
                          (
                            e.currentTarget as HTMLButtonElement
                          ).style.backgroundColor = "transparent";
                        }}
                      >
                        <Icon
                          name="refresh"
                          size={16}
                          style={{ flexShrink: 0 }}
                        />
                        <span>Reconnect</span>
                      </button>

                      {/* Deactivate option — only shown when active, and only
                          to users granted feat:datasource:create (mirrors the
                          backend's PATCH .../deactivate role requirement) */}
                      {isActive && canDeactivate && (
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            handleDeactivate(e, source);
                            setOpenMenuId(null);
                          }}
                          disabled={isBusy}
                          style={{
                            display: "flex",
                            alignItems: "center",
                            gap: 10,
                            width: "100%",
                            padding: "10px 14px",
                            border: "none",
                            background: "none",
                            color: "var(--text)",
                            cursor: "pointer",
                            fontSize: 13,
                            textAlign: "left",
                            transition: "background-color 0.15s",
                          }}
                          onMouseEnter={(e) => {
                            (
                              e.currentTarget as HTMLButtonElement
                            ).style.backgroundColor = "var(--surface-2)";
                          }}
                          onMouseLeave={(e) => {
                            (
                              e.currentTarget as HTMLButtonElement
                            ).style.backgroundColor = "transparent";
                          }}
                        >
                          <Icon
                            name="pause"
                            size={16}
                            style={{ flexShrink: 0 }}
                          />
                          <span>Deactivate</span>
                        </button>
                      )}

                      {/* Edit connection option — requires api:datasource:create,
                          the same role the backend's PUT .../connection
                          endpoint requires. Hidden rather than shown-disabled:
                          a user who can never use it doesn't need to see it. */}
                      {canEditConnection && (
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            setEditConn(source);
                            setOpenMenuId(null);
                          }}
                          disabled={isBusy}
                          style={{
                            display: "flex",
                            alignItems: "center",
                            gap: 10,
                            width: "100%",
                            padding: "10px 14px",
                            border: "none",
                            background: "none",
                            color: "var(--text)",
                            cursor: "pointer",
                            fontSize: 13,
                            textAlign: "left",
                            transition: "background-color 0.15s",
                          }}
                          onMouseEnter={(e) => {
                            (
                              e.currentTarget as HTMLButtonElement
                            ).style.backgroundColor = "var(--surface-2)";
                          }}
                          onMouseLeave={(e) => {
                            (
                              e.currentTarget as HTMLButtonElement
                            ).style.backgroundColor = "transparent";
                          }}
                        >
                          <Icon name="edit" size={16} style={{ flexShrink: 0 }} />
                          <span>Edit</span>
                        </button>
                      )}

                      {/* Divider + Delete option — requires api:datasource:delete,
                          the same role the backend's DELETE endpoint requires. */}
                      {canDelete && (
                        <>
                          <div
                            style={{
                              height: 1,
                              backgroundColor: "var(--border-soft)",
                              margin: "4px 0",
                            }}
                          />
                          <button
                            onClick={(e) => {
                              e.stopPropagation();
                              handleDelete(e, source);
                              setOpenMenuId(null);
                            }}
                            disabled={isBusy}
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 10,
                              width: "100%",
                              padding: "10px 14px",
                              border: "none",
                              background: "none",
                              color: "var(--danger)",
                              cursor: "pointer",
                              fontSize: 13,
                              textAlign: "left",
                              transition: "background-color 0.15s",
                            }}
                            onMouseEnter={(e) => {
                              (
                                e.currentTarget as HTMLButtonElement
                              ).style.backgroundColor = "var(--surface-2)";
                            }}
                            onMouseLeave={(e) => {
                              (
                                e.currentTarget as HTMLButtonElement
                              ).style.backgroundColor = "transparent";
                            }}
                          >
                            <Icon
                              name="trash"
                              size={16}
                              style={{ flexShrink: 0 }}
                            />
                            <span>{isDeleting ? "Removing…" : "Remove"}</span>
                          </button>
                        </>
                      )}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {credDb && (
        <ConnectionModal
          db={credDb}
          onClose={() => setCredDb(null)}
          onCreated={() => mutateDatasources()}
        />
      )}

      {/* Same form in edit mode — repoints an existing data source at a
          different database while keeping its annotations. */}
      {editConn && (
        <ConnectionModal
          existing={editConn}
          onClose={() => setEditConn(null)}
          onUpdated={(updated) => {
            // The drift tab caches its last detect/reconcile in localStorage
            // keyed by (datasourceId, schema) — both survive a repoint, so
            // without clearing it the tab would render the OLD database's
            // diff as current, complete with a live Reconcile button that
            // would apply against the NEW one. Clear both schema names since
            // the schema may have been renamed.
            try {
              for (const schema of new Set([
                editConn.default_schema,
                updated.default_schema,
              ])) {
                if (schema) {
                  window.localStorage.removeItem(
                    `insightx.deviation.lastRun.${updated.id}.${schema}`,
                  );
                }
              }
            } catch {
              /* private browsing / storage disabled — nothing to clean up */
            }
            mutateDatasources(
              (prev) =>
                (prev ?? []).map((s) => (s.id === updated.id ? updated : s)),
              { revalidate: true },
            );
            setEditConn(null);
          }}
        />
      )}

      {confirmDelete && (
        <ConfirmModal
          title="Remove connection"
          message={
            <>
              <strong>{confirmDelete.name}</strong> will be permanently deleted,
              along with its encrypted credentials. This cannot be undone.
              {loadingDeleteImpact && (
                <div className="faint" style={{ marginTop: 8, fontSize: 12.5 }}>
                  Checking how much annotation work would be lost…
                </div>
              )}
              {!loadingDeleteImpact &&
                deleteImpact &&
                (deleteImpact.table_count > 0 || deleteImpact.column_count > 0) && (
                  <div
                    style={{
                      marginTop: 10,
                      padding: "8px 12px",
                      borderRadius: 6,
                      background: "var(--danger-soft)",
                      color: "var(--danger)",
                      fontSize: 12.5,
                    }}
                  >
                    This will also permanently erase{" "}
                    <b>{deleteImpact.table_count}</b> table
                    {deleteImpact.table_count === 1 ? "" : "s"} and{" "}
                    <b>{deleteImpact.column_count}</b> column
                    {deleteImpact.column_count === 1 ? "" : "s"} of documented
                    annotations — descriptions, PII/sensitivity tags, and
                    relationships. None of this can be recovered. If you only
                    need to change the connection details, use{" "}
                    <b>Edit</b> instead — it keeps every annotation.
                  </div>
                )}
            </>
          }
          confirmLabel="Remove"
          onConfirm={() => doDelete(confirmDelete)}
          onCancel={() => setConfirmDelete(null)}
        />
      )}
    </div>
  );
}

export default function DataSourcePage() {
  return (
    <Suspense fallback={<div className="page-inner fade-up" />}>
      <DataSourcePageInner />
    </Suspense>
  );
}
