"use client";

/*
 * Code Domains — value grounding for NL-to-SQL (ORBHRM accuracy plan, Phase
 * B1). Peer tab of Tables / Schema Discovery / Schema Drift inside
 * TableBrowserView. Backend: api/app/modules/code_domains/.
 *
 * WHY THIS EXISTS
 *   Legacy schemas keep business values in discriminated lookup tables —
 *   ORBHRM's PYCODMAS holds 76 "code domains" (leave types, employee
 *   categories, designations...) split by PYHDRCDE. Retrieval and annotations
 *   ground a question to tables and columns but never to VALUES, so a question
 *   naming a leave type had no route to the right code. Declaring the lookup
 *   table here lets the backend index one embedded row per domain; the SQL
 *   generator is then shown the matching domain's real codes.
 *
 * THREE SECTIONS
 *   1. Declared lookup sources — add / remove. Declared, never auto-detected:
 *      a declared config is deterministic and reviewable.
 *   2. Index — reads every source from the target database and embeds only
 *      domains whose content changed. Synchronous; reports a summary.
 *   3. Domain catalog — paginated + server-side search, with label review.
 *      "PYHDRCDE=LV" means nothing to a model until someone says it is
 *      "Leave Type". The LLM may PROPOSE a label; only a human APPROVAL makes
 *      it visible to retrieval and the prompt, because a wrong label is worse
 *      than none.
 *
 * Search follows SchemaDiscoveryTab's convention: the debounced term is part
 * of the SWR key, so a slow response for an older prefix can never overwrite
 * the current one (no separate sequence guard needed).
 */

import { useEffect, useState } from "react";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import { del, get, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import {
  deleteCodeLookupSource,
  getCodeDomains,
  getCodeLookupSources,
  postApproveDomainLabel,
  postCodeLookupSource,
  postIndexCodeDomains,
  postProposeDomainLabel,
  postRejectDomainLabel,
} from "@/config/url.config";
import type { DatasourceRecord } from "@/lib/types/interface/features/datasource.interface";
import type {
  ApproveLabelPayload,
  CodeDomainItem,
  CodeDomainListResult,
  CodeLookupSource,
  CodeLookupSourceCreatePayload,
  CodeReferenceFormat,
  IndexCodeDomainsResult,
} from "@/lib/types/interface/features/codeDomain.interface";

interface Props {
  source: DatasourceRecord;
  schema: string;
}

/** Same page size and debounce as the sibling tabs, so they feel identical. */
const PAGE_SIZE = 10;
const SEARCH_DEBOUNCE_MS = 300;
/** How many values a collapsed domain card previews before "show all". */
const VALUE_PREVIEW = 12;

const EMPTY_SOURCE_FORM = {
  table_name: "",
  discriminator_column: "",
  code_column: "",
  label_column: "",
  filter_column: "",
  filter_value: "",
  reference_format: "concatenated" as CodeReferenceFormat,
};

export default function CodeDomainsTab({ source, schema }: Props) {
  // ── Sources ────────────────────────────────────────────────────────────
  const sourcesKey = getCodeLookupSources(source.id, schema);
  const {
    data: sources,
    isLoading: sourcesLoading,
    error: sourcesError,
    mutate: mutateSources,
  } = useSWR<CodeLookupSource[]>(sourcesKey, get);

  const [form, setForm] = useState(EMPTY_SOURCE_FORM);
  const [showForm, setShowForm] = useState(false);

  const { trigger: createSource, isMutating: creatingSource } = useSWRMutation<
    CodeLookupSource,
    Error,
    string,
    CodeLookupSourceCreatePayload
  >(postCodeLookupSource(source.id), (url, { arg }) => post(url, arg));

  async function handleCreateSource() {
    // Identifiers are case-significant for quoted Oracle names; the ORBHRM
    // schema is upper-case, so trim but do not re-case what the user typed.
    const payload: CodeLookupSourceCreatePayload = {
      schema_name: schema,
      table_name: form.table_name.trim(),
      discriminator_column: form.discriminator_column.trim(),
      code_column: form.code_column.trim(),
      label_column: form.label_column.trim(),
      filter_column: form.filter_column.trim() || null,
      filter_value: form.filter_value.trim() || null,
      reference_format: form.reference_format,
    };
    if (!payload.table_name || !payload.discriminator_column || !payload.code_column || !payload.label_column) {
      toast.error("Table, discriminator, code and label columns are all required.");
      return;
    }
    if (Boolean(payload.filter_column) !== Boolean(payload.filter_value)) {
      toast.error("A row filter needs both a column and a value.");
      return;
    }
    try {
      await createSource(payload);
      toast.success(`Declared ${payload.table_name}.${payload.discriminator_column} as a lookup source.`);
      setForm(EMPTY_SOURCE_FORM);
      setShowForm(false);
      await mutateSources();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not declare the lookup source.");
    }
  }

  async function handleDeleteSource(src: CodeLookupSource) {
    try {
      await del(deleteCodeLookupSource(source.id, src.id));
      toast.success(`Removed ${src.table_name}.${src.discriminator_column} and its ${src.domain_count} domain(s).`);
      await Promise.all([mutateSources(), mutateDomains()]);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not remove the lookup source.");
    }
  }

  // ── Index ──────────────────────────────────────────────────────────────
  const [lastIndex, setLastIndex] = useState<IndexCodeDomainsResult | null>(null);
  const { trigger: runIndex, isMutating: indexing } = useSWRMutation<IndexCodeDomainsResult, Error, string>(
    postIndexCodeDomains(source.id, schema),
    // Reading a ~10k-row lookup table over a VPN plus one embedding batch can
    // take a while; give it the same generous budget as schema discovery.
    (url) => post(url, undefined, { timeoutMs: 10 * 60 * 1000 }),
  );

  async function handleIndex() {
    try {
      const result = await runIndex();
      setLastIndex(result);
      if (result.errors.length) {
        toast.error(`Indexed with ${result.errors.length} error(s) — see details below.`);
      } else {
        toast.success(
          `Indexed ${result.domains_total} domain(s): ${result.embedded} embedded, ${result.unchanged} unchanged.`,
        );
      }
      await Promise.all([mutateSources(), mutateDomains()]);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Indexing failed.");
    }
  }

  // ── Domain catalog ─────────────────────────────────────────────────────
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

  const {
    data: domains,
    isLoading: domainsLoading,
    error: domainsError,
    mutate: mutateDomains,
  } = useSWR<CodeDomainListResult>(
    getCodeDomains(source.id, schema, PAGE_SIZE, (page - 1) * PAGE_SIZE, searchTerm),
    get,
    { keepPreviousData: true },
  );
  const totalPages = Math.max(1, Math.ceil((domains?.total ?? 0) / PAGE_SIZE));

  return (
    <div>
      {/* ── 1. Sources ─────────────────────────────────────────────────── */}
      <div className="card card-pad" style={{ marginBottom: 16 }}>
        <div className="row" style={{ alignItems: "center", gap: 10, marginBottom: 8 }}>
          <Icon name="table" size={16} style={{ color: "var(--text-faint)" }} />
          <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>Code lookup tables</h3>
          <span className="faint" style={{ fontSize: 12 }}>
            Tables whose rows are business codes, split into domains by a discriminator column.
          </span>
          <div style={{ marginLeft: "auto", display: "flex", gap: 8 }}>
            <button className="btn btn-subtle btn-sm" onClick={() => setShowForm((v) => !v)}>
              <Icon name="plus" size={14} /> Declare table
            </button>
            <button
              className="btn btn-primary btn-sm"
              onClick={handleIndex}
              disabled={indexing || !sources?.length}
              title={sources?.length ? "Read declared tables and embed changed domains" : "Declare a lookup table first"}
            >
              {indexing ? <Spinner size={12} /> : <Icon name="refresh" size={14} />}
              {indexing ? " Indexing…" : " Index code domains"}
            </button>
          </div>
        </div>

        {showForm && (
          <div className="card card-pad" style={{ marginBottom: 12, background: "var(--surface-2)" }}>
            <div
              className="grid"
              style={{ gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 10 }}
            >
              {(
                [
                  ["table_name", "Lookup table", "PYCODMAS"],
                  ["discriminator_column", "Discriminator column", "PYHDRCDE"],
                  ["code_column", "Code column", "PYSOFCDE"],
                  ["label_column", "Label column", "PYCODDES"],
                  ["filter_column", "Row filter column (optional)", "PYCOMCDE"],
                  ["filter_value", "Row filter value (optional)", "999"],
                ] as const
              ).map(([key, label, placeholder]) => (
                <label key={key} style={{ fontSize: 12 }}>
                  <span className="muted">{label}</span>
                  <input
                    className="input"
                    value={form[key]}
                    placeholder={placeholder}
                    onChange={(e) => setForm({ ...form, [key]: e.target.value })}
                    style={{ width: "100%", marginTop: 4 }}
                  />
                </label>
              ))}
              <label style={{ fontSize: 12 }}>
                <span className="muted">How other tables store a code</span>
                <select
                  className="input"
                  value={form.reference_format}
                  onChange={(e) => setForm({ ...form, reference_format: e.target.value as CodeReferenceFormat })}
                  style={{ width: "100%", marginTop: 4 }}
                >
                  <option value="concatenated">Discriminator + code (e.g. CT002)</option>
                  <option value="code_only">Code only (e.g. 002)</option>
                </select>
              </label>
            </div>
            <div className="row" style={{ gap: 8, marginTop: 12, justifyContent: "flex-end" }}>
              <button className="btn btn-ghost btn-sm" onClick={() => setShowForm(false)}>
                Cancel
              </button>
              <button className="btn btn-primary btn-sm" onClick={handleCreateSource} disabled={creatingSource}>
                {creatingSource ? "Saving…" : "Declare"}
              </button>
            </div>
          </div>
        )}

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
        {sources && sources.length === 0 && !showForm && (
          <p className="muted" style={{ margin: 0, fontSize: 13 }}>
            No lookup tables declared for <b>{schema}</b>. Code grounding is off for this schema, and SQL
            generation behaves exactly as before.
          </p>
        )}
        {sources && sources.length > 0 && (
          <table className="tbl">
            <thead>
              <tr>
                <th>Table</th>
                <th>Discriminator</th>
                <th>Code / label</th>
                <th>Filter</th>
                <th>Stored as</th>
                <th>Domains</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {sources.map((s) => (
                <tr key={s.id}>
                  <td className="mono">{s.table_name}</td>
                  <td className="mono">{s.discriminator_column}</td>
                  <td className="mono">
                    {s.code_column} / {s.label_column}
                  </td>
                  <td className="mono">{s.filter_column ? `${s.filter_column} = '${s.filter_value}'` : "—"}</td>
                  <td>{s.reference_format === "concatenated" ? "disc + code" : "code only"}</td>
                  <td>{s.domain_count}</td>
                  <td style={{ textAlign: "right" }}>
                    <button
                      className="btn btn-ghost btn-sm"
                      title="Remove this lookup table and its indexed domains"
                      onClick={() => handleDeleteSource(s)}
                    >
                      <Icon name="trash" size={14} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {lastIndex && (
          <div className="faint" style={{ fontSize: 12.5, marginTop: 10 }}>
            Last index: {lastIndex.domains_total} domain(s) from {lastIndex.sources} table(s) —{" "}
            {lastIndex.embedded} embedded, {lastIndex.unchanged} unchanged, {lastIndex.deleted} removed.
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

      {/* ── 2. Domain catalog ──────────────────────────────────────────── */}
      <div className="row" style={{ alignItems: "center", gap: 10, marginBottom: 12 }}>
        <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>Code domains</h3>
        {domains && <span className="pill">{searchTerm ? `${domains.total} matching` : `${domains.total} indexed`}</span>}
        <span className="faint" style={{ marginLeft: "auto", fontSize: 12 }}>
          Only <b>approved</b> labels are used by SQL generation.
        </span>
      </div>

      <div className="card card-pad" style={{ marginBottom: 12 }}>
        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          <Icon name="search" size={16} style={{ color: "var(--text-faint)" }} />
          <input
            className="input"
            placeholder="Search by discriminator value, label or any code label (e.g. leave)"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            style={{ flex: 1, padding: "8px 12px" }}
          />
          {searchInput && (
            <button
              type="button"
              title="Clear search"
              onClick={() => setSearchInput("")}
              style={{ background: "none", border: "none", cursor: "pointer", color: "var(--text-faint)" }}
            >
              <Icon name="x" size={16} />
            </button>
          )}
        </div>
      </div>

      {domainsLoading && !domains && (
        <div className="card card-pad faint" style={{ textAlign: "center" }}>
          <Spinner size={14} /> Loading code domains…
        </div>
      )}
      {domainsError && (
        <div className="card card-pad" style={{ color: "var(--danger)" }}>
          ⚠ Could not load code domains. {domainsError instanceof Error ? domainsError.message : ""}
        </div>
      )}
      {domains && domains.items.length === 0 && (
        <div className="card card-pad muted" style={{ fontSize: 13 }}>
          {searchTerm
            ? `No code domain matches “${searchTerm}”.`
            : "No code domains indexed yet — declare a lookup table and click Index code domains."}
        </div>
      )}

      {domains?.items.map((d) => (
        // Keyed on the labels too: after a propose/approve the card remounts and
        // re-seeds its editable draft from server state, instead of an effect
        // copying props into state.
        <DomainCard
          key={`${d.id}:${d.label_status}:${d.proposed_label ?? ""}:${d.domain_label ?? ""}`}
          domain={d}
          source={source}
          onChanged={() => mutateDomains()}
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
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// One domain — values preview + label review
// ─────────────────────────────────────────────────────────────────────────────

function DomainCard({
  domain,
  source,
  onChanged,
}: {
  domain: CodeDomainItem;
  source: DatasourceRecord;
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

  return (
    <div className="card card-pad" style={{ marginBottom: 10 }}>
      <div className="row" style={{ alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <span className="mono" style={{ fontWeight: 600 }}>
          {domain.discriminator_column} = &apos;{domain.discriminator_value}&apos;
        </span>
        <span className="faint" style={{ fontSize: 12 }}>
          {domain.table_name} · {domain.value_count} value{domain.value_count === 1 ? "" : "s"}
        </span>
        {statusPill}
        {domain.label_status === "approved" && domain.domain_label && <b style={{ fontSize: 13 }}>{domain.domain_label}</b>}
      </div>

      <div className="row" style={{ gap: 8, marginTop: 10, alignItems: "center", flexWrap: "wrap" }}>
        <input
          className="input"
          value={draftLabel}
          placeholder="Domain label, e.g. Leave Type"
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

      <div style={{ marginTop: 10, fontSize: 12.5, lineHeight: 1.7 }}>
        {values.map((v) => (
          <span key={v.code} className="pill" style={{ marginRight: 6, marginBottom: 4 }}>
            <span className="mono">{v.code}</span>&nbsp;{v.label}
          </span>
        ))}
        {(domain.values.length > VALUE_PREVIEW || domain.values_truncated) && (
          <button className="btn btn-ghost btn-sm" onClick={() => setExpanded((e) => !e)}>
            {expanded
              ? "Show fewer"
              : `Show ${domain.values_truncated ? "preview of " : "all "}${domain.value_count}`}
          </button>
        )}
      </div>
    </div>
  );
}
