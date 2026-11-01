import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    // vega-lite globally patches Set.prototype.toJSON when it is evaluated.
    // A static import anywhere in a page's module graph makes the Next.js
    // server evaluate it during SSR, which corrupts every Set in React's RSC
    // payload for the rest of the process ("Set objects are not supported").
    // Only `import type` (erased at compile time) and a lazy `await import()`
    // inside browser-only code are allowed — see
    // lib/utils/chart-image.utils.ts::renderSpecToPngBlob.
    rules: {
      "@typescript-eslint/no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              group: ["vega", "vega-lite", "vega-embed", "vega-*", "vega/*", "vega-lite/*"],
              allowTypeImports: true,
              message:
                "vega patches Set.prototype.toJSON globally and breaks RSC serialization if the server evaluates it. Use `import type`, or `await import()` inside browser-only code.",
            },
          ],
        },
      ],
    },
  },
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
  ]),
]);

export default eslintConfig;
