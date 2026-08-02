// web/next.config.ts
//
// PURPOSE:
//   Next.js configuration for the InsightX frontend.
//
// API + AUTH PROXY (DEVELOPMENT):
//   In dev, Next.js forwards /api/* requests to the FastAPI backend.
//   This keeps all cookies first-party on localhost:3000 — the BFF auth flow
//   relies on this: /api/auth/callback sets HttpOnly cookies via the proxy,
//   so subsequent /api/* calls carry them automatically.
//
//   The backend port is read from NEXT_PUBLIC_BASE_URL so the proxy stays in
//   sync with the URL that the browser uses for direct env-var-based calls.
//   Default: http://localhost:8091
//
//   Production: remove rewrites() — NGINX handles routing instead.
//
// allowedDevOrigins:
//   Permits the dev server to accept connections from a local network IP
//   (useful when developing on a VM or accessing from another device on LAN).

import type { NextConfig } from "next";

function isUrlLike(value: string | undefined): value is string {
  return !!value && /^https?:\/\//.test(value);
}

const backendOrigin = (
  isUrlLike(process.env.NEXT_PUBLIC_BASE_URL)
    ? process.env.NEXT_PUBLIC_BASE_URL
    : "http://localhost:8091"
).replace(/\/+$/, "");

const nextConfig: NextConfig = {
  // Required by the multi-stage Dockerfile — produces .next/standalone which
  // is a self-contained server bundle (no node_modules copy needed).
  output: "standalone",

  // Allow local-network access to the dev server (e.g. from a VM or phone)
  allowedDevOrigins: ["10.11.200.109", "localhost", "10.11.200.99"],

  // Forward /api/* → FastAPI backend, using NEXT_PUBLIC_BASE_URL both in
  // Docker and local dev (see backendOrigin above for how the Docker build
  // avoids baking a real address into the image).
  // Production with NGINX: remove this block — NGINX handles routing instead.
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${backendOrigin}/api/:path*`,
      },
      // NOTE: Socket.IO deliberately does NOT go through a rewrite here —
      // it connects straight to NEXT_PUBLIC_SOCKET_URL (see
      // config/url.config.ts's `socketURL` and lib/utils/socket.utils.ts).
      // Next.js rewrites proxy plain HTTP fine but do not reliably proxy a
      // WebSocket Upgrade handshake, which left the chat socket stuck
      // reconnecting forever in any deployment (e.g. Docker) where
      // NEXT_PUBLIC_BASE_URL points at this frontend's own origin.
    ];
  },
};

export default nextConfig;
