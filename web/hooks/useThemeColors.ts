'use client';
/**
 * useThemeColors — React hook exposing the platform palette to chart components.
 *
 * On the server / first client paint it returns the FALLBACK constants so
 * markup is stable (no hydration mismatch). After mount it resolves the real
 * CSS-token values and re-renders once. It also re-resolves when the OS colour
 * scheme flips, so charts follow a future dark theme automatically.
 */
import { useEffect, useState } from 'react';
import {
  FALLBACK,
  buildThemeColors,
  resolveThemeColors,
  type ThemeColors,
} from '@/app/component/visualization/theme';

export function useThemeColors(): ThemeColors {
  // Deterministic first render (matches SSR) → resolved values after mount.
  const [base, setBase] = useState(() => ({ ...FALLBACK }));

  useEffect(() => {
    const apply = () => setBase(resolveThemeColors());
    apply();

    // Follow system light/dark changes.
    const mq = window.matchMedia?.('(prefers-color-scheme: dark)');
    mq?.addEventListener?.('change', apply);
    return () => mq?.removeEventListener?.('change', apply);
  }, []);

  return buildThemeColors(base);
}

/**
 * Resolve the effective series palette for a chart: caller-supplied
 * `options.colors` wins; otherwise the platform default (--c1..--c5).
 */
export function usePalette(
  theme: ThemeColors,
  override?: string[] | Record<string, string>,
): string[] {
  if (Array.isArray(override) && override.length) return override;
  return theme.palette;
}
