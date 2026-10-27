"use client";

/*
 * Query Rules — datasource-level conventions for NL-to-SQL. Peer tab of
 * Tables / Schema Discovery / Schema Drift / Code Annotations inside
 * TableBrowserView. Backend: api/app/modules/query_rules/.
 *
 * WHY THIS EXISTS
 *   SQL models build almost-right SQL for multi-clause business definitions
 *   and drop one or two clauses — a different one each time. Conventions that
 *   span tables ("a current employee is …", "attendance counts only employees
 *   inside their employment window") used to live inside ONE table's
 *   annotation, so they vanished whenever that table was not selected. A rule
 *   written here reaches every SQL prompt it applies to:
 *     * scope "always"  — every question on this schema;
 *     * scope "tables"  — only when one of its trigger tables is selected.
 *   Never by similarity, and a rule only ADDS TEXT (plus its declared
 *   required tables); it never rewrites SQL.
 *
 * LAYOUT (kept short on purpose)
 *   1. Rules list + budget meter (enabled "always" rules are spent on every
 *      prompt; the server keeps whole rules only, lowest priority first).
 *   2. Create / edit happens in QueryRuleModal — never inline, so the tab does
 *      not grow a long form under the list.
 *   3. Preview — a collapsed bar; expand it to pick tables and see exactly
 *      what the SQL model would receive.
 *
 * Write controls are disabled without feat:annotation:edit, mirroring the
 * annotation editor (the backend enforces the same role).
 */

import { useState } from "react";
import useSWR from "swr";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import QueryRuleModal, { TablePicker } from "@/app/component/datasource/QueryRuleModal";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import { del, get, patch, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import { getQueryRules, postPreviewQueryRules, queryRuleUrl } from "@/config/url.config";
import type { DatasourceRecord } from "@/lib/types/interface/features/datasource.interface";
import type {
  QueryRule,
  QueryRuleListResult,
  QueryRulePayload,
  QueryRulePreviewPayload,
  QueryRulePreviewResult,
} from "@/lib/types/interface/features/queryRule.interface";

interface Props {
  source: DatasourceRecord;
  schema: string;
  /** feat:annotation:edit — without it every write control is disabled. */
  canEdit: boolean;
}

export default function QueryRulesTab({ source, schema, canEdit }: Props) {
  const listKey = getQueryRules(source.id, schema);
  const { data, isLoading, error, mutate } = useSWR<QueryRuleListResult>(listKey, get);

  // The modal: null = closed; { rule: null } = creating; { rule } = editing.
  const [modal, setModal] = useState<{ rule: QueryRule | null } | null>(null);
  // A rule awaiting delete confirmation — deleting used to happen on one click.
  const [pendingDelete, setPendingDelete] = useState<QueryRule | null>(null);

  async function handleToggle(rule: QueryRule) {
    try {
      await patch<QueryRule, Partial<QueryRulePayload>>(queryRuleUrl(source.id, rule.id, schema), {
        enabled: !rule.enabled,
      });
      await mutate();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not change the rule.");
    }
  }

  async function confirmDelete() {
    const rule = pendingDelete;
    setPendingDelete(null);
    if (!rule) return;
    try {
      await del(queryRuleUrl(source.id, rule.id, schema));
      toast.success(`Rule “${rule.title}” deleted.`);
      await mutate();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not delete the rule.");
    }
  }

  const budget = data?.budget_chars ?? 0;
  const alwaysChars = data?.always_chars ?? 0;
  const meterPct = budget ? Math.min(100, Math.round((alwaysChars / budget) * 100)) : 0;
  // Amber once "always" rules take most of the budget: little is then left for
  // table-scoped rules, which the server will start dropping.
  const meterTone = alwaysChars > budget ? "var(--danger)" : meterPct >= 75 ? "var(--warn)" : "var(--accent)";
  const tableOptions = data?.trigger_table_options ?? [];

  return (
    <div>
      {/* ── 1. Rules ───────────────────────────────────────────────────── */}
      <div className="card card-pad" style={{ marginBottom: 12 }}>
        <div className="row" style={{ alignItems: "center", gap: 10, marginBottom: 8, flexWrap: "wrap" }}>
          <Icon name="doc" size={16} style={{ color: "var(--text-faint)" }} />
          <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>Query rules</h3>
          <span className="faint" style={{ fontSize: 12 }}>
            Conventions every SQL prompt for <b>{schema}</b> should follow.
          </span>
          <button
            className="btn btn-primary btn-sm"
            style={{ marginLeft: "auto" }}
            onClick={() => setModal({ rule: null })}
            disabled={!canEdit}
            title={canEdit ? "Write a new rule" : "Requires annotation edit permission"}
          >
            <Icon name="plus" size={14} /> New rule
          </button>
        </div>

        {data && (
          <div style={{ margin: "6px 0 12px" }}>
            <div className="row" style={{ justifyContent: "space-between", fontSize: 12 }}>
              <span className="muted">Always-on rules use of the per-prompt budget</span>
              <span className="mono">
                {alwaysChars.toLocaleString()} / {budget.toLocaleString()} chars
              </span>
            </div>
            <div style={{ height: 6, borderRadius: 3, background: "var(--surface-2)", marginTop: 4 }}>
              <div style={{ width: `${meterPct}%`, height: "100%", borderRadius: 3, background: meterTone }} />
            </div>
            {alwaysChars > budget && (
              <div style={{ color: "var(--danger)", fontSize: 12, marginTop: 4 }}>
                Always-on rules exceed the budget — the lowest-priority ones will be dropped from every prompt.
              </div>
            )}
          </div>
        )}

        {isLoading && (
          <div className="faint" style={{ fontSize: 13 }}>
            <Spinner size={12} /> Loading rules…
          </div>
        )}
        {error && (
          <div style={{ color: "var(--danger)", fontSize: 13 }}>
            ⚠ Could not load query rules. {error instanceof Error ? error.message : ""}
          </div>
        )}
        {data && data.rules.length === 0 && (
          <p className="muted" style={{ margin: 0, fontSize: 13 }}>
            No rules for <b>{schema}</b>. SQL generation behaves exactly as before.
          </p>
        )}
        {data && data.rules.length > 0 && (
          <table className="tbl">
            <thead>
              <tr>
                <th>Title</th>
                <th>Applies</th>
                <th>Enabled</th>
                <th>Priority</th>
                <th>Chars</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {data.rules.map((r) => (
                <tr key={r.id} style={{ opacity: r.enabled ? 1 : 0.6 }}>
                  <td style={{ fontWeight: 600 }}>{r.title}</td>
                  <td>
                    {r.scope === "always" ? (
                      <span className="pill pill-amber">Always</span>
                    ) : (
                      <span className="pill" title={r.trigger_tables.join(", ")}>
                        Tables: {r.trigger_tables.slice(0, 3).join(", ")}
                        {r.trigger_tables.length > 3 ? ` +${r.trigger_tables.length - 3}` : ""}
                      </span>
                    )}
                    {/* Rule-required tables: added to the prompt when the rule applies. */}
                    {(r.required_tables ?? []).map((t) => (
                      <span key={t} className="pill" style={{ marginLeft: 4 }} title="Required table — added when this rule applies">
                        + <span className="mono">{t}</span>
                      </span>
                    ))}
                  </td>
                  <td>
                    <button
                      type="button"
                      className={"toggle" + (r.enabled ? " on" : "")}
                      role="switch"
                      aria-checked={r.enabled}
                      aria-label={`Enable rule ${r.title}`}
                      disabled={!canEdit}
                      onClick={() => handleToggle(r)}
                    >
                      <span className="toggle-knob" />
                    </button>
                  </td>
                  <td className="mono">{r.priority}</td>
                  <td className="mono">{r.chars}</td>
                  <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                    <button
                      className="btn btn-ghost btn-sm"
                      onClick={() => setModal({ rule: r })}
                      title={canEdit ? "Edit" : "View"}
                    >
                      <Icon name={canEdit ? "edit" : "doc"} size={14} />
                    </button>
                    <button
                      className="btn btn-ghost btn-sm"
                      onClick={() => setPendingDelete(r)}
                      disabled={!canEdit}
                      title="Delete this rule"
                    >
                      <Icon name="trash" size={14} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* ── 2. Preview (collapsed by default) ──────────────────────────── */}
      <PreviewPanel source={source} schema={schema} options={tableOptions} />

      {modal && (
        <QueryRuleModal
          // A different rule mounts a fresh instance, seeding the form once.
          key={modal.rule?.id ?? "new"}
          datasourceId={source.id}
          schema={schema}
          listUrl={listKey}
          rule={modal.rule}
          tableOptions={tableOptions}
          canEdit={canEdit}
          onClose={() => setModal(null)}
          onSaved={() => void mutate()}
        />
      )}

      {pendingDelete && (
        <ConfirmModal
          title="Delete rule"
          message={
            <>
              “{pendingDelete.title}” will no longer reach any SQL prompt. This cannot be undone — disable the rule
              instead if you may want it back.
            </>
          }
          confirmLabel="Delete rule"
          onConfirm={confirmDelete}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  );
}

/** Pick tables and see exactly which rules — and which text — would apply. */
function PreviewPanel({ source, schema, options }: { source: DatasourceRecord; schema: string; options: string[] }) {
  const [open, setOpen] = useState(false);
  const [tables, setTables] = useState<string[]>([]);
  const [result, setResult] = useState<QueryRulePreviewResult | null>(null);
  const [busy, setBusy] = useState(false);

  async function runPreview() {
    setBusy(true);
    try {
      const body: QueryRulePreviewPayload = { selected_tables: tables };
      setResult(await post<QueryRulePreviewResult, QueryRulePreviewPayload>(postPreviewQueryRules(source.id, schema), body));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Preview failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={`accordion${open ? " open" : ""}`}>
      <button type="button" className="accordion-head" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <Icon name="chevronR" size={14} className="chev" />
        <Icon name="search" size={15} style={{ color: "var(--text-faint)" }} />
        <span className="accordion-title">Preview what the SQL model receives</span>
        <span className="faint" style={{ fontSize: 12 }}>Pick the tables a question would select.</span>
      </button>
      {open && (
        <div className="accordion-body" style={{ paddingTop: 14 }}>
          <TablePicker options={options} selected={tables} onChange={setTables} label="Selected tables" />
          <div className="row" style={{ justifyContent: "flex-end", marginTop: 10 }}>
            <button className="btn btn-subtle btn-sm" onClick={runPreview} disabled={busy}>
              {busy ? <Spinner size={12} /> : <Icon name="sparkle" size={14} />} Preview
            </button>
          </div>
          {result && (
            <div style={{ marginTop: 10, fontSize: 12.5 }}>
              <div className="faint">
                {result.applied.length} rule(s) applied · {result.chars.toLocaleString()} chars (budget{" "}
                {result.budget_chars.toLocaleString()})
              </div>
              {result.rule_required_tables.length > 0 && (
                <div>
                  Tables added by the rules&apos; required tables:{" "}
                  <span className="mono">{result.rule_required_tables.join(", ")}</span>
                </div>
              )}
              {result.dropped.length > 0 && (
                <div style={{ color: "var(--warn)" }}>
                  Over budget, dropped: {result.dropped.map((d) => d.title).join(", ")}
                </div>
              )}
              {result.block ? (
                <pre
                  className="mono"
                  style={{ whiteSpace: "pre-wrap", background: "var(--surface-2)", padding: 10, borderRadius: 6, marginTop: 6, fontSize: 12 }}
                >
                  {result.block}
                </pre>
              ) : (
                <div className="muted" style={{ marginTop: 6 }}>No rule applies — the prompt is unchanged.</div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
