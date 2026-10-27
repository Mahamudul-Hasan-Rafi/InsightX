// web/next.config.ts
//
// PURPOSE:
//   Next.js configuration for the InsightX frontend.

import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // The repository also has a root yarn.lock. Keep Turbopack's module graph
  // anchored to this app and its package-lock.json instead of inferring the
  // parent directory as a second workspace.
  turbopack: {
    root: __dirname,
  },

  // Required by the multi-stage Dockerfile — produces .next/standalone which
  // is a self-contained server bundle (no node_modules copy needed).
  output: "standalone",

  // Allow local-network access to the dev server (e.g. from a VM or phone)
  allowedDevOrigins: ["10.11.200.109", "localhost", "10.11.200.99"],
};

export default nextConfig;
