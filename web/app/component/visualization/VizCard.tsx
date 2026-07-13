'use client';
/**
 * VizCard — the consistent surface chrome shared by every visualization.
 *
 * The dispatcher wraps each viz body in one of these so a KPI card, a table and
 * a Sankey diagram all read as the same family of objects inside a chat bubble:
 * same surface, border, radius, header treatment and spacing (all from the
 * platform's design tokens). Sub-components only render their *body*.
 */
import type { ReactNode } from 'react';

interface VizCardProps {
  title: string;
  subtitle?: string;
  /** Optional element rendered on the right of the header (e.g. a legend hint). */
  headerAside?: ReactNode;
  /** When false, no padding is applied to the body (tables manage their own). */
  padBody?: boolean;
  children: ReactNode;
}

export default function VizCard({
  title,
  subtitle,
  headerAside,
  padBody = true,
  children,
}: VizCardProps) {
  return (
    <figure className="viz-card">
      <figcaption className="viz-card-head">
        <div className="viz-card-titles">
          <h3 className="viz-card-title">{title}</h3>
          {subtitle ? <p className="viz-card-subtitle">{subtitle}</p> : null}
        </div>
        {headerAside ? <div className="viz-card-aside">{headerAside}</div> : null}
      </figcaption>
      <div className={padBody ? 'viz-card-body' : 'viz-card-body viz-card-body--flush'}>
        {children}
      </div>
    </figure>
  );
}
