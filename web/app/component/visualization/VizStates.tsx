'use client';
/**
 * VizStates — shared loading / empty / malformed presentations + an error
 * boundary. Every component degrades through these instead of crashing the
 * surrounding chat message. Styling comes from `visualization.css` tokens.
 */
import { Component, type ErrorInfo, type ReactNode } from 'react';

/** Loading skeleton, sized to roughly the eventual component. */
export function VizSkeleton({ height = 160 }: { height?: number }) {
  return (
    <div className="viz-skeleton" style={{ height }} aria-busy="true" aria-live="polite">
      <span className="viz-spinner" />
      <span className="viz-skeleton-text">Loading…</span>
    </div>
  );
}

/** Structurally valid payload but nothing to show. */
export function VizEmpty({ message = 'No data to display' }: { message?: string }) {
  return (
    <div className="viz-empty" role="status">
      <svg width="28" height="28" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <rect x="3" y="4" width="18" height="16" rx="2" stroke="currentColor" strokeWidth="1.5" />
        <path d="M3 9h18M8 4v16" stroke="currentColor" strokeWidth="1.5" />
      </svg>
      <span>{message}</span>
    </div>
  );
}

/** Malformed / broken payload — friendly, non-fatal. */
export function VizError({
  message = 'This visualization could not be rendered',
  detail,
}: {
  message?: string;
  detail?: string;
}) {
  return (
    <div className="viz-error" role="alert">
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <circle cx="12" cy="12" r="9" stroke="currentColor" strokeWidth="1.5" />
        <path d="M12 7v6M12 16.5v.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
      </svg>
      <div>
        <div className="viz-error-title">{message}</div>
        {detail ? <div className="viz-error-detail">{detail}</div> : null}
      </div>
    </div>
  );
}

/**
 * Error boundary — any exception thrown while rendering a viz body is caught
 * here and shown as an inline error, keeping the chat transcript intact.
 */
interface BoundaryProps {
  children: ReactNode;
  label?: string;
  /**
   * When this value changes between renders, the boundary drops any captured
   * error and gives the children a fresh chance to render. Callers pass the
   * payload identity here so a *new* (potentially valid) payload isn't stuck
   * behind an error thrown by a *previous* bad payload — a React error boundary
   * otherwise stays latched until it is remounted.
   */
  resetKey?: unknown;
}
interface BoundaryState {
  error: Error | null;
  // Last resetKey we reconciled against, tracked so getDerivedStateFromProps
  // can detect a change without needing a separate lifecycle method.
  resetKey: unknown;
}
export class VizErrorBoundary extends Component<BoundaryProps, BoundaryState> {
  state: BoundaryState = { error: null, resetKey: this.props.resetKey };

  static getDerivedStateFromError(error: Error): Partial<BoundaryState> {
    return { error };
  }

  static getDerivedStateFromProps(
    props: BoundaryProps,
    state: BoundaryState,
  ): Partial<BoundaryState> | null {
    // A new payload arrived (resetKey differs from the one we last saw): clear
    // the latched error so the fresh data renders instead of the stale error UI.
    if (props.resetKey !== state.resetKey) {
      return { error: null, resetKey: props.resetKey };
    }
    return null;
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // Surface for debugging without breaking the UI.
    // eslint-disable-next-line no-console
    console.error(`[VisualizationRenderer] ${this.props.label ?? 'viz'} failed:`, error, info);
  }

  render() {
    if (this.state.error) {
      return <VizError detail={this.state.error.message} />;
    }
    return this.props.children;
  }
}
