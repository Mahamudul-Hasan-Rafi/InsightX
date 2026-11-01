"use client";

/**
 * component/insight/SchemaRelationshipDiagram.tsx
 * ────────────────────────────────────────────────
 * ERD-style picture of the relationships in a `@schema-exploration` answer,
 * shown UNDER the relationships table (the table stays the precise, accessible
 * record; this is the overview).
 *
 *   - one box per table: header = table name, rows = the columns it joins on
 *     (always shown, shaded) and then up to a few more from the answer, with
 *     PK / FK / PII marks taken from the validated answer only
 *   - one line per relationship, from the exact column row to the exact
 *     column row, with crow's-foot ends (bar = one, prongs = many, nothing =
 *     unknown); inferred relationships are dashed, in the warning tone used for
 *     the "inferred" pill in the table above
 *   - hover or focus a table to trace its joins; hover a line for its detail
 *
 * Plain SVG, no library (layout in lib/utils/erd-layout.utils.ts). Colours are
 * semantic tokens only, per the theme rule in CLAUDE.md.
 */

import { useMemo, useState } from "react";
import Icon from "@/app/component/common/Icon";
import { ERD, endMarkerPath, layoutErd, type ErdColumn, type ErdNode } from "@/lib/utils/erd-layout.utils";
import type { SchemaRelationship, SchemaTable } from "@/lib/types/interface/features/chat.interface";

// Approximate monospace advance at the font sizes used below — enough to
// truncate names so they never run into the type column.
const NAME_CHAR_W = 6.7;
const TYPE_CHAR_W = 6.1;
const NAME_X = 34;

const clip = (s: string, max: number) => (s.length <= max ? s : s.slice(0, Math.max(1, max - 1)) + "…");

type Active = { kind: "node" | "edge"; id: string } | null;

function ColumnRow({ col, index }: { col: ErdColumn; index: number }) {
  const y = ERD.headerHeight + index * ERD.rowHeight;
  const cy = y + ERD.rowHeight / 2;
  // 14 characters fits common Oracle/Postgres types whole ("VARCHAR2(120)",
  // "NUMBER(18,2)", "TIMESTAMP(6)"); the name gets whatever room is left.
  const type = col.dataType ? clip(col.dataType, 14) : "";
  const rightWidth = (type.length + (col.isPii ? 4 : 0)) * TYPE_CHAR_W;
  const nameMax = Math.floor((ERD.boxWidth - NAME_X - 10 - rightWidth - 6) / NAME_CHAR_W);
  return (
    <g>
      <title>
        {`${col.name}${col.dataType ? ` : ${col.dataType}` : ""}${col.isPk ? " · primary key" : ""}${
          col.isFk ? " · foreign key" : ""
        }${col.isPii ? " · PII" : ""}`}
      </title>
      {/* Joined columns are shaded — they are where the lines attach. */}
      {col.linked && (
        <rect x={1} y={y} width={ERD.boxWidth - 2} height={ERD.rowHeight} style={{ fill: "var(--surface-2)" }} />
      )}
      {(col.isPk || col.isFk) && (
        <text
          x={9}
          y={cy}
          dominantBaseline="central"
          style={{
            fontSize: 9.5,
            fontWeight: 800,
            fontFamily: "var(--mono)",
            fill: col.isPk ? "var(--warn)" : "var(--accent-text)",
          }}
        >
          {col.isPk ? "PK" : "FK"}
        </text>
      )}
      <text
        x={NAME_X}
        y={cy}
        dominantBaseline="central"
        style={{ fontSize: 11, fontFamily: "var(--mono)", fill: "var(--text)", fontWeight: col.linked ? 600 : 400 }}
      >
        {clip(col.name, Math.max(6, nameMax))}
      </text>
      <text
        x={ERD.boxWidth - 9}
        y={cy}
        dominantBaseline="central"
        textAnchor="end"
        style={{ fontSize: 10.5, fontFamily: "var(--mono)", fill: "var(--text-faint)" }}
      >
        {col.isPii && <tspan style={{ fill: "var(--danger)", fontWeight: 700 }}>PII </tspan>}
        <tspan>{type}</tspan>
      </text>
    </g>
  );
}

function TableBox({
  node,
  dimmed,
  highlighted,
  onActivate,
  onDeactivate,
}: {
  node: ErdNode;
  dimmed: boolean;
  highlighted: boolean;
  onActivate: () => void;
  onDeactivate: () => void;
}) {
  const W = ERD.boxWidth;
  const H = node.height;
  const r = 8;
  const headerFill = node.kind === "primary" ? "var(--accent-soft)" : "var(--surface-2)";
  const headerText = node.kind === "primary" ? "var(--accent-text)" : "var(--text)";
  // Only the two kinds that need saying are labelled: "primary" (what the
  // question is about) and "related" (not part of the answer at all). A plain
  // header means "supporting", which leaves long table names their room.
  const subtitle = node.kind === "primary" ? "primary" : node.kind === "related" ? "related" : "";
  const nameMax = Math.floor((W - 10 - 9 - (subtitle ? subtitle.length * 6.6 + 8 : 0)) / 7.4);
  return (
    <g
      transform={`translate(${node.x} ${node.y})`}
      style={{ opacity: dimmed ? 0.3 : 1, transition: "opacity .15s", cursor: "default", outline: "none" }}
      onMouseEnter={onActivate}
      onMouseLeave={onDeactivate}
      onFocus={onActivate}
      onBlur={onDeactivate}
      tabIndex={0}
      aria-label={`Table ${node.name} (${node.kind}), ${node.columns.length + node.hiddenColumns} columns`}
    >
      <rect
        x={0}
        y={0}
        width={W}
        height={H}
        rx={r}
        style={{
          fill: "var(--surface)",
          stroke: highlighted ? "var(--accent)" : "var(--border-strong)",
          strokeWidth: highlighted ? 1.5 : 1,
          // A "related" table is not part of the answer — it is only the far
          // end of a relationship — so it is drawn with a dashed outline.
          strokeDasharray: node.kind === "related" ? "4 3" : undefined,
        }}
      />
      {/* Header with rounded top corners only. */}
      <path
        d={`M 0 ${r} Q 0 0 ${r} 0 H ${W - r} Q ${W} 0 ${W} ${r} V ${ERD.headerHeight} H 0 Z`}
        style={{ fill: headerFill }}
      />
      <line x1={0} y1={ERD.headerHeight} x2={W} y2={ERD.headerHeight} style={{ stroke: "var(--border)" }} />
      <text
        x={10}
        y={ERD.headerHeight / 2}
        dominantBaseline="central"
        style={{ fontSize: 12, fontWeight: 700, fontFamily: "var(--mono)", fill: headerText }}
      >
        <title>{node.kind === "related" ? `${node.name} — referenced by a relationship, not part of the answer` : node.name}</title>
        {clip(node.name, nameMax)}
      </text>
      {subtitle && (
        <text
          x={W - 9}
          y={ERD.headerHeight / 2}
          dominantBaseline="central"
          textAnchor="end"
          style={{ fontSize: 9.5, fontWeight: 600, fill: "var(--text-faint)", letterSpacing: "0.04em" }}
        >
          {subtitle.toUpperCase()}
        </text>
      )}
      {node.columns.map((c, i) => (
        <ColumnRow key={c.name} col={c} index={i} />
      ))}
      {node.hiddenColumns > 0 && (
        <text
          x={NAME_X}
          y={ERD.headerHeight + node.columns.length * ERD.rowHeight + ERD.rowHeight / 2}
          dominantBaseline="central"
          style={{ fontSize: 10.5, fontStyle: "italic", fill: "var(--text-faint)" }}
        >
          +{node.hiddenColumns} more {node.hiddenColumns === 1 ? "column" : "columns"}
        </text>
      )}
    </g>
  );
}

/** Tiny inline samples for the legend — the same strokes the diagram uses. */
function LegendLine({ dashed, color }: { dashed?: boolean; color: string }) {
  return (
    <svg width={28} height={10} aria-hidden="true">
      <line x1={1} y1={5} x2={27} y2={5} style={{ stroke: color, strokeWidth: 1.5, strokeDasharray: dashed ? "5 4" : undefined }} />
    </svg>
  );
}

function LegendEnd({ kind }: { kind: "one" | "many" }) {
  return (
    <svg width={28} height={14} aria-hidden="true">
      <line x1={1} y1={7} x2={27} y2={7} style={{ stroke: "var(--text-muted)", strokeWidth: 1.5 }} />
      <path
        d={endMarkerPath({ x: 27, y: 7, outward: -1, kind })}
        style={{ stroke: "var(--text-muted)", strokeWidth: 1.5, fill: "none" }}
      />
    </svg>
  );
}

export default function SchemaRelationshipDiagram({
  tables,
  relationships,
}: {
  tables: SchemaTable[];
  relationships: SchemaRelationship[];
}) {
  const layout = useMemo(() => layoutErd(tables, relationships), [tables, relationships]);
  const [active, setActive] = useState<Active>(null);
  // Actual size by default (text stays readable; the frame scrolls). "Fit"
  // scales the whole diagram to the card for a one-glance overview.
  const [fit, setFit] = useState(false);

  // What the current hover/focus lights up: a table lights its own lines and
  // the tables at their other ends; a line lights itself and its two tables.
  const lit = useMemo(() => {
    if (!layout || !active) return null;
    const edges = new Set<string>();
    const nodes = new Set<string>();
    for (const e of layout.edges) {
      const hit = active.kind === "edge" ? e.id === active.id : e.fromId === active.id || e.toId === active.id;
      if (hit) {
        edges.add(e.id);
        nodes.add(e.fromId);
        nodes.add(e.toId);
      }
    }
    if (active.kind === "node") nodes.add(active.id);
    return { edges, nodes };
  }, [layout, active]);

  if (!layout) return null;
  const tooWide = layout.width > 720;

  return (
    <div className="insight-card">
      <div className="insight-card-head">
        <Icon name="flow" size={15} />
        Relationship diagram
        <span style={{ fontWeight: 500, color: "var(--text-faint)" }}>
          {layout.nodes.length} tables · {layout.edges.length} {layout.edges.length === 1 ? "join" : "joins"}
        </span>
        {tooWide && (
          <div className="toolbar">
            <button className="btn btn-subtle btn-sm" onClick={() => setFit((f) => !f)} aria-pressed={fit}>
              {fit ? "Actual size" : "Fit to width"}
            </button>
          </div>
        )}
      </div>

      <div style={{ overflow: "auto", maxHeight: 620, background: "var(--surface)" }}>
        <svg
          viewBox={`0 0 ${layout.width} ${layout.height}`}
          width={fit ? "100%" : layout.width}
          height={fit ? undefined : layout.height}
          style={{ display: "block", ...(fit ? { height: "auto" } : {}) }}
          role="img"
          aria-label={`Relationship diagram of ${layout.nodes.length} tables: ${layout.edges.map((e) => e.label).join("; ")}`}
        >
          {/* Lines first, so boxes sit on top of their attachment points. */}
          {layout.edges.map((e) => {
            const on = lit?.edges.has(e.id) ?? false;
            const dim = lit !== null && !on;
            const stroke = on ? "var(--accent)" : e.source === "inferred" ? "var(--warn)" : "var(--text-muted)";
            const style = {
              stroke,
              strokeWidth: on ? 2 : 1.4,
              fill: "none",
              opacity: dim ? 0.2 : 1,
              transition: "opacity .15s, stroke .15s",
            } as const;
            return (
              <g
                key={e.id}
                onMouseEnter={() => setActive({ kind: "edge", id: e.id })}
                onMouseLeave={() => setActive(null)}
              >
                <title>{e.label}</title>
                <path d={e.path} style={{ ...style, strokeDasharray: e.source === "inferred" ? "5 4" : undefined }} />
                <path d={endMarkerPath(e.start)} style={style} />
                <path d={endMarkerPath(e.end)} style={style} />
                {/* Invisible wide stroke: makes a 1.4px line easy to hover. */}
                <path d={e.path} style={{ stroke: "transparent", strokeWidth: 10, fill: "none" }} />
              </g>
            );
          })}
          {layout.nodes.map((n) => (
            <TableBox
              key={n.id}
              node={n}
              dimmed={lit !== null && !lit.nodes.has(n.id)}
              highlighted={active?.kind === "node" && active.id === n.id}
              onActivate={() => setActive({ kind: "node", id: n.id })}
              onDeactivate={() => setActive(null)}
            />
          ))}
        </svg>
      </div>

      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          gap: "6px 16px",
          alignItems: "center",
          padding: "10px 16px",
          borderTop: "1px solid var(--border-soft)",
          fontSize: 11.5,
          color: "var(--text-faint)",
        }}
      >
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <LegendLine color="var(--text-muted)" /> declared
        </span>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <LegendLine dashed color="var(--warn)" /> inferred
        </span>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <LegendEnd kind="one" /> one
        </span>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <LegendEnd kind="many" /> many
        </span>
        <span>Shaded rows are the joined columns. Hover a table to trace its joins.</span>
      </div>
    </div>
  );
}
