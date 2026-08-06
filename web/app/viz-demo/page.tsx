'use client';
/**
 * /viz-demo — visual verification harness for <VisualizationRenderer />.
 *
 * Renders all 12 visualization types with the example payloads from
 * VISUALIZATION_SPEC.md, and lets you flip between a NARROW (chat-bubble, 360px)
 * and a FULL-WIDTH viewport so theme-matching, responsiveness and table
 * pagination can all be eyeballed. It also shows the loading / empty / error
 * states. This page is a dev aid, not part of the product surface.
 */
import { useState } from 'react';
import { VisualizationRenderer } from '../component/visualization';
import { EXAMPLES, POINT_MAP_EXAMPLE } from './exampleData';

type Mode = 'narrow' | 'full';

export default function VizDemoPage() {
  const [mode, setMode] = useState<Mode>('full');

  const all = [...EXAMPLES.slice(0, 11), POINT_MAP_EXAMPLE, EXAMPLES[11]];

  return (
    <div
      style={{
        minHeight: '100dvh',
        background: 'var(--bg)',
        color: 'var(--text)',
        fontFamily: 'var(--font, system-ui, sans-serif)',
        padding: '24px clamp(12px, 4vw, 40px) 80px',
      }}
    >
      {/* ── Header + width toggle ─────────────────────────────────────────── */}
      <header style={{ maxWidth: 1200, margin: '0 auto 20px' }}>
        <h1 style={{ fontSize: 22, fontWeight: 800, letterSpacing: '-0.02em', margin: 0 }}>
          Visualization Renderer — Demo
        </h1>
        <p style={{ color: 'var(--text-muted)', fontSize: 13, margin: '4px 0 16px' }}>
          All 12 types with example data. Toggle the viewport to check chat-bubble
          responsiveness vs. full width.
        </p>
        <div style={{ display: 'inline-flex', gap: 6, background: 'var(--surface-2)', padding: 4, borderRadius: 10 }}>
          {(['narrow', 'full'] as Mode[]).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              style={{
                padding: '6px 14px',
                fontSize: 13,
                fontWeight: 600,
                fontFamily: 'inherit',
                borderRadius: 7,
                border: 'none',
                cursor: 'pointer',
                background: mode === m ? 'var(--surface)' : 'transparent',
                color: mode === m ? 'var(--accent-text)' : 'var(--text-muted)',
                boxShadow: mode === m ? 'var(--shadow-sm)' : 'none',
              }}
            >
              {m === 'narrow' ? 'Narrow · 360px (chat)' : 'Full width'}
            </button>
          ))}
        </div>
      </header>

      {/* ── Grid of visualizations ────────────────────────────────────────── */}
      <div
        style={{
          maxWidth: 1200,
          margin: '0 auto',
          display: 'grid',
          gap: 20,
          // Narrow: single 360px column (simulates a chat bubble).
          // Full: responsive auto-fill so charts get real width to adapt to.
          // min(...,100%) on both branches: a fixed 360px "chat bubble" track
          // and a 420px minmax floor both overflow a phone viewport, which
          // made the demo page itself scroll sideways.
          gridTemplateColumns:
            mode === 'narrow'
              ? 'min(360px, 100%)'
              : 'repeat(auto-fill, minmax(min(420px, 100%), 1fr))',
          justifyContent: mode === 'narrow' ? 'center' : 'start',
          alignItems: 'start',
        }}
      >
        {all.map((viz, i) => (
          <div key={`${viz.vizType}-${i}`} style={{ minWidth: 0 }}>
            <div
              style={{
                fontSize: 11,
                fontWeight: 700,
                textTransform: 'uppercase',
                letterSpacing: '0.04em',
                color: 'var(--text-faint)',
                marginBottom: 6,
              }}
            >
              {viz.vizType}
            </div>
            <VisualizationRenderer {...viz} />
          </div>
        ))}

        {/* ── State showcases ───────────────────────────────────────────── */}
        <StateShowcase mode={mode} />
      </div>
    </div>
  );
}

/** Loading / empty / malformed states rendered through the same dispatcher. */
function StateShowcase({ mode }: { mode: Mode }) {
  const items = [
    { label: 'loading', node: <VisualizationRenderer vizType="bar_chart" title="Loading state" data={null} loading /> },
    {
      label: 'empty',
      node: (
        <VisualizationRenderer
          vizType="pie_chart"
          title="Empty state neo"
          subtitle="Valid shape, no data"
          data={{
            segments: [
              { label: "Retail", value: 45 },
              { label: "SME", value: 25 },
              { label: "Corporate", value: 20 },
              { label: "Treasury", value: 10 }
            ]
          }}
        />
      ),
    },
    {
      label: 'malformed',
      node: (
        <VisualizationRenderer
          vizType="line_chart"
          title="Malformed state"
          subtitle="Missing series"
          // Intentionally invalid (no `series`) to exercise the error path.
          data={{ labels: ['a', 'b'] }}
        />
      ),
    },
    {
      label: 'unknown type',
      node: (
        <VisualizationRenderer
          vizType="treemap"
          title="Unsupported type"
          data={{}}
        />
      ),
    },
  ];
  return (
    <>
      {items.map((it) => (
        <div key={it.label} style={{ minWidth: 0, gridColumn: mode === 'full' ? 'auto' : undefined }}>
          <div
            style={{
              fontSize: 11,
              fontWeight: 700,
              textTransform: 'uppercase',
              letterSpacing: '0.04em',
              color: 'var(--text-faint)',
              marginBottom: 6,
            }}
          >
            state · {it.label}
          </div>
          {it.node}
        </div>
      ))}
    </>
  );
}
