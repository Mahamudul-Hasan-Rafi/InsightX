'use client';
/**
 * MapViz — the ONE exception to "everything is Chart.js".
 *
 * Chart.js has no real geospatial support, so maps use:
 *   • react-simple-maps  → choropleth (region shading)   [data.mode = "choropleth"]
 *   • react-leaflet      → point maps (markers on tiles)  [data.mode = "points"]
 *
 * Both libraries touch `window`/DOM at import time, so the actual renderers are
 * dynamically imported with `ssr: false` and only loaded for the mode in use.
 */
import dynamic from 'next/dynamic';
import type { MapData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { VizError, VizSkeleton } from './VizStates';

// Lazy, client-only implementations (never bundled into SSR output).
const ChoroplethMap = dynamic(() => import('./ChoroplethMap'), {
  ssr: false,
  loading: () => <VizSkeleton height={280} />,
});
const PointMap = dynamic(() => import('./PointMap'), {
  ssr: false,
  loading: () => <VizSkeleton height={280} />,
});

export default function MapViz({ title, data, options }: VizComponentProps<MapData>) {
  if (!data || typeof data !== 'object' || !('mode' in data)) {
    return <VizError message="Map payload is missing a 'mode' (choropleth | points)" />;
  }

  if (data.mode === 'choropleth') {
    return <ChoroplethMap title={title} data={data} options={options} />;
  }
  if (data.mode === 'points') {
    return <PointMap title={title} data={data} options={options} />;
  }
  return <VizError message={`Unknown map mode "${String((data as { mode?: string }).mode)}"`} />;
}
