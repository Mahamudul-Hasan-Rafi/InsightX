/**
 * theme.ts — bridge between the platform's CSS design tokens and Chart.js.
 *
 * WHY THIS EXISTS: Chart.js draws to a <canvas>, and canvas fill/stroke styles
 * cannot read CSS custom properties (`var(--c1)` is meaningless to a canvas).
 * So at runtime we resolve each design token to a concrete `rgb(...)` string by
 * letting the browser compute it, then hand those strings to Chart.js.
 *
 * The token list intentionally mirrors the semantic aliases in
 * `web/app/design.css`, which in turn resolve to the brand tokens in
 * `web/app/globals.css` — the single source of truth for every colour.
 * Nothing here needs editing to re-theme: the values are READ from the live
 * CSS at runtime. The FALLBACK map below is the one exception and exists
 * only for the SSR/first-paint frame.
 */

/** Logical names the components ask for → the CSS var they map to. */
export const TOKEN_VARS = {
  c1: '--c1',
  c2: '--c2',
  c3: '--c3',
  c4: '--c4',
  c5: '--c5',
  c6: '--c6',
  c7: '--c7',
  text: '--text',
  textMuted: '--text-muted',
  textFaint: '--text-faint',
  border: '--border',
  borderSoft: '--border-soft',
  surface: '--surface',
  surface2: '--surface-2',
  success: '--success',
  warn: '--warn',
  danger: '--danger',
  slate: '--slate',
  accent: '--accent',
} as const;

export type TokenName = keyof typeof TOKEN_VARS;
export type ThemeColors = Record<TokenName, string> & {
  /** Ordered default series palette (c1..c7). */
  palette: string[];
  /** Add an alpha channel to any resolved rgb() string. */
  alpha: (color: string, a: number) => string;
};

/**
 * SSR / first-paint fallbacks — a flattened SNAPSHOT of the brand tokens in
 * `globals.css`, needed because `getComputedStyle` does not exist on the
 * server and a chart must render *something* on the first frame.
 *
 * These are the only hard-coded colours left in the frontend, and they are
 * deliberately not load-bearing: `resolveThemeColors()` overwrites every one
 * of them the moment the component mounts, so a stale entry costs at most a
 * single frame of the wrong tint — never a permanently off-brand chart.
 * Still, if you change a brand seed in globals.css, refresh these to match.
 */
export const FALLBACK: Record<TokenName, string> = {
  // Series palette: blue/gray alternating by lightness (globals.css block 7).
  c1: '#2062af', // blue-600
  c2: '#89b8f2', // blue-300
  c3: '#5c6472', // gray-700
  c4: '#002654', // blue-900
  c5: '#4082d0', // blue-500
  c6: '#a3a8b0', // gray-500
  c7: '#333c4c', // gray-800
  text: '#1c2637', // gray-900
  textMuted: '#5c6472', // gray-700
  textFaint: '#848b95', // gray-600
  border: '#d7dadd', // gray-300
  borderSoft: '#e8e9eb', // gray-200
  surface: '#ffffff',
  surface2: '#f2f3f4', // gray-100
  success: '#0f7a4e',
  warn: '#8f6210',
  danger: '#b42318',
  slate: '#5c6472',
  accent: '#2062af',
};

/**
 * Turn a color string into an alpha variant.
 * Handles `rgb(r, g, b)` (what getComputedStyle returns) and `#rrggbb`.
 */
export function withAlpha(color: string, a: number): string {
  const rgb = color.match(/rgba?\(([^)]+)\)/i);
  if (rgb) {
    const parts = rgb[1].split(',').map((p) => p.trim());
    return `rgba(${parts[0]}, ${parts[1]}, ${parts[2]}, ${a})`;
  }
  if (color.startsWith('#')) {
    const hex = color.slice(1);
    const full = hex.length === 3 ? hex.split('').map((c) => c + c).join('') : hex;
    const r = parseInt(full.slice(0, 2), 16);
    const g = parseInt(full.slice(2, 4), 16);
    const b = parseInt(full.slice(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${a})`;
  }
  return color; // unknown format — return as-is
}

/**
 * Normalize any browser-renderable CSS color to a concrete `rgb()`/`rgba()`
 * string by painting it into a 1x1 canvas and reading the pixel back.
 *
 * WHY: `design.css` tokens are authored in `oklch(...)`. Modern Chromium
 * serializes `getComputedStyle().color` back out AS oklch() (it no longer
 * downgrades wide-gamut CSS Color 4 values to rgb()). `@kurkle/color` — the
 * colour engine Chart.js and chartjs-chart-sankey use for animation
 * interpolation and alpha blending — has no oklch() parser, so handing it an
 * oklch string leaves its internal `_rgb` unset; the next `.alpha()`/`.mix()`
 * call then throws (`Cannot set properties of undefined (setting 'a')`).
 * Reading the color back from canvas pixel data sidesteps string parsing
 * entirely and always yields an 8-bit sRGB value every color engine accepts.
 */
function toRgbString(cssColor: string, ctx: CanvasRenderingContext2D | null): string {
  if (!ctx) return cssColor;
  ctx.clearRect(0, 0, 1, 1);
  ctx.fillStyle = cssColor;
  ctx.fillRect(0, 0, 1, 1);
  const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data;
  return a < 255 ? `rgba(${r}, ${g}, ${b}, ${(a / 255).toFixed(3)})` : `rgb(${r}, ${g}, ${b})`;
}

/**
 * Resolve all tokens to concrete rgb() strings via a hidden probe element.
 * Runs only in the browser; returns FALLBACK on the server.
 */
export function resolveThemeColors(): Record<TokenName, string> {
  if (typeof document === 'undefined') return { ...FALLBACK };

  // One probe reused for every token keeps layout thrash to a minimum.
  const probe = document.createElement('span');
  probe.style.cssText = 'position:absolute;visibility:hidden;pointer-events:none;';
  document.body.appendChild(probe);

  const canvas = document.createElement('canvas');
  canvas.width = 1;
  canvas.height = 1;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });

  const out = {} as Record<TokenName, string>;
  (Object.keys(TOKEN_VARS) as TokenName[]).forEach((name) => {
    probe.style.color = `var(${TOKEN_VARS[name]})`;
    const computed = getComputedStyle(probe).color;
    out[name] = computed && computed !== '' ? toRgbString(computed, ctx) : FALLBACK[name];
  });

  document.body.removeChild(probe);
  return out;
}

/** Build the full ThemeColors object (adds palette + alpha helper). */
export function buildThemeColors(base: Record<TokenName, string>): ThemeColors {
  return {
    ...base,
    palette: [base.c1, base.c2, base.c3, base.c4, base.c5, base.c6, base.c7],
    alpha: withAlpha,
  };
}

/**
 * Resolve a semantic color name used in payloads (e.g. gauge thresholds).
 * Accepts a token name (danger|warn|success|accent|slate|c1..c7) or any raw CSS color.
 */
export function resolveSemantic(name: string, theme: ThemeColors): string {
  if (name in theme && typeof (theme as Record<string, unknown>)[name] === 'string') {
    return (theme as Record<string, string>)[name];
  }
  return name; // already a CSS color
}
