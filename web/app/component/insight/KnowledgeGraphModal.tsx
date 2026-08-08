"use client";

// web/app/component/insight/KnowledgeGraphModal.tsx
//
// PURPOSE:
//   "View knowledge graph" — shown from a chat message that has a
//   non-empty join_paths (see NLQueryResponse.join_paths / migration 019).
//   Renders the ENTIRE current Apache AGE schema graph (fetched via
//   getKGFullGraph) as a force-directed diagram, with the specific edges
//   this query's SQL generation actually traversed highlighted on top —
//   demonstrating, live, which subgraph the KG resolved and how the
//   join path was selected.
//
// IMPLEMENTATION NOTE:
//   The force simulation and SVG rendering are imperative (direct DOM/SVG
//   manipulation inside a single useEffect keyed on the resolved data),
//   not a declarative per-node React render. A 20-40 node force-directed
//   graph with drag/pan/zoom has enough interleaved, high-frequency state
//   (node positions during simulation and drag) that re-rendering through
//   React on every tick would be both slower and harder to reason about
//   than owning a dedicated SVG subtree directly, same tradeoff a chart
//   library like D3 makes. React only owns the modal chrome around it.

import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import Icon from "@/app/component/common/Icon";
import { get } from "@/lib/utils/fetch.utils";
import { getKGFullGraph } from "@/config/url.config";
import type {
  FullGraphResult,
  JoinPathEdge,
} from "@/lib/types/interface/features/knowledgeGraph.interface";

interface Props {
  datasourceId: string;
  question: string;
  highlightEdges: JoinPathEdge[];
  onClose: () => void;
}

interface SimNode {
  id: string;
  degree: number;
  x: number;
  y: number;
  vx: number;
  vy: number;
  fixed: boolean;
}

interface SimEdge {
  source: string;
  target: string;
  fromCol: string;
  toCol: string;
  type: string;
  isHighlighted: boolean;
}

// Logical simulation space -- the SVG scales this to whatever pixel size
// the stage container actually renders at (viewBox + width:100%/height:100%),
// but a bigger logical canvas gives the force layout more room to spread
// nodes apart before any zoom is applied, which is what actually fixes
// "labels are too small/cramped" rather than just changing the CSS size.
const W = 1180;
const H = 720;

function edgeKey(e: { from_table: string; from_column: string; to_table: string; to_column: string }) {
  return `${e.from_table}.${e.from_column}->${e.to_table}.${e.to_column}`;
}

function radius(n: SimNode) {
  return 8 + Math.min(n.degree, 9) * 2.3;
}

export default function KnowledgeGraphModal({
  datasourceId,
  question,
  highlightEdges,
  onClose,
}: Props) {
  const { data, isLoading, error } = useSWR<FullGraphResult>(
    getKGFullGraph(datasourceId),
    get,
  );

  const stageRef = useRef<HTMLDivElement | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [selected, setSelected] = useState<{
    kind: "node" | "edge";
    node?: string;
    edge?: SimEdge;
  } | null>(null);
  const [adjRef, setAdjRef] = useState<
    Record<string, { other: string; dir: "out" | "in"; fromCol: string; toCol: string; type: string }[]>
  >({});
  const [degreeMap, setDegreeMap] = useState<Record<string, number>>({});

  // Pan/zoom state lives in a ref, not React state — it updates on every
  // wheel tick and mouse-move during a drag, far too often to route
  // through a render. The SVG's viewBox attribute is the only thing that
  // actually needs to reflect it, applied imperatively via applyView().
  const viewRef = useRef({ x: 0, y: 0, w: W, h: H });
  const panRef = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);

  function applyView() {
    const svg = svgRef.current;
    if (!svg) return;
    const v = viewRef.current;
    svg.setAttribute("viewBox", `${v.x} ${v.y} ${v.w} ${v.h}`);
  }

  function zoomBy(factor: number) {
    const v = viewRef.current;
    const cx = v.x + v.w / 2, cy = v.y + v.h / 2;
    const newW = Math.max(220, Math.min(2400, v.w * factor));
    const newH = newW * (H / W);
    viewRef.current = { w: newW, h: newH, x: cx - newW / 2, y: cy - newH / 2 };
    applyView();
  }

  function resetView() {
    viewRef.current = { x: 0, y: 0, w: W, h: H };
    applyView();
  }

  useEffect(() => {
    if (!data || !svgRef.current) return;
    const svg = svgRef.current;
    const NS = "http://www.w3.org/2000/svg";

    const highlightKeys = new Set(highlightEdges.map(edgeKey));

    const nodeMap: Record<string, SimNode> = {};
    data.nodes.forEach((name) => {
      nodeMap[name] = { id: name, degree: 0, x: 0, y: 0, vx: 0, vy: 0, fixed: false };
    });
    const edges: SimEdge[] = data.edges.map((e) => {
      nodeMap[e.from_table] && nodeMap[e.from_table].degree++;
      nodeMap[e.to_table] && nodeMap[e.to_table].degree++;
      return {
        source: e.from_table,
        target: e.to_table,
        fromCol: e.from_column,
        toCol: e.to_column,
        type: e.relationship_type,
        isHighlighted: highlightKeys.has(edgeKey(e)),
      };
    });
    const nodes = Object.values(nodeMap);

    const adj: typeof adjRef = {};
    nodes.forEach((n) => (adj[n.id] = []));
    edges.forEach((e) => {
      adj[e.source]?.push({ other: e.target, dir: "out", fromCol: e.fromCol, toCol: e.toCol, type: e.type });
      adj[e.target]?.push({ other: e.source, dir: "in", fromCol: e.fromCol, toCol: e.toCol, type: e.type });
    });
    setAdjRef(adj);
    setDegreeMap(Object.fromEntries(nodes.map((n) => [n.id, n.degree])));

    // ── initial layout ──────────────────────────────────────────────────
    const center = { x: W / 2, y: H / 2 };
    nodes.forEach((n, i) => {
      const a = (i / nodes.length) * Math.PI * 2;
      const r = 170 + Math.random() * 50;
      n.x = center.x + Math.cos(a) * r;
      n.y = center.y + Math.sin(a) * r;
    });

    for (let it = 0; it < 320; it++) {
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const a = nodes[i], b = nodes[j];
          const dx = a.x - b.x, dy = a.y - b.y;
          const d2 = dx * dx + dy * dy || 0.01;
          const d = Math.sqrt(d2);
          const force = 2400 / d2;
          const fx = (dx / d) * force, fy = (dy / d) * force;
          if (!a.fixed) { a.vx += fx; a.vy += fy; }
          if (!b.fixed) { b.vx -= fx; b.vy -= fy; }
        }
      }
      edges.forEach((e) => {
        const a = nodeMap[e.source], b = nodeMap[e.target];
        if (!a || !b) return;
        const dx = b.x - a.x, dy = b.y - a.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 0.01;
        const force = (d - 140) * 0.012;
        const fx = (dx / d) * force, fy = (dy / d) * force;
        if (!a.fixed) { a.vx += fx; a.vy += fy; }
        if (!b.fixed) { b.vx -= fx; b.vy -= fy; }
      });
      nodes.forEach((n) => {
        if (n.fixed) return;
        n.vx += (center.x - n.x) * 0.0018;
        n.vy += (center.y - n.y) * 0.0018;
        n.vx *= 0.82; n.vy *= 0.82;
        n.x += n.vx; n.y += n.vy;
        const r = radius(n) + 12;
        n.x = Math.max(r, Math.min(W - r, n.x));
        n.y = Math.max(r, Math.min(H - r, n.y));
      });
    }

    // ── render ───────────────────────────────────────────────────────────
    svg.innerHTML = "";
    viewRef.current = { x: 0, y: 0, w: W, h: H };
    applyView();

    const defs = document.createElementNS(NS, "defs");
    const markerWire = document.createElementNS(NS, "marker");
    markerWire.setAttribute("id", "kg-arrow-wire");
    markerWire.setAttribute("viewBox", "0 0 10 10");
    markerWire.setAttribute("refX", "9"); markerWire.setAttribute("refY", "5");
    markerWire.setAttribute("markerWidth", "6"); markerWire.setAttribute("markerHeight", "6");
    markerWire.setAttribute("orient", "auto-start-reverse");
    const pathWire = document.createElementNS(NS, "path");
    pathWire.setAttribute("d", "M0,0 L10,5 L0,10 z");
    pathWire.setAttribute("fill", "var(--border-strong)");
    markerWire.appendChild(pathWire);
    const markerGold = document.createElementNS(NS, "marker");
    markerGold.setAttribute("id", "kg-arrow-gold");
    markerGold.setAttribute("viewBox", "0 0 10 10");
    markerGold.setAttribute("refX", "9"); markerGold.setAttribute("refY", "5");
    markerGold.setAttribute("markerWidth", "7"); markerGold.setAttribute("markerHeight", "7");
    markerGold.setAttribute("orient", "auto-start-reverse");
    const pathGold = document.createElementNS(NS, "path");
    pathGold.setAttribute("d", "M0,0 L10,5 L0,10 z");
    pathGold.setAttribute("fill", "var(--accent)");
    markerGold.appendChild(pathGold);
    defs.appendChild(markerWire); defs.appendChild(markerGold);
    svg.appendChild(defs);

    const edgesG = document.createElementNS(NS, "g");
    const nodesG = document.createElementNS(NS, "g");
    svg.appendChild(edgesG); svg.appendChild(nodesG);

    function edgePath(e: SimEdge): string {
      const a = nodeMap[e.source], b = nodeMap[e.target];
      if (!a || !b) return "";
      const dx = b.x - a.x, dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) || 0.01;
      const ra = radius(a), rb = radius(b) + 6;
      const x1 = a.x + (dx / d) * ra, y1 = a.y + (dy / d) * ra;
      const x2 = b.x - (dx / d) * rb, y2 = b.y - (dy / d) * rb;
      return `M${x1.toFixed(1)},${y1.toFixed(1)} L${x2.toFixed(1)},${y2.toFixed(1)}`;
    }

    const edgeEls: { e: SimEdge; visPath: SVGPathElement; hitPath: SVGPathElement }[] = [];
    edges.forEach((e) => {
      const g = document.createElementNS(NS, "g");
      const visPath = document.createElementNS(NS, "path");
      visPath.setAttribute("d", edgePath(e));
      visPath.setAttribute("fill", "none");
      visPath.setAttribute("stroke", e.isHighlighted ? "var(--accent)" : "var(--border-strong)");
      visPath.setAttribute("stroke-width", e.isHighlighted ? "2.6" : "1.3");
      if (e.type === "one-to-one") visPath.setAttribute("stroke-dasharray", "4 3");
      visPath.setAttribute("marker-end", `url(#${e.isHighlighted ? "kg-arrow-gold" : "kg-arrow-wire"})`);
      visPath.style.transition = "stroke 0.15s ease, stroke-width 0.15s ease, opacity 0.2s ease";
      if (!e.isHighlighted) visPath.style.opacity = "0.45";

      const hitPath = document.createElementNS(NS, "path");
      hitPath.setAttribute("d", edgePath(e));
      hitPath.setAttribute("fill", "none");
      hitPath.setAttribute("stroke", "transparent");
      hitPath.setAttribute("stroke-width", "14");
      hitPath.style.cursor = "pointer";

      g.appendChild(visPath); g.appendChild(hitPath);
      edgesG.appendChild(g);
      hitPath.addEventListener("click", (ev) => {
        ev.stopPropagation();
        setSelected({ kind: "edge", edge: e });
      });
      edgeEls.push({ e, visPath, hitPath });
    });

    const nodeEls: Record<string, { n: SimNode; g: SVGGElement; circle: SVGCircleElement }> = {};
    const highlightedNodeIds = new Set<string>();
    highlightEdges.forEach((e) => { highlightedNodeIds.add(e.from_table); highlightedNodeIds.add(e.to_table); });

    nodes.forEach((n) => {
      const g = document.createElementNS(NS, "g");
      g.setAttribute("transform", `translate(${n.x.toFixed(1)},${n.y.toFixed(1)})`);
      g.style.cursor = "pointer";

      const isHub = highlightedNodeIds.has(n.id);
      const circle = document.createElementNS(NS, "circle");
      circle.setAttribute("r", String(radius(n)));
      circle.setAttribute("fill", isHub ? "var(--accent-ring, var(--surface-2))" : "var(--surface-2)");
      circle.setAttribute("stroke", isHub ? "var(--accent)" : "var(--border-strong)");
      circle.setAttribute("stroke-width", isHub ? "2.2" : "1.4");
      circle.style.transition = "opacity 0.2s ease";
      if (!isHub && highlightedNodeIds.size > 0) circle.style.opacity = "0.55";

      const label = document.createElementNS(NS, "text");
      label.setAttribute("x", "0");
      label.setAttribute("y", String(radius(n) + 12));
      label.setAttribute("text-anchor", "middle");
      label.setAttribute("font-size", "10");
      label.setAttribute("font-weight", isHub ? "700" : "600");
      label.setAttribute("fill", isHub ? "var(--text)" : "var(--text-muted)");
      label.style.fontFamily = "var(--mono, ui-monospace, monospace)";
      label.style.pointerEvents = "none";
      if (!isHub && highlightedNodeIds.size > 0) label.style.opacity = "0.55";
      label.textContent = n.id;

      g.appendChild(circle); g.appendChild(label);
      nodesG.appendChild(g);
      nodeEls[n.id] = { n, g, circle };

      g.addEventListener("click", (ev) => {
        ev.stopPropagation();
        setSelected({ kind: "node", node: n.id });
      });

      let dragging = false;
      g.addEventListener("mousedown", (ev) => {
        ev.stopPropagation();
        dragging = true;
        n.fixed = true;
        const move = (mv: MouseEvent) => {
          if (!dragging || !svgRef.current) return;
          const pt = svgRef.current.createSVGPoint();
          pt.x = mv.clientX; pt.y = mv.clientY;
          const ctm = svgRef.current.getScreenCTM();
          if (!ctm) return;
          const p = pt.matrixTransform(ctm.inverse());
          n.x = p.x; n.y = p.y;
          g.setAttribute("transform", `translate(${n.x.toFixed(1)},${n.y.toFixed(1)})`);
          edgeEls.forEach((o) => {
            if (o.e.source === n.id || o.e.target === n.id) {
              const d = edgePath(o.e);
              o.visPath.setAttribute("d", d);
              o.hitPath.setAttribute("d", d);
            }
          });
        };
        const up = () => {
          dragging = false;
          window.removeEventListener("mousemove", move);
          window.removeEventListener("mouseup", up);
        };
        window.addEventListener("mousemove", move);
        window.addEventListener("mouseup", up);
      });
    });

    svg.addEventListener("click", () => setSelected(null));

    // ── pan (drag empty space) + zoom (wheel) ──────────────────────────────
    // Node/edge mousedown handlers above call stopPropagation(), so this
    // stage-level listener only ever fires for a genuine background drag —
    // no "did I hit a node" check needed.
    const stage = stageRef.current;
    function onStageMouseDown(ev: MouseEvent) {
      panRef.current = {
        x: ev.clientX, y: ev.clientY,
        vx: viewRef.current.x, vy: viewRef.current.y,
      };
      if (stage) stage.style.cursor = "grabbing";
    }
    function onWindowMouseMove(ev: MouseEvent) {
      const p = panRef.current;
      if (!p || !stage) return;
      const scale = viewRef.current.w / stage.clientWidth;
      viewRef.current = {
        ...viewRef.current,
        x: p.vx - (ev.clientX - p.x) * scale,
        y: p.vy - (ev.clientY - p.y) * scale,
      };
      applyView();
    }
    function onWindowMouseUp() {
      panRef.current = null;
      if (stage) stage.style.cursor = "grab";
    }
    function onWheel(ev: WheelEvent) {
      ev.preventDefault();
      zoomBy(ev.deltaY > 0 ? 1.12 : 0.9);
    }
    if (stage) {
      stage.style.cursor = "grab";
      stage.addEventListener("mousedown", onStageMouseDown);
      stage.addEventListener("wheel", onWheel, { passive: false });
    }
    window.addEventListener("mousemove", onWindowMouseMove);
    window.addEventListener("mouseup", onWindowMouseUp);

    return () => {
      svg.innerHTML = "";
      if (stage) {
        stage.removeEventListener("mousedown", onStageMouseDown);
        stage.removeEventListener("wheel", onWheel);
      }
      window.removeEventListener("mousemove", onWindowMouseMove);
      window.removeEventListener("mouseup", onWindowMouseUp);
    };
  }, [data, highlightEdges]);

  const hasHighlight = highlightEdges.length > 0;

  return (
    <div className="overlay" onClick={onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{
          maxWidth: 1440,
          width: "96vw",
          height: "90vh",
          display: "flex",
          flexDirection: "column",
        }}
      >
        <div className="modal-head" style={{ flex: "none" }}>
          <div>
            <h2>Knowledge graph traversal</h2>
            <div className="faint" style={{ fontSize: 12, marginTop: 2, maxWidth: 560 }}>
              &ldquo;{question}&rdquo;
            </div>
          </div>
          <button className="icon-btn x" onClick={onClose}>
            <Icon name="x" />
          </button>
        </div>

        <div className="modal-body" style={{ padding: 0, flex: 1, minHeight: 0 }}>
          {isLoading && (
            <div style={{ padding: 40, textAlign: "center", color: "var(--text-faint)" }}>
              Loading graph…
            </div>
          )}
          {error && (
            <div style={{ padding: 40, textAlign: "center", color: "var(--danger)" }}>
              Could not load the knowledge graph.
            </div>
          )}
          {data && (
            <div style={{ display: "flex", height: "100%" }}>
              <div
                ref={stageRef}
                style={{
                  flex: 1,
                  position: "relative",
                  background: "var(--surface)",
                  borderRight: "1px solid var(--border)",
                }}
              >
                <svg ref={svgRef} style={{ width: "100%", height: "100%", display: "block" }} />
                <div
                  style={{
                    position: "absolute",
                    left: 14,
                    top: 12,
                    display: "flex",
                    gap: 12,
                    fontSize: 11,
                    color: "var(--text-faint)",
                  }}
                >
                  <span style={{ display: "flex", alignItems: "center", gap: 5 }}>
                    <span
                      style={{
                        width: 16,
                        height: 2,
                        background: "var(--accent)",
                        display: "inline-block",
                      }}
                    />
                    traversed for this query
                  </span>
                  <span style={{ display: "flex", alignItems: "center", gap: 5 }}>
                    <span
                      style={{
                        width: 16,
                        height: 2,
                        background: "var(--border-strong)",
                        display: "inline-block",
                        opacity: 0.6,
                      }}
                    />
                    rest of the schema graph
                  </span>
                </div>
                {!hasHighlight && (
                  <div
                    style={{
                      position: "absolute",
                      right: 14,
                      top: 12,
                      fontSize: 11,
                      color: "var(--text-faint)",
                      maxWidth: 240,
                      textAlign: "right",
                    }}
                  >
                    This turn didn&rsquo;t need a join (single-table query) — showing the full graph.
                  </div>
                )}
                <div
                  style={{
                    position: "absolute",
                    left: 14,
                    bottom: 14,
                    display: "flex",
                    flexDirection: "column",
                    gap: 5,
                  }}
                >
                  <button
                    className="icon-btn"
                    title="Zoom in"
                    onClick={() => zoomBy(0.8)}
                    style={{ background: "var(--surface-2)", border: "1px solid var(--border)" }}
                  >
                    <Icon name="plus" size={14} />
                  </button>
                  <button
                    className="icon-btn"
                    title="Zoom out"
                    onClick={() => zoomBy(1.25)}
                    style={{
                      background: "var(--surface-2)",
                      border: "1px solid var(--border)",
                      fontSize: 16,
                      fontWeight: 700,
                      lineHeight: 1,
                    }}
                  >
                    &minus;
                  </button>
                  <button
                    className="icon-btn"
                    title="Reset view"
                    onClick={resetView}
                    style={{ background: "var(--surface-2)", border: "1px solid var(--border)" }}
                  >
                    <Icon name="refresh" size={14} />
                  </button>
                </div>
                <div
                  style={{
                    position: "absolute",
                    right: 14,
                    bottom: 14,
                    fontSize: 10.5,
                    color: "var(--text-faint)",
                  }}
                >
                  Scroll to zoom &middot; drag empty space to pan &middot; drag a table to move it
                </div>
              </div>

              <div
                style={{
                  width: 280,
                  flex: "none",
                  padding: 16,
                  overflowY: "auto",
                  display: "flex",
                  flexDirection: "column",
                  gap: 12,
                }}
              >
                {!selected && (
                  <>
                    <div style={{ fontSize: 12, color: "var(--text-muted)", lineHeight: 1.6 }}>
                      {hasHighlight ? (
                        <>
                          <b>{highlightEdges.length}</b> edge
                          {highlightEdges.length === 1 ? "" : "s"} resolved by Apache AGE for this
                          question, highlighted against the full {data.nodes.length}-table graph.
                          Click any table or edge to inspect it.
                        </>
                      ) : (
                        "Click any table or edge to inspect its relationships."
                      )}
                    </div>
                    {hasHighlight && (
                      <>
                        <div
                          style={{
                            fontSize: 10,
                            fontWeight: 700,
                            letterSpacing: "0.5px",
                            textTransform: "uppercase",
                            color: "var(--text-faint)",
                          }}
                        >
                          Traversed path
                        </div>
                        {highlightEdges.map((e, i) => (
                          <div
                            key={i}
                            style={{
                              padding: "8px 10px",
                              borderRadius: 7,
                              background: "var(--surface-2)",
                              border: "1px solid var(--border-accent)",
                              fontSize: 11,
                            }}
                          >
                            <div
                              className="mono"
                              style={{ display: "flex", flexWrap: "wrap", gap: 4, alignItems: "center" }}
                            >
                              <span style={{ color: "var(--text-muted)" }}>{e.from_table}</span>
                              <span style={{ color: "var(--accent)" }}>.{e.from_column}</span>
                              <span style={{ color: "var(--text-faint)" }}>&rarr;</span>
                              <span style={{ color: "var(--text-muted)" }}>{e.to_table}</span>
                              <span style={{ color: "var(--accent)" }}>.{e.to_column}</span>
                            </div>
                            <div
                              style={{
                                fontSize: 9.5,
                                fontWeight: 600,
                                letterSpacing: "0.3px",
                                textTransform: "uppercase",
                                color: "var(--text-faint)",
                                marginTop: 3,
                              }}
                            >
                              {e.relationship_type}
                            </div>
                          </div>
                        ))}
                      </>
                    )}
                  </>
                )}

                {selected?.kind === "node" && (
                  <>
                    <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
                      <h3 className="mono" style={{ margin: 0, fontSize: 15 }}>
                        {selected.node}
                      </h3>
                      <span style={{ fontSize: 10.5, color: "var(--text-faint)" }}>
                        {degreeMap[selected.node!] ?? 0} connection
                        {(degreeMap[selected.node!] ?? 0) === 1 ? "" : "s"}
                      </span>
                    </div>
                    <div
                      style={{
                        fontSize: 10,
                        fontWeight: 700,
                        letterSpacing: "0.5px",
                        textTransform: "uppercase",
                        color: "var(--text-faint)",
                      }}
                    >
                      Relationships
                    </div>
                    {(adjRef[selected.node!] ?? [])
                      .slice()
                      .sort((a, b) => a.other.localeCompare(b.other))
                      .map((r, i) => {
                        const fromTable = r.dir === "out" ? selected.node! : r.other;
                        const toTable = r.dir === "out" ? r.other : selected.node!;
                        return (
                          <div
                            key={i}
                            style={{
                              padding: "8px 10px",
                              borderRadius: 7,
                              background: "var(--surface-2)",
                              border: "1px solid var(--border)",
                              fontSize: 11,
                            }}
                          >
                            <div
                              className="mono"
                              style={{ display: "flex", flexWrap: "wrap", gap: 4, alignItems: "center" }}
                            >
                              <span style={{ color: "var(--text-muted)" }}>{fromTable}</span>
                              <span style={{ color: "var(--accent)" }}>.{r.fromCol}</span>
                              <span style={{ color: "var(--text-faint)" }}>&rarr;</span>
                              <span style={{ color: "var(--text-muted)" }}>{toTable}</span>
                              <span style={{ color: "var(--accent)" }}>.{r.toCol}</span>
                            </div>
                          </div>
                        );
                      })}
                  </>
                )}

                {selected?.kind === "edge" && selected.edge && (
                  <>
                    <h3 className="mono" style={{ margin: 0, fontSize: 14 }}>
                      {selected.edge.source} &rarr; {selected.edge.target}
                    </h3>
                    <div
                      style={{
                        padding: "8px 10px",
                        borderRadius: 7,
                        background: "var(--surface-2)",
                        border: "1px solid var(--border)",
                        fontSize: 11,
                      }}
                    >
                      <div
                        className="mono"
                        style={{ display: "flex", flexWrap: "wrap", gap: 4, alignItems: "center" }}
                      >
                        <span style={{ color: "var(--text-muted)" }}>{selected.edge.source}</span>
                        <span style={{ color: "var(--accent)" }}>.{selected.edge.fromCol}</span>
                        <span style={{ color: "var(--text-faint)" }}>&rarr;</span>
                        <span style={{ color: "var(--text-muted)" }}>{selected.edge.target}</span>
                        <span style={{ color: "var(--accent)" }}>.{selected.edge.toCol}</span>
                      </div>
                      <div
                        style={{
                          fontSize: 9.5,
                          fontWeight: 600,
                          letterSpacing: "0.3px",
                          textTransform: "uppercase",
                          color: "var(--text-faint)",
                          marginTop: 3,
                        }}
                      >
                        {selected.edge.type}
                        {selected.edge.isHighlighted ? " · used in this query" : ""}
                      </div>
                    </div>
                  </>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
