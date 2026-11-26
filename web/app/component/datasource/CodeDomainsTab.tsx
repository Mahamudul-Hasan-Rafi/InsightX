"use client";

/*
 * Code Annotations — value grounding for NL-to-SQL. Peer tab of Tables / Schema
 * Discovery / Schema Drift inside TableBrowserView. Backend:
 * api/app/modules/code_domains/.
 *
 * WHY THIS EXISTS
 *   Retrieval and annotations ground a question to tables and columns but
 *   never to VALUES, so a question naming a leave type had no route to the
 *   right code. Declaring a lookup table here gives the SQL generator the
 *   codes it needs.
 *
 * GENERIC FIRST (migration 0026)
 *   The first version assumed every lookup looks like ORBHRM's PYCODMAS (a
 *   category column splitting rows into domains). Most code tables do not, so
 *   the default is now NO structure:
 *     1. Declare a table — picked from the tables that really exist.
 *     2. It appears as a CARD. Clicking a card opens a TOAD-like grid of its
 *        rows (LookupDataGrid), where any row can be annotated. Annotated
 *        rows are what a flat table contributes to SQL generation.
 *     3. Optional structure hints (category column, parent/child hierarchy,
 *        composite key, row filters) let "Index code annotations" build whole
 *        groups automatically. Those groups are listed in collapsible
 *        sections BELOW the cards — one section per structure kind — and load
 *        only when expanded.
 *
 * LABEL REVIEW (structured groups)
 *   "PYHDRCDE=LV" means nothing to a model until someone says it is "Leave
 *   Type". The LLM may PROPOSE a label; only a human APPROVAL makes it visible
 *   to retrieval and the prompt, because a wrong label is worse than none.
 *
 * Which card is open lives in the URL (`?lookup=`), like every other
 * drill-down on this page, so refresh and Back land on the same grid.
 */

import { useEffect, useState } from "react";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";

import Icon from "@/app/component/common/Icon";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import Spinner from "@/app/component/common/Spinner";
import LookupDataGrid from "@/app/component/datasource/LookupDataGrid";
import LookupDeclareModal from "@/app/component/datasource/LookupDeclareModal";
import {
  deleteCodeLookupSource,
  getCodeDomains,
  postApproveDomainLabel,
  postIndexCodeDomains,
  postProposeDomainLabel,
  postRejectDomainLabel,
  getCodeDomainIndexJob,
} from "@/config/url.config";
import { useCodeLookupSources } from "@/lib/hooks/useCodeLookups";
import type { DatasourceRecord } from "@/lib/types/interface/features/datasource.interface";
import type {
  ApproveLabelPayload,
  CodeDomainItem,
  CodeDomainListResult,
  CodeLookupSource,
  DomainKind,
  IndexCodeDomainsResult,
} from "@/lib/types/interface/features/codeDomain.interface";
import { del, get, post } from "@/lib/utils/fetch.utils";
import { pollJob, type JobAccepted } from "@/lib/utils/job.utils";
import { toast } from "@/lib/utils/toast.utils";

interface Props {
  source: DatasourceRecord;
  schema: string;
  /** The open lookup table (URL `?lookup=`), or null for the card overview. */
  lookup: string | null;
  onLookupChange: (table: string | null) => void;
  /** feat:annotation:edit — gates declare / annotate / review controls. */
  canEdit: boolean;
}

/** Same page size and debounce as the sibling tabs, so they feel identical. */
const PAGE_SIZE = 10;
const SEARCH_DEBOUNCE_MS = 300;
/** How many values a collapsed domain card previews before "show all". */
const VALUE_PREVIEW = 12;

const STRUCTURE_BADGE: Record<CodeLookupSource["structure"], { label: string; cls: string }> = {
  flat: { label: "Flat", cls: "pill-slate" },
  category: { label: "Category", cls: "pill-blue" },
  hierarchy: { label: "Hierarchy", cls: "pill-blue" },
};

export default function CodeDomainsTab({ source, schema, lookup, onLookupChange, canEdit }: Props) {
  const {
    sources,
    error: sourcesError,
    isLoading: sourcesLoading,
    mutate: mutateSources,
    findByTable,
  } = useCodeLookupSources(source.id, schema);

  const [showForm, setShowForm] = useState(false);
  const [editing, setEditing] = useState<CodeLookupSource | null>(null);
  const [pendingDelete, setPendingDelete] = useState<CodeLookupSource | null>(null);

  // ── Index ──────────────────────────────────────────────────────────────
  const [lastIndex, setLastIndex] = useState<IndexCodeDomainsResult | null>(null);
  // Bumped after an index so the expanded structure sections refetch.
  const [indexRun, setIndexRun] = useState(0);
  // The POST returns 202 as soon as the job row is committed, so isMutating
  // only covers starting the run. `indexPolling` is what keeps the button
  // disabled for the run itself -- without it the button would re-enable
  // instantly while indexing was still going.
  const [indexPolling, setIndexPolling] = useState(false);
  const [indexProgress, setIndexProgress] = useState<string | null>(null);
  const { trigger: runIndex, isMutating: startingIndex } = useSWRMutation<JobAccepted, Error, string>(
    postIndexCodeDomains(source.id, schema),
    // No timeoutMs override any more: this request only starts the job, so the
    // default 20s ceiling is generous. The run itself has no deadline now.
    (url) => post(url, undefined),
  );
  const indexing = startingIndex || indexPolling;

  async function handleIndex() {
    setIndexProgress(null);
    setIndexPolling(true);
    try {
      const accepted = await runIndex();
      if (accepted.reused) {
        toast.info("An index run was already in progress for this schema — watching that one.");
      }
      const result = await pollJob<IndexCodeDomainsResult>(
        (jobId) => getCodeDomainIndexJob(source.id, jobId),
        accepted.job_id,
        setIndexProgress,
      );
      setLastIndex(result);
      if (result.errors.length) {
        toast.error(`Indexed with ${result.errors.length} error(s) — see details below.`);
      } else {
        toast.success(
          `Indexed ${result.domains_total} group(s) and checked ${result.rows_checked} annotated row(s).`,
        );
      }
      setIndexRun((n) => n + 1);
      await mutateSources();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Indexing failed.");
    } finally {
      setIndexPolling(false);
      setIndexProgress(null);
    }
  }

  async function confirmDelete() {
    const src = pendingDelete;
    setPendingDelete(null);
    if (!src) return;
    try {
      await del(deleteCodeLookupSource(source.id, src.id));
      toast.success(`Removed ${src.table_name}, its ${src.domain_count} group(s) and ${src.annotated_rows} row note(s).`);
      if (lookup && lookup.toUpperCase() === src.table_name.toUpperCase()) onLookupChange(null);
      setIndexRun((n) => n + 1);
      await mutateSources();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not remove the lookup table.");
    }
  }

  // ── Drill-down: one declared table's rows ─────────────────────────────────
  const open = lookup ? findByTable(lookup) : undefined;
  if (lookup && open) {
    return (
      <div>
        <div className="row" style={{ alignItems: "center", gap: 10, marginBottom: 12, flexWrap: "wrap" }}>
          <button className="btn btn-ghost btn-sm" onClick={() => onLookupChange(null)}>
            <Icon name="chevronL" size={13} /> All lookup tables
          </button>
          <Icon name="table" size={16} style={{ color: "var(--text-faint)" }} />
          <h3 className="mono" style={{ margin: 0, fontSize: 14, fontWeight: 700 }}>
            {open.table_name}
          </h3>
          <StructureBadges src={open} />
        </div>
        <LookupDataGrid
          datasourceId={source.id}
          schema={schema}
          source={open}
          canEdit={canEdit}
          onChanged={() => mutateSources()}
        />
      </div>
    );
  }

  const kinds = new Set(sources.map((s) => s.structure));

  return (
    <div>
      {/* ── 1. Declared lookup tables ──────────────────────────────────── */}
      <div className="card card-pad" style={{ marginBottom: 16 }}>
        <div className="row" style={{ alignItems: "center", gap: 10, marginBottom: 8, flexWrap: "wrap" }}>
          <Icon name="table" size={16} style={{ color: "var(--text-faint)" }} />
          <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>Lookup tables</h3>
          <span className="faint" style={{ fontSize: 12 }}>
            Tables whose rows are business codes. Open one to browse and annotate its rows.
          </span>
          <div style={{ marginLeft: "auto", display: "flex", gap: 8 }}>
            {canEdit && (
              <button
                className="btn btn-subtle btn-sm"
                onClick={() => {
                  setEditing(null);
                  setShowForm(true);
                }}
              >
                <Icon name="plus" size={14} /> Declare table
              </button>
            )}
            {canEdit && (
              <button
                className="btn btn-primary btn-sm"
                onClick={handleIndex}
                disabled={indexing || !sources.length}
                title={
                  sources.length
                    ? "Re-check annotated rows against the database and rebuild structured groups"
                    : "Declare a lookup table first"
                }
              >
                {indexing ? <Spinner size={12} /> : <Icon name="refresh" size={14} />}
                {indexing ? ` ${indexProgress ?? "Indexing…"}` : "Index code annotations"}
              </button>
            )}
          </div>
        </div>

        {sourcesLoading && (
          <div className="faint" style={{ fontSize: 13 }}>
            <Spinner size={12} /> Loading lookup tables…
          </div>
        )}
        {sourcesError && (
          <div style={{ color: "var(--danger)", fontSize: 13 }}>
            ⚠ Could not load lookup tables. {sourcesError instanceof Error ? sourcesError.message : ""}
          </div>
        )}
        {lookup && !open && !sourcesLoading && (
          <div className="faint" style={{ fontSize: 13, marginBottom: 8 }}>
            {lookup} is not a declared lookup table.
          </div>
        )}
        {!sourcesLoading && sources.length === 0 && (
          <p className="muted" style={{ margin: 0, fontSize: 13 }}>
            No lookup tables declared for <b>{schema}</b>. Code grounding is off for this schema, and SQL
            generation behaves exactly as before.
          </p>
        )}

        {sources.length > 0 && (
          <div
            className="grid"
            style={{ gridTemplateColumns: "repeat(auto-fill, minmax(300px, 1fr))", gap: 12, marginTop: 8 }}
          >
            {sources.map((s) => (
              <LookupCard
                key={s.id}
                src={s}
                canEdit={canEdit}
                onOpen={() => onLookupChange(s.table_name)}
                onEdit={() => {
                  setShowForm(false);
                  setEditing(s);
                }}
                onDelete={() => setPendingDelete(s)}
              />
            ))}
          </div>
        )}

        {lastIndex && (
          <div className="faint" style={{ fontSize: 12.5, marginTop: 10 }}>
            Last index: {lastIndex.domains_total} group(s) from {lastIndex.sources} table(s) — {lastIndex.embedded}{" "}
            embedded, {lastIndex.unchanged} unchanged, {lastIndex.deleted} removed. Row notes: {lastIndex.rows_checked}{" "}
            checked, {lastIndex.rows_embedded} re-embedded, {lastIndex.rows_stale} stale.
            {lastIndex.truncated.length > 0 && (
              <div style={{ color: "var(--warn)" }}>Truncated (row ceiling hit): {lastIndex.truncated.join(", ")}</div>
            )}
            {lastIndex.errors.map((e, i) => (
              <div key={i} style={{ color: "var(--danger)" }}>
                {e}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* ── 2. Structured groups — one collapsible section per kind ────── */}
      {kinds.has("category") && (
        <StructureSection
          key={`category-${indexRun}`}
          kind="category"
          title="Code annotations"
          subtitle="One group per category value (e.g. PYHDRCDE = 'LV')."
          source={source}
          schema={schema}
          canEdit={canEdit}
        />
      )}
      {kinds.has("hierarchy") && (
        <StructureSection
          key={`hierarchy-${indexRun}`}
          kind="hierarchy"
          title="Code hierarchy"
          subtitle="One group per parent code, listing its direct children."
          source={source}
          schema={schema}
          canEdit={canEdit}
        />
      )}

      {/* Declare / edit structure — a modal, so the tab never grows a form. */}
      {(showForm || editing) && (
        <LookupDeclareModal
          key={editing?.id ?? "new"}
          datasourceId={source.id}
          schema={schema}
          editing={editing}
          onClose={() => {
            setShowForm(false);
            setEditing(null);
          }}
          onDone={() => {
            setIndexRun((n) => n + 1);
            void mutateSources();
          }}
        />
      )}

      {pendingDelete && (
        <ConfirmModal
          title="Remove lookup table?"
          message={`${pendingDelete.table_name} will no longer be used for value grounding. Its ${pendingDelete.domain_count} indexed group(s) and ${pendingDelete.annotated_rows} row annotation(s) are deleted. The table itself is not touched.`}
          confirmLabel="Remove"
          onConfirm={confirmDelete}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// One declared table — a card a little larger than the schema browser's
// ─────────────────────────────────────────────────────────────────────────────

function StructureBadges({ src }: { src: CodeLookupSource }) {
  const badge = STRUCTURE_BADGE[src.structure];
  return (
    <span style={{ display: "inline-flex", gap: 4, flexWrap: "wrap" }}>
      <span className={`pill ${badge.cls}`} style={{ fontSize: 10.5 }}>
        {badge.label}
      </span>
      {(src.key_columns?.length ?? 0) > 1 && (
        <span className="pill" style={{ fontSize: 10.5 }}>
          Composite key
        </span>
      )}
      {src.row_filters.length > 0 && (
        <span className="pill" style={{ fontSize: 10.5 }} title={src.row_filters.map((f) => `${f.column} = '${f.value}'`).join(" AND ")}>
          Filtered
        </span>
      )}
    </span>
  );
}

function LookupCard({
  src,
  canEdit,
  onOpen,
  onEdit,
  onDelete,
}: {
  src: CodeLookupSource;
  canEdit: boolean;
  onOpen: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const detail =
    src.structure === "category"
      ? `${src.discriminator_column} → ${src.code_column} / ${src.label_column}`
      : src.structure === "hierarchy"
        ? `${src.parent_column} → ${src.code_column}${src.label_column ? ` / ${src.label_column}` : ""}`
        : src.code_column
          ? `${src.code_column}${src.label_column ? ` / ${src.label_column}` : ""}`
          : "No structure — annotate rows";
  return (
    <div
      role="button"
      tabIndex={0}
      onClick={onOpen}
      onKeyDown={(e) => (e.key === "Enter" ? onOpen() : undefined)}
      className="card"
      style={{
        padding: "20px 22px",
        borderRadius: 14,
        border: "1px solid var(--border-soft)",
        cursor: "pointer",
        display: "flex",
        flexDirection: "column",
        gap: 10,
        transition: "border-color 0.15s, box-shadow 0.15s",
      }}
      onMouseEnter={(e) => {
        e.currentTarget.style.borderColor = "var(--border-strong)";
        e.currentTarget.style.boxShadow = "0 0 0 2px var(--accent-ring)";
      }}
      onMouseLeave={(e) => {
        e.currentTarget.style.borderColor = "var(--border-soft)";
        e.currentTarget.style.boxShadow = "none";
      }}
    >
      <div className="row" style={{ alignItems: "center", gap: 12 }}>
        <div
          style={{
            width: 48,
            height: 48,
            borderRadius: 11,
            background: "var(--accent-soft-2)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            flexShrink: 0,
          }}
        >
          <Icon name="table" size={22} style={{ color: "var(--accent-text)" }} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div className="mono" style={{ fontWeight: 700, fontSize: 13.5, letterSpacing: "0.04em", wordBreak: "break-word" }}>
            {src.table_name}
          </div>
          <div className="faint mono" style={{ fontSize: 11.5, marginTop: 3, overflow: "hidden", textOverflow: "ellipsis" }}>
            {detail}
          </div>
        </div>
        {canEdit && (
          <div style={{ display: "flex", gap: 2 }} onClick={(e) => e.stopPropagation()}>
            <button className="btn btn-ghost btn-sm" title="Edit structure" onClick={onEdit}>
              <Icon name="edit" size={13} />
            </button>
            <button className="btn btn-ghost btn-sm" title="Remove this lookup table" onClick={onDelete}>
              <Icon name="trash" size={13} />
            </button>
          </div>
        )}
      </div>
      <div className="row" style={{ gap: 8, alignItems: "center", flexWrap: "wrap", fontSize: 12 }}>
        <StructureBadges src={src} />
        <span className="faint">
          {src.annotated_rows} annotated row{src.annotated_rows === 1 ? "" : "s"}
          {src.structure !== "flat" && ` · ${src.domain_count} group${src.domain_count === 1 ? "" : "s"}`}
        </span>
        {src.stale_rows > 0 && (
          <span
            className="pill pill-amber"
            style={{ fontSize: 10.5 }}
            title="Annotated rows not found in the database on the last index — review them in the grid."
          >
            {src.stale_rows} stale
          </span>
        )}
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// A structure section — collapsed by default, loads its catalog on expand
// ─────────────────────────────────────────────────────────────────────────────

function StructureSection({
  kind,
  title,
  subtitle,
  source,
  schema,
  canEdit,
}: {
  kind: DomainKind;
  title: string;
  subtitle: string;
  source: DatasourceRecord;
  schema: string;
  canEdit: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [searchTerm, setSearchTerm] = useState("");
  const [page, setPage] = useState(1);

  useEffect(() => {
    const t = setTimeout(() => {
      setSearchTerm(searchInput.trim());
      setPage(1);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [searchInput]);

  // The count for the header is a 1-row fetch, always on; the full catalog
  // only once the section is expanded.
  const { data: countData } = useSWR<CodeDomainListResult>(
    getCodeDomains(source.id, schema, 1, 0, "", false, kind),
    get,
  );
  const {
    data: domains,
    isLoading,
    error,
    mutate,
  } = useSWR<CodeDomainListResult>(
    expanded ? getCodeDomains(source.id, schema, PAGE_SIZE, (page - 1) * PAGE_SIZE, searchTerm, false, kind) : null,
    get,
    { keepPreviousData: true },
  );
  const totalPages = Math.max(1, Math.ceil((domains?.total ?? 0) / PAGE_SIZE));

  return (
    <div className="card" style={{ marginBottom: 12 }}>
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="row"
        style={{
          width: "100%",
          alignItems: "center",
          gap: 10,
          padding: "14px 18px",
          background: "none",
          border: "none",
          cursor: "pointer",
          textAlign: "left",
          color: "var(--text)",
        }}
      >
        <Icon name={expanded ? "chevronD" : "chevronR"} size={14} style={{ color: "var(--text-faint)" }} />
        <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>{title}</h3>
        <span className="pill">{countData ? `${countData.total} indexed` : "…"}</span>
        <span className="faint" style={{ fontSize: 12 }}>
          {subtitle}
        </span>
        <span className="faint" style={{ marginLeft: "auto", fontSize: 12 }}>
          Only <b>approved</b> labels are used by SQL generation.
        </span>
      </button>

      {expanded && (
        <div style={{ padding: "0 18px 16px" }}>
          <div style={{ display: "flex", gap: 10, alignItems: "center", marginBottom: 12 }}>
            <Icon name="search" size={16} style={{ color: "var(--text-faint)" }} />
            <input
              className="input"
              placeholder="Search by group value, label or any code label (e.g. leave)"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              style={{ flex: 1, padding: "8px 12px" }}
            />
          </div>

          {isLoading && !domains && (
            <div className="faint" style={{ textAlign: "center" }}>
              <Spinner size={14} /> Loading…
            </div>
          )}
          {error && (
            <div style={{ color: "var(--danger)" }}>⚠ Could not load groups. {error instanceof Error ? error.message : ""}</div>
          )}
          {domains && domains.items.length === 0 && (
            <div className="muted" style={{ fontSize: 13 }}>
              {searchTerm ? `Nothing matches “${searchTerm}”.` : "Nothing indexed yet — click Index code annotations."}
            </div>
          )}
          {domains?.items.map((d) => (
            // Keyed on the labels too: after a propose/approve the card remounts
            // and re-seeds its editable draft from server state, instead of an
            // effect copying props into state.
            <DomainCard
              key={`${d.id}:${d.label_status}:${d.proposed_label ?? ""}:${d.domain_label ?? ""}`}
              domain={d}
              source={source}
              canEdit={canEdit}
              onChanged={() => mutate()}
            />
          ))}
          {totalPages > 1 && (
            <div className="row" style={{ gap: 8, justifyContent: "center", marginTop: 12 }}>
              <button className="btn btn-ghost btn-sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                Prev
              </button>
              <span className="faint" style={{ fontSize: 12.5, alignSelf: "center" }}>
                Page {page} of {totalPages}
              </span>
              <button className="btn btn-ghost btn-sm" disabled={page >= totalPages} onClick={() => setPage(page + 1)}>
                Next
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// One group — values preview + label review
// ─────────────────────────────────────────────────────────────────────────────

function DomainCard({
  domain,
  source,
  canEdit,
  onChanged,
}: {
  domain: CodeDomainItem;
  source: DatasourceRecord;
  canEdit: boolean;
  onChanged: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [draftLabel, setDraftLabel] = useState(domain.domain_label ?? domain.proposed_label ?? "");
  const [busy, setBusy] = useState<"" | "propose" | "approve" | "reject">("");

  async function act(kind: "propose" | "approve" | "reject") {
    setBusy(kind);
    try {
      if (kind === "propose") {
        await post(postProposeDomainLabel(source.id, domain.id));
        toast.success("Label proposed — review it before approving.");
      } else if (kind === "approve") {
        const body: ApproveLabelPayload = { label: draftLabel.trim() || null };
        await post<CodeDomainItem, ApproveLabelPayload>(postApproveDomainLabel(source.id, domain.id), body);
        toast.success("Label approved — it will be used by SQL generation.");
      } else {
        await post(postRejectDomainLabel(source.id, domain.id));
        toast.info("Label rejected.");
      }
      onChanged();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Action failed.");
    } finally {
      setBusy("");
    }
  }

  const statusPill = {
    approved: <span className="pill pill-green">Approved</span>,
    proposed: <span className="pill pill-amber">Proposed — needs review</span>,
    rejected: <span className="pill pill-red">Rejected</span>,
    unlabelled: <span className="pill">Unlabelled</span>,
  }[domain.label_status];

  const values = expanded ? domain.values : domain.values.slice(0, VALUE_PREVIEW);
  // A hierarchy group is "the children of parent X"; a category group is
  // "rows whose category column = X".
  const heading =
    domain.domain_kind === "hierarchy"
      ? `children of ${domain.discriminator_column} = '${domain.discriminator_value}'`
      : `${domain.discriminator_column} = '${domain.discriminator_value}'`;

  return (
    <div className="card card-pad" style={{ marginBottom: 10 }}>
      <div className="row" style={{ alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <span className="mono" style={{ fontWeight: 600 }}>
          {heading}
        </span>
        <span className="faint" style={{ fontSize: 12 }}>
          {domain.table_name} · {domain.value_count} value{domain.value_count === 1 ? "" : "s"}
        </span>
        {statusPill}
        {domain.label_status === "approved" && domain.domain_label && <b style={{ fontSize: 13 }}>{domain.domain_label}</b>}
      </div>

      {canEdit && (
        <div className="row" style={{ gap: 8, marginTop: 10, alignItems: "center", flexWrap: "wrap" }}>
          <input
            className="input"
            value={draftLabel}
            placeholder="Group label, e.g. Leave Type"
            onChange={(e) => setDraftLabel(e.target.value)}
            style={{ flex: "1 1 220px", padding: "6px 10px" }}
          />
          <button className="btn btn-subtle btn-sm" disabled={!!busy} onClick={() => act("propose")}>
            {busy === "propose" ? <Spinner size={12} /> : <Icon name="sparkle" size={14} />} Propose
          </button>
          <button className="btn btn-primary btn-sm" disabled={!!busy || !draftLabel.trim()} onClick={() => act("approve")}>
            {busy === "approve" ? <Spinner size={12} /> : <Icon name="check" size={14} />} Approve
          </button>
          <button
            className="btn btn-ghost btn-sm"
            disabled={!!busy || domain.label_status === "unlabelled"}
            onClick={() => act("reject")}
          >
            Reject
          </button>
        </div>
      )}

      <div style={{ marginTop: 10, fontSize: 12.5, lineHeight: 1.7 }}>
        {values.map((v) => (
          <span
            key={v.code}
            className={`pill${v.note ? " pill-blue" : ""}`}
            style={{ marginRight: 6, marginBottom: 4 }}
            title={v.note ? `Row note: ${v.note}` : undefined}
          >
            <span className="mono">{v.code}</span>&nbsp;{v.label}
          </span>
        ))}
        {(domain.values.length > VALUE_PREVIEW || domain.values_truncated) && (
          <button className="btn btn-ghost btn-sm" onClick={() => setExpanded((e) => !e)}>
            {expanded ? "Show fewer" : `Show ${domain.values_truncated ? "preview of " : "all "}${domain.value_count}`}
          </button>
        )}
      </div>
    </div>
  );
}
