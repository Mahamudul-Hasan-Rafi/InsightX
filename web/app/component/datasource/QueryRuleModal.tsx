"use client";

/*
 * QueryRuleModal — create / edit one datasource query rule (see
 * QueryRulesTab.tsx for what rules are and why they exist).
 *
 * LAYOUT
 *   Left  — the rule itself: title, rule text, optional verified example SQL,
 *           and collapsible "writing a good rule" tips.
 *   Right — where it applies, in an inset panel: scope (segmented control),
 *           trigger tables, required tables, priority, enabled.
 *   Footer — how many characters the rule adds to a prompt, Cancel, Save.
 *
 * Built on the shared <Modal> shell (portal, scroll lock, Escape, focus trap,
 * "discard changes?" guard), so it cannot repeat the old inline-form or
 * off-screen-modal problems. Validation is shown next to the field it is
 * about; a server 422 (e.g. an unknown trigger table) appears as a banner
 * inside the dialog instead of a toast that disappears.
 */

import { useMemo, useState } from "react";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import Modal from "@/app/component/modal/Modal";
import { queryRuleUrl } from "@/config/url.config";
import type { QueryRule, QueryRulePayload, QueryRuleScope } from "@/lib/types/interface/features/queryRule.interface";
import { patch, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";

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

interface Props {
  datasourceId: string;
  schema: string;
  /** POST target for a new rule (the list URL). */
  listUrl: string;
  /** The rule being edited, or null to create one. */
  rule: QueryRule | null;
  /** The schema's annotated tables (trigger / required pickers). */
  tableOptions: string[];
  canEdit: boolean;
  onClose: () => void;
  onSaved: () => void;
  /** Pre-fill for a NEW rule (ignored when editing) — the feedback review
   *  queue seeds the rule text from a user's comment. */
  seed?: Partial<Pick<FormState, "title" | "rule_text" | "trigger_tables" | "scope">>;
  /** Called with the created rule, so a caller can link its id. */
  onCreated?: (rule: QueryRule) => void;
}

export default function QueryRuleModal({
  datasourceId,
  schema,
  listUrl,
  rule,
  tableOptions,
  canEdit,
  onClose,
  onSaved,
  seed,
  onCreated,
}: Props) {
  // Seeded once from the rule — the modal is keyed by rule id, so a different
  // rule mounts a fresh instance rather than an effect copying props in.
  const [initial] = useState<FormState>(() => (rule ? formFromRule(rule) : { ...EMPTY_FORM, ...seed }));
  const [form, setForm] = useState<FormState>(initial);
  const [saving, setSaving] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  // Show field errors only after the first save attempt, not while typing.
  const [attempted, setAttempted] = useState(false);
  const [showExample, setShowExample] = useState(Boolean(initial.example_sql));
  const [showTips, setShowTips] = useState(false);

  const dirty = JSON.stringify(form) !== JSON.stringify(initial);
  const set = (patchState: Partial<FormState>) => setForm((f) => ({ ...f, ...patchState }));

  const errors = {
    title: !form.title.trim() ? "Give the rule a short title." : "",
    rule_text: !form.rule_text.trim() ? "Write the convention the SQL model must follow." : "",
    trigger_tables:
      form.scope === "tables" && form.trigger_tables.length === 0
        ? "Pick at least one table, or make the rule apply always."
        : "",
  };
  const valid = !errors.title && !errors.rule_text && !errors.trigger_tables;

  // What the rule costs in a prompt — mirrors the server's rendering closely
  // enough to steer the author (title line + text + fenced example).
  const promptChars = form.title.trim().length + form.rule_text.trim().length +
    (form.example_sql.trim() ? form.example_sql.trim().length + 40 : 0) + 8;

  async function handleSave() {
    setAttempted(true);
    setServerError(null);
    if (!valid || !canEdit) return;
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
    setSaving(true);
    try {
      if (rule) {
        await patch<QueryRule, QueryRulePayload>(queryRuleUrl(datasourceId, rule.id, schema), payload);
        toast.success(`Rule “${payload.title}” saved.`);
      } else {
        const created = await post<QueryRule, QueryRulePayload>(listUrl, payload);
        toast.success(`Rule “${payload.title}” created.`);
        onCreated?.(created);
      }
      onSaved();
      onClose();
    } catch (err) {
      // 422 carries the server's reason, e.g. the unknown trigger table names.
      setServerError(err instanceof Error ? err.message : "Could not save the rule.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={rule ? "Edit rule" : "New rule"}
      icon="doc"
      subtitle={<>Applies to SQL prompts for schema <b className="mono">{schema}</b></>}
      size="lg"
      busy={saving}
      dirty={dirty}
      onClose={onClose}
      footer={
        <>
          <span className="foot-note">≈ {promptChars.toLocaleString()} characters added to each prompt it applies to</span>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleSave}
            disabled={saving || !canEdit || (attempted && !valid)}
          >
            {saving ? <Spinner size={13} /> : <Icon name="check" size={14} />}
            {saving ? " Saving…" : rule ? " Save rule" : " Create rule"}
          </button>
        </>
      }
    >
      <div
        // Ctrl/⌘+Enter saves from any field, like the annotation editor.
        onKeyDown={(e) => {
          if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
            e.preventDefault();
            void handleSave();
          }
        }}
      >
        {serverError && (
          <div className="inline-banner" role="alert">
            <Icon name="alert" size={15} />
            <span>{serverError}</span>
          </div>
        )}

        <div className="modal-grid">
          {/* ── Left: the rule itself ─────────────────────────────────── */}
          <div className="form-section">
            <div className="form-section-title">The rule</div>

            <div className="field">
              <div className="field-row">
                <label htmlFor="qr-title">Title</label>
                <Counter value={form.title.length} max={MAX_TITLE} />
              </div>
              <input
                id="qr-title"
                data-autofocus
                className="input"
                value={form.title}
                maxLength={MAX_TITLE}
                disabled={!canEdit}
                placeholder="e.g. Current employee"
                onChange={(e) => set({ title: e.target.value })}
              />
              {attempted && errors.title && <span className="field-error">{errors.title}</span>}
            </div>

            <div className="field">
              <div className="field-row">
                <label htmlFor="qr-text">Rule text</label>
                <Counter value={form.rule_text.length} max={MAX_TEXT} />
              </div>
              <textarea
                id="qr-text"
                className="input"
                rows={6}
                value={form.rule_text}
                maxLength={MAX_TEXT}
                disabled={!canEdit}
                placeholder="Count an employee as current only when EMP_MASTER.STATUS = 'A' AND EMP_MASTER.EXIT_DATE IS NULL."
                onChange={(e) => set({ rule_text: e.target.value })}
                style={{ resize: "vertical" }}
              />
              {attempted && errors.rule_text && <span className="field-error">{errors.rule_text}</span>}
            </div>

            {showExample ? (
              <div className="field">
                <div className="field-row">
                  <label htmlFor="qr-example">Example SQL <span className="field-hint">(optional, verified)</span></label>
                  <Counter value={form.example_sql.length} max={MAX_EXAMPLE} />
                </div>
                <textarea
                  id="qr-example"
                  className="input mono"
                  rows={5}
                  value={form.example_sql}
                  maxLength={MAX_EXAMPLE}
                  disabled={!canEdit}
                  onChange={(e) => set({ example_sql: e.target.value })}
                  style={{ resize: "vertical", fontSize: 12 }}
                />
                <span className="field-hint">Shown to the model as “adapt, don’t copy blindly”.</span>
              </div>
            ) : (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                style={{ alignSelf: "flex-start" }}
                onClick={() => setShowExample(true)}
                disabled={!canEdit}
              >
                <Icon name="plus" size={13} /> Add a verified example query
              </button>
            )}

            <div className="accordion" style={{ marginTop: 2 }}>
              <button
                type="button"
                className="accordion-head"
                aria-expanded={showTips}
                onClick={() => setShowTips((v) => !v)}
              >
                <Icon name="chevronR" size={13} className="chev" />
                <Icon name="info" size={14} style={{ color: "var(--text-faint)" }} />
                <span className="accordion-title" style={{ fontWeight: 500 }}>Writing a good rule</span>
              </button>
              {showTips && (
                <div className="accordion-body">
                  <ul className="field-hint" style={{ margin: "8px 0 0 18px", padding: 0, fontSize: 12, lineHeight: 1.7 }}>
                    <li>One convention per rule.</li>
                    <li>Imperative wording: “Count … only when …”, “Exclude …”.</li>
                    <li>Exact table names, column names and code values.</li>
                    <li>Name the columns of every table the rule mentions — that table’s definition may not be in the prompt.</li>
                    <li>Prefer “when tables are selected” over “always”: an always-on rule costs space in every prompt.</li>
                  </ul>
                </div>
              )}
            </div>
          </div>

          {/* ── Right: where it applies ───────────────────────────────── */}
          <div className="inset-panel">
            <div className="form-section-title">Where it applies</div>

            <div className="field">
              <label>Applies</label>
              <div className="seg" role="radiogroup" aria-label="Rule scope">
                <button
                  type="button"
                  role="radio"
                  aria-checked={form.scope === "tables"}
                  className={form.scope === "tables" ? "on" : ""}
                  disabled={!canEdit}
                  onClick={() => set({ scope: "tables" })}
                >
                  When tables are selected
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={form.scope === "always"}
                  className={form.scope === "always" ? "on" : ""}
                  disabled={!canEdit}
                  onClick={() => set({ scope: "always", trigger_tables: [] })}
                >
                  Always
                </button>
              </div>
              <span className="field-hint">
                {form.scope === "tables"
                  ? "Recommended — the rule reaches only prompts that select one of its tables."
                  : "Added to every prompt for this schema — use sparingly."}
              </span>
            </div>

            {form.scope === "tables" && (
              <div className="field">
                <TablePicker
                  label="Trigger tables"
                  options={tableOptions}
                  selected={form.trigger_tables}
                  onChange={(next) => set({ trigger_tables: next })}
                  disabled={!canEdit}
                />
                {attempted && errors.trigger_tables && <span className="field-error">{errors.trigger_tables}</span>}
              </div>
            )}

            {/* Rule-required tables (2026-10-18). A rule whose table is not in
                the prompt was followed in 1 of 15 measured cases: the prompt
                forbids unlisted tables. Appended only when the rule applies. */}
            <div className="field">
              <TablePicker
                label="Required tables"
                options={tableOptions}
                selected={form.required_tables}
                onChange={(next) => set({ required_tables: next })}
                disabled={!canEdit}
                action={
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={!canEdit}
                    onClick={() =>
                      set({
                        required_tables: suggestTables(
                          tableOptions,
                          `${form.rule_text}\n${form.example_sql}`,
                          form.required_tables,
                        ),
                      })
                    }
                    title="Pre-select the schema's tables named in the rule text and example SQL — confirm before saving"
                  >
                    <Icon name="sparkle" size={12} /> Suggest from text
                  </button>
                }
              />
              <span className="field-hint">
                Tables the rule’s conditions need (e.g. a holiday table for “working day”). Added only when this rule applies.
              </span>
            </div>

            <div className="row" style={{ gap: 14, alignItems: "flex-end", flexWrap: "wrap" }}>
              <div className="field" style={{ width: 110 }}>
                <label htmlFor="qr-priority">Priority</label>
                <input
                  id="qr-priority"
                  className="input"
                  type="number"
                  value={form.priority}
                  disabled={!canEdit}
                  onChange={(e) => set({ priority: e.target.value })}
                />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label>Enabled</label>
                <div className="row" style={{ gap: 8, alignItems: "center", minHeight: 38 }}>
                  <button
                    type="button"
                    className={"toggle" + (form.enabled ? " on" : "")}
                    role="switch"
                    aria-checked={form.enabled}
                    aria-label="Rule enabled"
                    disabled={!canEdit}
                    onClick={() => set({ enabled: !form.enabled })}
                  >
                    <span className="toggle-knob" />
                  </button>
                  <span className="field-hint">{form.enabled ? "Used by SQL generation" : "Kept, but not used"}</span>
                </div>
              </div>
            </div>
            <span className="field-hint" style={{ marginTop: -8 }}>Lower priority numbers render first and are dropped last.</span>
          </div>
        </div>
      </div>
    </Modal>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Pieces (TablePicker is also used by the tab's Preview panel)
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

/** Character counter beside a field label; amber within 10% of the limit. */
function Counter({ value, max }: { value: number; max: number }) {
  return (
    <span className={`field-count${value > max * 0.9 ? " near" : ""}`}>
      {value.toLocaleString()} / {max.toLocaleString()}
    </span>
  );
}

/** Searchable multi-select over the schema's annotated tables: chips + list. */
export function TablePicker({
  options,
  selected,
  onChange,
  label,
  disabled = false,
  action,
}: {
  options: string[];
  selected: string[];
  onChange: (next: string[]) => void;
  label: string;
  disabled?: boolean;
  /** Optional control shown at the right of the label row. */
  action?: React.ReactNode;
}) {
  const [filter, setFilter] = useState("");
  const shown = useMemo(() => {
    const f = filter.trim().toLowerCase();
    return f ? options.filter((o) => o.toLowerCase().includes(f)) : options;
  }, [options, filter]);

  function toggle(name: string) {
    if (disabled) return;
    onChange(selected.includes(name) ? selected.filter((s) => s !== name) : [...selected, name]);
  }

  return (
    <div className="field" style={{ gap: 6 }}>
      <div className="field-row" style={{ alignItems: "center" }}>
        <label>
          {label} <span className="field-count">{selected.length ? `· ${selected.length}` : ""}</span>
        </label>
        {action}
      </div>
      {selected.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          {selected.map((t) => (
            <span key={t} className="chip mono">
              {t}
              {!disabled && (
                <button type="button" className="chip-x" onClick={() => toggle(t)} aria-label={`Remove ${t}`}>
                  <Icon name="x" size={10} />
                </button>
              )}
            </span>
          ))}
        </div>
      )}
      <div style={{ border: "1px solid var(--border)", borderRadius: "var(--r-sm)", background: "var(--surface)", overflow: "hidden" }}>
        <div className="row" style={{ alignItems: "center", gap: 6, padding: "0 10px", borderBottom: "1px solid var(--border-soft)" }}>
          <Icon name="search" size={13} style={{ color: "var(--text-faint)" }} />
          <input
            value={filter}
            disabled={disabled || options.length === 0}
            placeholder={options.length ? "Filter tables…" : "No annotated tables in this schema yet"}
            onChange={(e) => setFilter(e.target.value)}
            style={{ flex: 1, border: "none", outline: "none", background: "transparent", font: "inherit", fontSize: 12.5, padding: "8px 0", color: "var(--text)" }}
          />
        </div>
        <div style={{ maxHeight: 150, overflowY: "auto", padding: 4 }}>
          {shown.map((t) => (
            <label
              key={t}
              className="row table-pick-row"
              style={{ gap: 8, alignItems: "center", padding: "5px 8px", borderRadius: 6, cursor: disabled ? "default" : "pointer", fontSize: 12.5 }}
            >
              <input type="checkbox" checked={selected.includes(t)} disabled={disabled} onChange={() => toggle(t)} />
              <span className="mono">{t}</span>
            </label>
          ))}
          {shown.length === 0 && options.length > 0 && <div className="field-hint" style={{ padding: 6 }}>No matching tables.</div>}
        </div>
      </div>
    </div>
  );
}
