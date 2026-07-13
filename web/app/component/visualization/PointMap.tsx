'use client';
/**
 * PointMap — markers on a slippy map via react-leaflet (spec §4.12,
 * mode="points"). Uses vector CircleMarkers (no marker-image assets needed) so
 * it renders cleanly without bundling Leaflet's icon PNGs. Marker radius scales
 * with the point's `value`. Tiles are fetched from OpenStreetMap (network).
 */
import { useMemo } from 'react';
import { MapContainer, TileLayer, CircleMarker, Popup } from 'react-leaflet';
import 'leaflet/dist/leaflet.css';
import type { PointMapData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { useThemeColors } from '@/hooks/useThemeColors';
import { formatValue } from './format';
import { VizEmpty, VizError } from './VizStates';

export default function PointMap({ title, data, options }: VizComponentProps<PointMapData>) {
  const theme = useThemeColors();

  const valid = data && Array.isArray(data.points);
  const points = valid ? data.points.filter((p) => typeof p.lat === 'number' && typeof p.lng === 'number') : [];

  // Scale marker radius by value (fallback to a constant if no values given).
  const { minV, maxV } = useMemo(() => {
    const vals = points.map((p) => p.value ?? 0);
    return { minV: Math.min(...vals), maxV: Math.max(...vals) };
  }, [points]);
  const radiusFor = (v?: number) => {
    if (v == null || maxV === minV) return 8;
    return 6 + ((v - minV) / (maxV - minV)) * 14; // 6..20 px
  };

  if (!valid) return <VizError message="Point map needs a points array" />;
  if (points.length === 0) return <VizEmpty />;

  // Default centre: explicit, else the first point.
  const center: [number, number] = data.center ?? [points[0].lat, points[0].lng];
  const zoom = data.zoom ?? 6;
  const color = (Array.isArray(options?.colors) && options?.colors[0]) || theme.accent;
  const height = options?.height ?? 320;

  return (
    <div className="viz-map">
      <div className="viz-map-leaflet" role="img" aria-label={title}>
        <MapContainer
          center={center}
          zoom={zoom}
          scrollWheelZoom={false}
          style={{ width: '100%', height }}
        >
          <TileLayer
            attribution='&copy; OpenStreetMap contributors'
            url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
          />
          {points.map((p, i) => (
            <CircleMarker
              key={i}
              center={[p.lat, p.lng]}
              radius={radiusFor(p.value)}
              pathOptions={{ color, fillColor: color, fillOpacity: 0.55, weight: 1.5 }}
            >
              {(p.label || p.value != null) && (
                <Popup>
                  {p.label ? <strong>{p.label}</strong> : null}
                  {p.value != null ? (
                    <div>{formatValue(p.value, options?.valueFormat)}</div>
                  ) : null}
                </Popup>
              )}
            </CircleMarker>
          ))}
        </MapContainer>
      </div>
    </div>
  );
}
