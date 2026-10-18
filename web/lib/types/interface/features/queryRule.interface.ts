/**
 * Datasource query rules — mirrors api/app/modules/query_rules/schemas.py.
 *
 * A rule is a short convention the data team writes for one datasource +
 * schema ("a current employee is …"). It applies ALWAYS, or when ANY of its
 * trigger tables is selected for a question — never by similarity — and it
 * only adds guidance text to the SQL prompt: no tables, no SQL rewriting.
 */

export type QueryRuleScope = "always" | "tables";

export interface QueryRule {
  id: string;
  datasource_id: string;
  schema_name: string;
  title: string;
  rule_text: string;
  example_sql: string | null;
  scope: QueryRuleScope;
  /** Canonical-cased table names; empty for scope "always". */
  trigger_tables: string[];
  /** Tables this rule's conditions need (e.g. a holiday table for "working
   *  day"). Added to the prompt only when the rule applies (capped,
   *  permission-filtered). Empty when none. */
  required_tables: string[];
  enabled: boolean;
  /** Lower renders first and is kept first under the character budget. */
  priority: number;
  /** Rendered length — what this rule costs against the budget. */
  chars: number;
  created_by: string | null;
  updated_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface QueryRuleListResult {
  rules: QueryRule[];
  /** Server setting query_rules_max_chars — the per-prompt budget. */
  budget_chars: number;
  /** Characters of enabled "always" rules, spent on every prompt. */
  always_chars: number;
  /** The only table names the server accepts as triggers (the schema's
   *  annotated, non-stale tables). */
  trigger_table_options: string[];
}

/** Create body. Update (PATCH) sends any subset of these fields. */
export interface QueryRulePayload {
  title: string;
  rule_text: string;
  example_sql: string | null;
  scope: QueryRuleScope;
  trigger_tables: string[] | null;
  required_tables: string[] | null;
  enabled: boolean;
  priority: number;
}

export interface QueryRulePreviewPayload {
  question?: string | null;
  selected_tables: string[];
}

export interface AppliedQueryRule {
  id: string;
  title: string;
  required_tables?: string[];
}

export interface QueryRulePreviewResult {
  applied: AppliedQueryRule[];
  dropped: AppliedQueryRule[];
  /** The exact block the SQL prompt (and the critic) would receive. */
  block: string;
  chars: number;
  budget_chars: number;
  /** Tables the applied rules' required_tables would add (curated list —
   *  the preview does no permission filtering). */
  rule_required_tables: string[];
}
