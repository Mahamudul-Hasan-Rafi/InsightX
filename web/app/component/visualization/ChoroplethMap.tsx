'use client';
/**
 * ChoroplethMap — region-shaded map via react-simple-maps (spec §4.12,
 * mode="choropleth"). Each geography is matched to a region value by `idKey`
 * (default "properties.id") and filled along a low→high colour ramp derived
 * from the platform accent (or options.colors [low, high]).
 *
 * The caller supplies `geoUrl` (a TopoJSON/GeoJSON URL or inline object) — the
 * component stays data-agnostic and reusable for any geography.
 */
import { useMemo } from 'react';
import { ComposableMap, Geographies, Geography } from 'react-simple-maps';
import type { ChoroplethMapData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { useThemeColors } from '@/hooks/useThemeColors';
import { formatValue } from './format';
import { VizEmpty, VizError } from './VizStates';

/** Read a dotted path (e.g. "properties.id") off an arbitrary object. */
function getByPath(obj: unknown, path: string): unknown {
  return path.split('.').reduce<unknown>((acc, key) => {
    if (acc && typeof acc === 'object') return (acc as Record<string, unknown>)[key];
    return undefined;
  }, obj);
}

/** Parse "rgb(r, g, b)" / "#rgb" into [r,g,b] for interpolation. */
function toRgb(color: string): [number, number, number] {
  const m = color.match(/rgba?\(([^)]+)\)/i);
  if (m) {
    const [r, g, b] = m[1].split(',').map((n) => parseInt(n, 10));
    return [r, g, b];
  }
  if (color.startsWith('#')) {
    const h = color.slice(1);
    const f = h.length === 3 ? h.split('').map((c) => c + c).join('') : h;
    return [parseInt(f.slice(0, 2), 16), parseInt(f.slice(2, 4), 16), parseInt(f.slice(4, 6), 16)];
  }
  return [63, 111, 224];
}

export default function ChoroplethMap({
  title,
  data,
  options,
}: VizComponentProps<ChoroplethMapData>) {
  const theme = useThemeColors();

  const valid = data && Array.isArray(data.regions) && data.geoUrl != null;
  const idKey = data?.idKey ?? 'properties.id';

  // Value lookup + min/max for the colour ramp.
  const { valueById, min, max } = useMemo(() => {
    const map = new Map<string, number>();
    let lo = Infinity;
    let hi = -Infinity;
    (data?.regions ?? []).forEach((r) => {
      map.set(String(r.id), r.value);
      if (r.value < lo) lo = r.value;
      if (r.value > hi) hi = r.value;
    });
    return { valueById: map, min: lo, max: hi };
  }, [data?.regions]);

  // Colour ramp endpoints: options.colors [low, high] or a light→accent ramp.
  const [lowColor, highColor] = useMemo(() => {
    const o = Array.isArray(options?.colors) ? options?.colors : undefined;
    return [o?.[0] ?? theme.alpha(theme.accent, 0.12), o?.[1] ?? theme.accent];
  }, [options?.colors, theme]);

  const fillFor = (value: number | undefined): string => {
    if (value == null || !isFinite(min) || max === min) return theme.surface2;
    const t = (value - min) / (max - min);
    const a = toRgb(lowColor);
    const b = toRgb(highColor);
    const mix = a.map((c, i) => Math.round(c + (b[i] - c) * t));
    return `rgb(${mix[0]}, ${mix[1]}, ${mix[2]})`;
  };

  if (!valid) return <VizError message="Choropleth needs a geoUrl and a regions array" />;
  if (data.regions.length === 0) return <VizEmpty />;

  const height = options?.height ?? 320;

  return (
    <div className="viz-map">
      <div style={{ width: '100%' }} role="img" aria-label={title}>
        <ComposableMap
          projectionConfig={
            (options?.projectionConfig as Record<string, unknown>) ?? undefined
          }
          style={{ width: '100%', height }}
        >
          <Geographies geography={data.geoUrl as string | Record<string, unknown>}>
            {({ geographies }: { geographies: Array<Record<string, unknown>> }) =>
              geographies.map((geo) => {
                const id = String(getByPath(geo, idKey) ?? '');
                const value = valueById.get(id);
                return (
                  <Geography
                    // eslint-disable-next-line @typescript-eslint/no-explicit-any
                    key={(geo as any).rsmKey}
                    // eslint-disable-next-line @typescript-eslint/no-explicit-any
                    geography={geo as any}
                    fill={fillFor(value)}
                    stroke={theme.surface}
                    strokeWidth={0.5}
                    style={{
                      default: { outline: 'none' },
                      hover: { outline: 'none', fill: theme.accent, opacity: 0.85 },
                      pressed: { outline: 'none' },
                    }}
                  />
                );
              })
            }
          </Geographies>
        </ComposableMap>
      </div>

      {/* Colour-scale legend */}
      <div className="viz-choropleth-legend">
        <span>{formatValue(min, options?.valueFormat ?? 'compact')}</span>
        <span
          className="viz-choropleth-scale"
          style={{ background: `linear-gradient(90deg, ${lowColor}, ${highColor})` }}
          aria-hidden="true"
        />
        <span>{formatValue(max, options?.valueFormat ?? 'compact')}</span>
        {data.valueLabel ? <span style={{ marginLeft: 4 }}>· {data.valueLabel}</span> : null}
      </div>
    </div>
  );
}
