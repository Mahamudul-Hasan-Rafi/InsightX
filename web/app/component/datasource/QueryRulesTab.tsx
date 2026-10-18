"use client";

/*
 * Query Rules — datasource-level conventions for NL-to-SQL. Peer tab of
 * Tables / Schema Discovery / Schema Drift / Code Domains inside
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
 *   Never by similarity, and a rule only ADDS TEXT: it never adds tables to
 *   the context and never rewrites SQL.
 *
 * THREE SECTIONS
 *   1. Rules list + budget meter (enabled "always" rules are spent on every
 *      prompt; the server keeps whole rules only, lowest priority first).
 *   2. Create / edit form, with short guidance on writing a good rule.
 *   3. Preview — pick tables, see exactly what the SQL model would receive.
 *
 * Write controls are disabled without feat:annotation:edit, mirroring the
 * annotation editor (the backend enforces the same role).
 */

import { useMemo, useState } from "react";
import useSWR from "swr";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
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
  QueryRuleScope,
} from "@/lib/types/interface/features/queryRule.interface";

interface Props {
  source: DatasourceRecord;
  schema: string;
  /** feat:annotation:edit — without it every write control is disabled. */
  canEdit: boolean;
}

/** Same limits the backend validator and the CHECK constraints enforce. */
const MAX_TITLE = 120;
const MAX_TEXT = 2000;
const MAX_EXAMPLE = 4000;

interface FormState {
  title: string;
  rule_text: string;
  example_sql: string;
  scope: QueryRuleScope;
  trigger_tables: string[];
  /** Tables the rule's conditions need — added to the prompt only when the
   *  rule applies (2026-10-18). */
  required_tables: string[];
  enabled: boolean;
  priority: string;
}

const EMPTY_FORM: FormState = {
  title: "",
  rule_text: "",
  example_sql: "",
  // "tables" is the recommended default: a rule that only reaches the prompts
  // that need it costs nothing elsewhere.
  scope: "tables",
  trigger_tables: [],
  required_tables: [],
  enabled: true,
  priority: "100",
};

function formFromRule(rule: QueryRule): FormState {
  return {
    title: rule.title,
    rule_text: rule.rule_text,
    example_sql: rule.example_sql ?? "",
    scope: rule.scope,
    trigger_tables: rule.trigger_tables,
    required_tables: rule.required_tables ?? [],
    enabled: rule.enabled,
    priority: String(rule.priority),
  };
}

export default function QueryRulesTab({ source, schema, canEdit }: Props) {
  const listKey = getQueryRules(source.id, schema);
  const { data, isLoading, error, mutate } = useSWR<QueryRuleListResult>(listKey, get);

  // null = form closed; "new" = creating; otherwise the id being edited.
  const [editing, setEditing] = useState<string | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);

  function openCreate() {
    setForm(EMPTY_FORM);
    setEditing("new");
  }

  function openEdit(rule: QueryRule) {
    // Seeded on click rather than by an effect copying props into state.
    setForm(formFromRule(rule));
    setEditing(rule.id);
  }

  async function handleSave() {
    const priority = Number.parseInt(form.priority, 10);
    const payload: QueryRulePayload = {
      title: form.title.trim(),
      rule_text: form.rule_text.trim(),
      example_sql: form.example_sql.trim() || null,
      scope: form.scope,
      trigger_tables: form.scope === "tables" ? form.trigger_tables : null,
      required_tables: form.required_tables.length ? form.required_tables : null,
      enabled: form.enabled,
      priority: Number.isFinite(priority) ? priority : 100,
    };
    if (!payload.title || !payload.rule_text) {
      toast.error("A rule needs a title and rule text.");
      return;
    }
    if (payload.scope === "tables" && !payload.trigger_tables?.length) {
      toast.error("Pick at least one trigger table, or make the rule apply always.");
      return;
    }
    setSaving(true);
    try {
      if (editing === "new") {
        await post<QueryRule, QueryRulePayload>(listKey, payload);
        toast.success(`Rule “${payload.title}” created.`);
      } else if (editing) {
        await patch<QueryRule, QueryRulePayload>(queryRuleUrl(source.id, editing, schema), payload);
        toast.success(`Rule “${payload.title}” saved.`);
      }
      setEditing(null);
      await mutate();
    } catch (err) {
      // 422 carries the server's reason, e.g. the unknown trigger table names.
      toast.error(err instanceof Error ? err.message : "Could not save the rule.");
    } finally {
      setSaving(false);
    }
  }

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

  async function handleDelete(rule: QueryRule) {
    try {
      await del(queryRuleUrl(source.id, rule.id, schema));
      toast.success(`Rule “${rule.title}” deleted.`);
      if (editing === rule.id) setEditing(null);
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

  return (
    <div>
      {/* ── 1. Rules ───────────────────────────────────────────────────── */}
      <div className="card card-pad" style={{ marginBottom: 16 }}>
        <div className="row" style={{ alignItems: "center", gap: 10, marginBottom: 8, flexWrap: "wrap" }}>
          <Icon name="doc" size={16} style={{ color: "var(--text-faint)" }} />
          <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>Query rules</h3>
          <span className="faint" style={{ fontSize: 12 }}>
            Conventions every SQL prompt for <b>{schema}</b> should follow. Added as guidance text — never tables.
          </span>
          <button
            className="btn btn-primary btn-sm"
            style={{ marginLeft: "auto" }}
            onClick={openCreate}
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
        {data && data.rules.length === 0 && editing === null && (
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
                    <input
                      type="checkbox"
                      checked={r.enabled}
                      disabled={!canEdit}
                      onChange={() => handleToggle(r)}
                      aria-label={`Enable rule ${r.title}`}
                    />
                  </td>
                  <td className="mono">{r.priority}</td>
                  <td className="mono">{r.chars}</td>
                  <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                    <button className="btn btn-ghost btn-sm" onClick={() => openEdit(r)} disabled={!canEdit} title="Edit">
                      <Icon name="edit" size={14} />
                    </button>
                    <button
                      className="btn btn-ghost btn-sm"
                      onClick={() => handleDelete(r)}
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

      {/* ── 2. Create / edit ───────────────────────────────────────────── */}
      {editing !== null && (
        <div className="card card-pad" style={{ marginBottom: 16 }}>
          <h3 style={{ margin: "0 0 10px", fontSize: 14, fontWeight: 600 }}>
            {editing === "new" ? "New rule" : "Edit rule"}
          </h3>
          <RuleHelp />

          <label style={{ fontSize: 12, display: "block", marginTop: 12 }}>
            <span className="muted">Title</span>
            <input
              className="input"
              value={form.title}
              maxLength={MAX_TITLE}
              placeholder="Current employee"
              onChange={(e) => setForm({ ...form, title: e.target.value })}
              style={{ width: "100%", marginTop: 4 }}
            />
            <Counter value={form.title.length} max={MAX_TITLE} />
          </label>

          <div style={{ fontSize: 12, marginTop: 10 }}>
            <span className="muted">Applies</span>
            <div className="row" style={{ gap: 16, marginTop: 4 }}>
              <label className="row" style={{ gap: 6, alignItems: "center" }}>
                <input
                  type="radio"
                  name="rule-scope"
                  checked={form.scope === "tables"}
                  onChange={() => setForm({ ...form, scope: "tables" })}
                />
                When any of these tables is selected (recommended)
              </label>
              <label className="row" style={{ gap: 6, alignItems: "center" }}>
                <input
                  type="radio"
                  name="rule-scope"
                  checked={form.scope === "always"}
                  onChange={() => setForm({ ...form, scope: "always", trigger_tables: [] })}
                />
                Always
              </label>
            </div>
          </div>

          {form.scope === "tables" && (
            <div style={{ marginTop: 10 }}>
              <TablePicker
                options={data?.trigger_table_options ?? []}
                selected={form.trigger_tables}
                onChange={(next) => setForm({ ...form, trigger_tables: next })}
                label="Trigger tables"
              />
            </div>
          )}

          {/* Rule-required tables (2026-10-18). A rule whose table is not in the
              prompt was followed in 1 of 15 measured cases: the prompt forbids
              unlisted tables. These are appended only when the rule applies. */}
          <div style={{ marginTop: 10 }}>
            <TablePicker
              options={data?.trigger_table_options ?? []}
              selected={form.required_tables}
              onChange={(next) => setForm({ ...form, required_tables: next })}
              label="Required tables"
            />
            <div className="row" style={{ gap: 8, alignItems: "center", marginTop: 4 }}>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() =>
                  setForm({
                    ...form,
                    required_tables: suggestTables(
                      data?.trigger_table_options ?? [],
                      `${form.rule_text}\n${form.example_sql}`,
                      form.required_tables,
                    ),
                  })
                }
                title="Pre-select the schema's tables named in the rule text and example SQL — confirm before saving"
              >
                <Icon name="sparkle" size={12} /> Suggest from text
              </button>
              <span className="faint" style={{ fontSize: 11.5 }}>
                Tables the rule&apos;s conditions need (for example a holiday table for &apos;working day&apos;).
                They are added to the prompt only when this rule applies. Leave empty for rules that apply
                always, or every question will carry these tables.
              </span>
            </div>
          </div>

          <label style={{ fontSize: 12, display: "block", marginTop: 10 }}>
            <span className="muted">Rule text</span>
            <textarea
              className="input"
              value={form.rule_text}
              maxLength={MAX_TEXT}
              rows={5}
              placeholder="Count an employee as current only when EMP_MASTER.STATUS = 'A' AND EMP_MASTER.EXIT_DATE IS NULL."
              onChange={(e) => setForm({ ...form, rule_text: e.target.value })}
              style={{ width: "100%", marginTop: 4, resize: "vertical" }}
            />
            <Counter value={form.rule_text.length} max={MAX_TEXT} />
          </label>

          <label style={{ fontSize: 12, display: "block", marginTop: 10 }}>
            <span className="muted">Example SQL (optional, verified) — shown as “adapt, don’t copy blindly”</span>
            <textarea
              className="input mono"
              value={form.example_sql}
              maxLength={MAX_EXAMPLE}
              rows={4}
              onChange={(e) => setForm({ ...form, example_sql: e.target.value })}
              style={{ width: "100%", marginTop: 4, resize: "vertical", fontSize: 12 }}
            />
            <Counter value={form.example_sql.length} max={MAX_EXAMPLE} />
          </label>

          <div className="row" style={{ gap: 16, marginTop: 10, alignItems: "center" }}>
            <label style={{ fontSize: 12 }}>
              <span className="muted">Priority (lower first)</span>
              <input
                className="input"
                type="number"
                value={form.priority}
                onChange={(e) => setForm({ ...form, priority: e.target.value })}
                style={{ width: 100, marginLeft: 8 }}
              />
            </label>
            <label className="row" style={{ gap: 6, alignItems: "center", fontSize: 12 }}>
              <input
                type="checkbox"
                checked={form.enabled}
                onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
              />
              Enabled
            </label>
          </div>

          <div className="row" style={{ gap: 8, marginTop: 14, justifyContent: "flex-end" }}>
            <button className="btn btn-ghost btn-sm" onClick={() => setEditing(null)}>
              Cancel
            </button>
            <button className="btn btn-primary btn-sm" onClick={handleSave} disabled={saving || !canEdit}>
              {saving ? "Saving…" : "Save rule"}
            </button>
          </div>
        </div>
      )}

      {/* ── 3. Preview ─────────────────────────────────────────────────── */}
      <PreviewPanel source={source} schema={schema} options={data?.trigger_table_options ?? []} />
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Pieces
// ─────────────────────────────────────────────────────────────────────────────

/**
 * "Suggest from text": the schema's table names that appear as WHOLE WORDS
 * (case-insensitive) in the rule text and example SQL, merged with what is
 * already selected. Client-side only; it pre-selects for the curator to
 * confirm and never saves on its own.
 */
function suggestTables(options: string[], text: string, current: string[]): string[] {
  const found = options.filter((name) => {
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp(`(^|[^A-Za-z0-9_$#])${escaped}($|[^A-Za-z0-9_$#])`, "i").test(text);
  });
  return [...current, ...found.filter((t) => !current.includes(t))];
}

/** Character counter under a field; amber within 10% of the limit. */
function Counter({ value, max }: { value: number; max: number }) {
  const near = value > max * 0.9;
  return (
    <span className="faint" style={{ fontSize: 11, color: near ? "var(--warn)" : undefined }}>
      {value.toLocaleString()} / {max.toLocaleString()}
    </span>
  );
}

/** Short guidance — what makes a rule the model can actually apply. */
function RuleHelp() {
  return (
    <div className="faint" style={{ fontSize: 12, lineHeight: 1.6, background: "var(--surface-2)", padding: "8px 12px", borderRadius: 6 }}>
      <b>Writing a good rule</b>
      <ul style={{ margin: "4px 0 0 18px", padding: 0 }}>
        <li>One convention per rule.</li>
        <li>Imperative wording: “Count … only when …”, “Exclude …”.</li>
        <li>Exact table names, column names and code values.</li>
        <li>
          Name the columns of every table the rule mentions — that table’s definition may not be in the prompt.
        </li>
        <li>Prefer “when these tables are selected” over “always”: an always-on rule costs space in every prompt.</li>
      </ul>
    </div>
  );
}

/** Searchable multi-select over the schema's annotated tables. */
function TablePicker({
  options,
  selected,
  onChange,
  label,
}: {
  options: string[];
  selected: string[];
  onChange: (next: string[]) => void;
  label: string;
}) {
  const [filter, setFilter] = useState("");
  const shown = useMemo(() => {
    const f = filter.trim().toLowerCase();
    return f ? options.filter((o) => o.toLowerCase().includes(f)) : options;
  }, [options, filter]);

  function toggle(name: string) {
    onChange(selected.includes(name) ? selected.filter((s) => s !== name) : [...selected, name]);
  }

  return (
    <div style={{ fontSize: 12 }}>
      <span className="muted">{label}</span>
      <div style={{ margin: "4px 0", display: "flex", flexWrap: "wrap", gap: 4 }}>
        {selected.length === 0 && <span className="faint">None selected.</span>}
        {selected.map((t) => (
          <span key={t} className="pill" style={{ cursor: "pointer" }} onClick={() => toggle(t)} title="Remove">
            <span className="mono">{t}</span> <Icon name="x" size={10} />
          </span>
        ))}
      </div>
      <input
        className="input"
        placeholder={options.length ? "Filter tables…" : "No annotated tables in this schema yet"}
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
        style={{ width: "100%", padding: "6px 10px" }}
      />
      <div style={{ maxHeight: 160, overflowY: "auto", border: "1px solid var(--border)", borderRadius: 6, marginTop: 4, padding: 4 }}>
        {shown.map((t) => (
          <label key={t} className="row" style={{ gap: 6, alignItems: "center", padding: "2px 4px" }}>
            <input type="checkbox" checked={selected.includes(t)} onChange={() => toggle(t)} />
            <span className="mono">{t}</span>
          </label>
        ))}
        {shown.length === 0 && <div className="faint" style={{ padding: 4 }}>No matching tables.</div>}
      </div>
    </div>
  );
}

/** Pick tables and see exactly which rules — and which text — would apply. */
function PreviewPanel({ source, schema, options }: { source: DatasourceRecord; schema: string; options: string[] }) {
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
    <div className="card card-pad">
      <div className="row" style={{ alignItems: "center", gap: 10, marginBottom: 8 }}>
        <Icon name="search" size={16} style={{ color: "var(--text-faint)" }} />
        <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>Preview</h3>
        <span className="faint" style={{ fontSize: 12 }}>
          Choose the tables a question would select to see the exact block the SQL model receives.
        </span>
      </div>
      <TablePicker options={options} selected={tables} onChange={setTables} label="Selected tables" />
      <div className="row" style={{ justifyContent: "flex-end", marginTop: 8 }}>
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
  );
}
