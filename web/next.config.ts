// web/next.config.ts
//
// PURPOSE:
//   Next.js configuration for the InsightX frontend.
//
// API PROXY (DEVELOPMENT):
//   In dev, Next.js forwards /api/* requests to the FastAPI backend on :8000.
//   This avoids CORS issues and matches production behaviour where a reverse
//   proxy (NGINX) handles routing at the network level.
//   Remove the rewrites() block if you handle this at NGINX in dev too.
//
// allowedDevOrigins:
//   Permits the dev server to accept connections from a local network IP
//   (useful when developing on a VM or accessing from another device on LAN).

import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Allow local-network access to the dev server (e.g. from a VM or phone)
  allowedDevOrigins: ["10.11.200.99"],

  // Forward /api/* → FastAPI on :8000 in development
  // Production: remove this — NGINX handles the routing instead
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: "http://localhost:8000/api/:path*",
      },
    ];
  },
};

export default nextConfig;
