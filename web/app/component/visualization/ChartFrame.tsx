'use client';
/**
 * ChartFrame — responsive, accessible box that every canvas chart draws into.
 *
 * Responsibilities:
 *  1. Measure its own width with a ResizeObserver (charts render inside chat
 *     bubbles as narrow as ~320px up to full page width).
 *  2. Expose an `isNarrow` flag so children can adapt *layout*, not just scale
 *     down (legend below, rotated ticks, smaller fonts, horizontal bars…).
 *  3. Give Chart.js a positioned parent with an explicit height, which is what
 *     `responsive: true` + `maintainAspectRatio: false` needs to fill width.
 *  4. Expose the chart as a single `role="img"` with an aria-label built from
 *     the title, so screen readers announce it as one labelled graphic.
 *
 * Children is a render-prop receiving `{ width, isNarrow }`.
 */
import { type ReactNode } from 'react';
import { useContainerWidth } from '@/hooks/useContainerWidth';

/** Below this container width we switch to compact/stacked layouts. */
export const NARROW_BREAKPOINT = 480;

interface ChartFrameProps {
  title: string;
  /** Base height at comfortable widths. */
  height?: number;
  /** Height used when the container is narrow (chat-bubble width). */
  narrowHeight?: number;
  /** Overrides the aria-label (defaults to `title`). */
  ariaLabel?: string;
  children: (info: { width: number; isNarrow: boolean }) => ReactNode;
}

export default function ChartFrame({
  title,
  height = 260,
  narrowHeight = 200,
  ariaLabel,
  children,
}: ChartFrameProps) {
  const { ref, width } = useContainerWidth<HTMLDivElement>();
  // width === 0 on the very first paint; treat unknown as "not narrow".
  const isNarrow = width > 0 && width < NARROW_BREAKPOINT;

  return (
    <div
      ref={ref}
      className="viz-chart-frame"
      role="img"
      aria-label={ariaLabel || title}
      style={{ height: isNarrow ? narrowHeight : height }}
    >
      {/* Render children only once we can size correctly to avoid a flash. */}
      {children({ width, isNarrow })}
    </div>
  );
}
