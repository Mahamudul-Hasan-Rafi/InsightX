"use client";

/**
 * component/insight/SchemaExplorationCard.tsx
 * ─────────────────────────────────────────────
 * Renders the structured answer of a `@schema-exploration` chat turn
 * (SchemaExplorationResponse — see chat.interface.ts and the backend's
 * nl_query/schema_exploration/schemas.py): the summary, a "schema only"
 * indicator, collapsible table cards (columns with PK/FK/type/nullability,
 * PII badges, descriptions), the relationship list and the join paths.
 *
 * Deliberately NOT a markdown render: the backend already validated every
 * name here against the data dictionary and the caller's grants, and a typed
 * card can show that provenance (PII from the stored flag, declared vs
 * inferred relationships, confidence) in a way prose cannot.
 *
 * Styling reuses the chat's existing primitives — .insight-narrative,
 * .insight-card / .insight-card-head, .insight-table, .pill*, .col-key — and
 * the SqlBlock collapse pattern (.sql-head / .sql-chev). Colours are the
 * semantic tokens only (no literals; see CLAUDE.md's theme rule).
 *
 * Sample values: the contract carries `sample_values` but no annotation
 * table stores any today, so the "Sample values from data dictionary" block
 * renders only when a column actually has some — with the PII badge beside
 * it, as the brief requires.
 */

import { useState } from "react";
import Icon from "@/app/component/common/Icon";
import SchemaRelationshipDiagram from "@/app/component/insight/SchemaRelationshipDiagram";
import { renderInline, renderMarkdown } from "@/lib/utils/markdown.utils";
import type {
  SchemaColumn,
  SchemaExplorationResponse,
  SchemaTable,
} from "@/lib/types/interface/features/chat.interface";

const CONFIDENCE_PILL: Record<string, string> = {
  high: "pill-green",
  medium: "pill-amber",
  low: "pill-red",
};

/** The small "Schema only" marker — shown on the card AND in the composer while the token is typed. */
export function SchemaOnlyIndicator({ compact = false }: { compact?: boolean }) {
  return (
    <span
      className="pill pill-slate"
      title="Answered from the data dictionary. No query was run against the database."
      style={{ fontSize: compact ? 10.5 : 11.5 }}
    >
      <Icon name="lock" size={compact ? 10 : 11} />
      Schema only. Live data is not queried
    </span>
  );
}

function PiiBadge() {
  return (
    <span className="pill pill-red" style={{ fontSize: 10 }} title="Flagged as personal data in the data dictionary">
      <Icon name="shield" size={10} /> PII
    </span>
  );
}

/**
 * A stored data-quality flag (masked_constant / stale / deprecated) with its
 * coverage note. Amber, like the live-data note: it is a warning about the
 * object, not an error in the answer.
 */
function DataQualityNote({ text }: { text: string }) {
  return (
    <div style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 3 }}>
      <Icon name="info" size={11} /> {text}
    </div>
  );
}

function ColumnRow({ col }: { col: SchemaColumn }) {
  return (
    <tr>
      <td style={{ whiteSpace: "nowrap" }}>
        <span className="mono" style={{ fontSize: 12.5 }}>{col.column_name}</span>
        <span style={{ display: "inline-flex", gap: 4, marginLeft: 8, verticalAlign: "middle" }}>
          {col.is_primary_key && <span className="col-key pk">PK</span>}
          {col.is_foreign_key && <span className="col-key fk">FK</span>}
          {col.is_pii && <PiiBadge />}
          {col.sensitivity_tag && col.sensitivity_tag !== "public" && (
            <span className="pill" style={{ fontSize: 10 }} title="Sensitivity tier from the data dictionary">
              {col.sensitivity_tag}
            </span>
          )}
        </span>
      </td>
      <td className="mono" style={{ fontSize: 12, color: "var(--text-muted)", whiteSpace: "nowrap" }}>
        {col.data_type ?? "—"}
        {col.nullable === false && (
          <span style={{ marginLeft: 6, fontSize: 10.5, color: "var(--text-faint)" }}>NOT NULL</span>
        )}
      </td>
      <td style={{ fontWeight: 400, color: "var(--text-muted)", fontSize: 12.5 }}>
        {col.description ?? <span style={{ color: "var(--text-faint)" }}>No description</span>}
        {/* Curated metadata from the data dictionary: business names and unit. */}
        {((col.synonyms?.length ?? 0) > 0 || col.unit) && (
          <div style={{ fontSize: 11.5, color: "var(--text-faint)", marginTop: 2 }}>
            {col.unit && <span>Unit: {col.unit}</span>}
            {col.unit && (col.synonyms?.length ?? 0) > 0 && <span> · </span>}
            {(col.synonyms?.length ?? 0) > 0 && <span>Also called: {col.synonyms!.join(", ")}</span>}
          </div>
        )}
        {col.data_quality && <DataQualityNote text={col.data_quality} />}
        {col.why_relevant && (
          <div style={{ fontSize: 11.5, color: "var(--accent-text)", marginTop: 2 }}>{renderInline(col.why_relevant)}</div>
        )}
        {col.sample_values.length > 0 && (
          <div style={{ marginTop: 4, fontSize: 11.5, color: "var(--text-faint)", display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
            <span>Sample values from data dictionary:</span>
            <span className="mono">{col.sample_values.join(", ")}</span>
            {col.is_pii && <PiiBadge />}
          </div>
        )}
      </td>
    </tr>
  );
}

function TableCard({ table, defaultOpen }: { table: SchemaTable; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="sqlblock">
      <button className="sql-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <Icon name="table" size={15} />
        <span className="mono" style={{ color: "var(--text)" }}>{table.table_name}</span>
        <span className={"pill " + (table.relevance === "primary" ? "pill-blue" : "pill-slate")} style={{ fontSize: 10.5 }}>
          {table.relevance}
        </span>
        {table.pii_column_count > 0 && (
          <span className="pill pill-red" style={{ fontSize: 10.5 }}>
            <Icon name="shield" size={10} />
            {table.pii_column_count} PII {table.pii_column_count === 1 ? "column" : "columns"}
          </span>
        )}
        {table.data_quality && (
          <span className="pill pill-amber" style={{ fontSize: 10.5 }} title={table.data_quality}>
            <Icon name="info" size={10} /> data quality
          </span>
        )}
        <span style={{ fontWeight: 500, color: "var(--text-faint)", fontSize: 12 }}>
          {table.columns.length} {table.columns.length === 1 ? "column" : "columns"}
        </span>
        <span className="sql-spacer" />
        <Icon name="chevronD" size={15} className={"sql-chev" + (open ? " r" : "")} />
      </button>
      {open && (
        <div style={{ borderTop: "1px solid var(--border-soft)" }}>
          {table.purpose && (
            <div style={{ padding: "10px 16px 0", fontSize: 13, color: "var(--text-muted)" }}>{renderInline(table.purpose)}</div>
          )}
          {/* Stored table metadata: role (e.g. a declared lookup table), grain, business names. */}
          {(table.role || table.grain || (table.synonyms?.length ?? 0) > 0) && (
            <div style={{ padding: "6px 16px 0", fontSize: 12, color: "var(--text-faint)", display: "flex", gap: 12, flexWrap: "wrap" }}>
              {table.role && <span>Role: {table.role}</span>}
              {table.grain && <span>Grain: {table.grain}</span>}
              {(table.synonyms?.length ?? 0) > 0 && <span>Also called: {table.synonyms!.join(", ")}</span>}
            </div>
          )}
          {table.data_quality && (
            <div style={{ padding: "4px 16px 0" }}>
              <DataQualityNote text={table.data_quality} />
            </div>
          )}
          {table.columns.length > 0 ? (
            <div className="insight-table">
              <table>
                <thead>
                  <tr>
                    <th>Column</th>
                    <th>Type</th>
                    <th>Description</th>
                  </tr>
                </thead>
                <tbody>
                  {table.columns.map((c) => (
                    <ColumnRow key={c.column_name} col={c} />
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div style={{ padding: "10px 16px 14px", fontSize: 12.5, color: "var(--text-faint)" }}>
              No specific columns were singled out for this question.
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default function SchemaExplorationCard({ data }: { data: SchemaExplorationResponse }) {
  const hasTables = data.tables.length > 0;
  return (
    <div className="insight-body fade-up">
      <div className="insight-narrative">
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 10 }}>
          <SchemaOnlyIndicator />
          <span className={"pill " + (CONFIDENCE_PILL[data.confidence] ?? "pill-slate")} style={{ fontSize: 11 }}>
            {data.confidence} confidence
          </span>
        </div>
        {renderMarkdown(data.summary)}
        {data.live_data_note && (
          <div
            style={{
              marginTop: 10, padding: "8px 12px", borderRadius: 8, fontSize: 12.5,
              background: "var(--warn-soft)", color: "var(--warn)",
            }}
          >
            <Icon name="info" size={12} /> {data.live_data_note}
          </div>
        )}
        {!hasTables && data.candidate_tables.length > 0 && (
          <div style={{ marginTop: 10, fontSize: 12.5, color: "var(--text-muted)" }}>
            Closest accessible tables:{" "}
            {data.candidate_tables.map((t) => (
              <span key={t} className="pill mono" style={{ marginRight: 4, fontSize: 11 }}>{t}</span>
            ))}
          </div>
        )}
      </div>

      {hasTables && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {data.tables.map((t, i) => (
            <TableCard key={t.table_name} table={t} defaultOpen={i === 0 || t.relevance === "primary"} />
          ))}
        </div>
      )}

      {data.relationships.length > 0 && (
        <div className="insight-card">
          <div className="insight-card-head">
            <Icon name="flow" size={15} />
            Relationships
          </div>
          <div className="insight-table">
            <table>
              <thead>
                <tr>
                  <th>From</th>
                  <th>To</th>
                  <th>Cardinality</th>
                  <th>Source</th>
                </tr>
              </thead>
              <tbody>
                {data.relationships.map((r, i) => (
                  <tr key={`${r.from_table}.${r.from_column}-${r.to_table}.${r.to_column}-${i}`}>
                    <td className="mono" style={{ fontSize: 12.5 }}>{r.from_table}.{r.from_column}</td>
                    <td className="mono" style={{ fontSize: 12.5, fontWeight: 400 }}>{r.to_table}.{r.to_column}</td>
                    <td style={{ fontWeight: 400, fontSize: 12.5, color: r.relationship_type === "unknown" ? "var(--text-faint)" : "var(--text-muted)" }}>
                      {r.relationship_type}
                    </td>
                    <td style={{ fontWeight: 400 }}>
                      {/* Inferred edges are visually distinct: they came from
                          data-overlap discovery plus review, not a foreign key. */}
                      <span className={"pill " + (r.source === "inferred" ? "pill-amber" : "pill-green")} style={{ fontSize: 10.5 }}>
                        {r.source}
                      </span>
                      {r.explanation && (
                        <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 3 }}>{renderInline(r.explanation)}</div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* The same relationships as a picture, directly under the table. */}
      {data.relationships.length > 0 && (
        <SchemaRelationshipDiagram tables={data.tables} relationships={data.relationships} />
      )}

      {data.join_paths.length > 0 && (
        <div className="insight-card">
          <div className="insight-card-head">
            <Icon name="link" size={15} />
            Join paths
          </div>
          <div style={{ padding: "10px 16px", display: "flex", flexDirection: "column", gap: 8 }}>
            {data.join_paths.map((p, i) => (
              <div key={i}>
                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 4 }}>
                  {p.path.map((t, j) => (
                    <span key={`${t}-${j}`} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <span className="pill mono" style={{ fontSize: 11 }}>{t}</span>
                      {j < p.path.length - 1 && <Icon name="chevronR" size={12} />}
                    </span>
                  ))}
                </div>
                {/* What the join gives you, in plain words — the first thing
                    a developer new to the schema needs. */}
                {p.description && (
                  <div style={{ fontSize: 12.5, color: "var(--text-muted)", marginTop: 4 }}>{renderInline(p.description)}</div>
                )}
                {/* How: the join condition of each hop, from table_relationships. */}
                {p.via && p.via.length > 0 && (
                  <div className="mono" style={{ fontSize: 11, color: "var(--text-faint)", marginTop: 2, overflowWrap: "anywhere" }}>
                    {p.via.join("  ·  ")}
                  </div>
                )}
                {/* A table pair can be related in several ways; the reader
                    picks by meaning. */}
                {p.alternatives && p.alternatives.length > 0 && (
                  <div style={{ fontSize: 11, color: "var(--text-faint)", marginTop: 2, overflowWrap: "anywhere" }}>
                    Or, depending on what you need:{" "}
                    <span className="mono">{p.alternatives.join("  ·  ")}</span>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {data.caveats.length > 0 && (
        <div style={{ fontSize: 12, color: "var(--text-faint)", display: "flex", flexDirection: "column", gap: 3 }}>
          {data.caveats.map((c, i) => (
            <div key={i}>
              <Icon name="info" size={11} /> {renderInline(c)}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
