#!/usr/bin/env node
// web/scripts/inject-runtime-env.ts
//
// PURPOSE:
//   Rewrites the placeholder tokens web/Dockerfile bakes into the compiled
//   output back into real NEXT_PUBLIC_* values, using THIS container's
//   actual environment. Runs once, immediately before `node server.js`
//   starts (see the runner stage CMD in web/Dockerfile).
//
// WHY THIS EXISTS:
//   Next.js inlines `process.env.NEXT_PUBLIC_*` into the browser bundle as a
//   literal string at `next build` time — there is no way for browser code
//   to read a live environment variable (see config/url.config.ts's
//   requireEnv() comment). That normally means a separate image per
//   deployment target. Instead, the Dockerfile bakes a fixed placeholder
//   token (not a real URL) so the SAME built image works everywhere; this
//   script does a plain text find-and-replace of that token across the
//   built output, substituting in the real value from the environment the
//   container was actually started with (docker-compose's
//   `env_file: ./web/.env` + `environment:`).
//
// SCOPE: only web/config/url.config.ts's two NEXT_PUBLIC_* exports need
// this — deliberately not a generic N-variable system.

import * as fs from "node:fs";
import * as path from "node:path";

interface PlaceholderConfig {
  envVar: string;
  required: boolean;
}

// Must match the placeholder ENV values web/Dockerfile's builder stage sets
// before `npm run build`.
const PLACEHOLDERS: Record<string, PlaceholderConfig> = {
  __RUNTIME_NEXT_PUBLIC_BASE_URL__: {
    envVar: "NEXT_PUBLIC_BASE_URL",
    // Mirrors config/url.config.ts's requireEnv(): fail loudly at container
    // start rather than silently serve a browser bundle with a dead URL.
    required: true,
  },
  __RUNTIME_NEXT_PUBLIC_SOCKET_URL__: {
    envVar: "NEXT_PUBLIC_SOCKET_URL",
    // Optional — config/url.config.ts falls back to baseURL when unset via
    // `process.env.NEXT_PUBLIC_SOCKET_URL || baseURL`. Substituting an
    // empty string (rather than skipping the replace) preserves that
    // fallback: `"" || baseURL` still evaluates correctly when the browser
    // actually runs the code.
    required: false,
  },
};

// .next/static (browser bundle) and .next/server (SSR-rendered chunks +
// any statically prerendered HTML/RSC output) can both contain inlined
// references — server components import the same config/url.config.ts.
// public/ is binary static assets only, never inlined env references.
const TARGET_DIR = path.join(__dirname, "..", ".next");

// Everything else under .next (js, json, html, rsc, map, ...) is text and
// cheap enough to just check for the placeholder.
const SKIP_EXTENSIONS = new Set([
  ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".avif",
  ".woff", ".woff2", ".ttf", ".eot",
]);

function collectFiles(dir: string, out: string[] = []): string[] {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      collectFiles(full, out);
    } else if (!SKIP_EXTENSIONS.has(path.extname(entry.name))) {
      out.push(full);
    }
  }
  return out;
}

function resolveReplacements(): Record<string, string> {
  const replacements: Record<string, string> = {};
  for (const [placeholder, { envVar, required }] of Object.entries(PLACEHOLDERS)) {
    const value = process.env[envVar] || "";
    if (required && !value) {
      console.error(
        `[inject-runtime-env] Missing required environment variable ${envVar}. ` +
        `Set it in web/.env (see web/.env.example) or the container's environment.`,
      );
      process.exit(1);
    }
    // JSON.stringify then strip the outer quotes: a properly JS-escaped
    // inner string, safe to splice into the existing string literal in the
    // compiled output (the surrounding quotes are untouched) without
    // breaking syntax even if the value itself contains special characters.
    replacements[placeholder] = JSON.stringify(value).slice(1, -1);
  }
  return replacements;
}

function main(): void {
  if (!fs.existsSync(TARGET_DIR)) {
    console.error(`[inject-runtime-env] ${TARGET_DIR} not found — nothing to do.`);
    return;
  }

  const replacements = resolveReplacements();
  const files = collectFiles(TARGET_DIR);
  let changedCount = 0;

  for (const file of files) {
    let original: string;
    try {
      original = fs.readFileSync(file, "utf8");
    } catch {
      continue; // not a text file — nothing to substitute
    }

    let updated = original;
    for (const [placeholder, value] of Object.entries(replacements)) {
      if (updated.includes(placeholder)) {
        updated = updated.split(placeholder).join(value);
      }
    }

    if (updated !== original) {
      fs.writeFileSync(file, updated, "utf8");
      changedCount++;
    }
  }

  console.log(`[inject-runtime-env] Injected runtime env into ${changedCount} file(s).`);
}

main();
