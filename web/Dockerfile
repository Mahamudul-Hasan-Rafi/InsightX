FROM node:22-slim AS deps

WORKDIR /app

COPY package.json ./
RUN npm install --legacy-peer-deps

# ── Stage 2: build ──────────────────────────────────────────────────────────
FROM node:22-slim AS builder

WORKDIR /app

COPY --from=deps /app/node_modules ./node_modules
COPY . .

# NEXT_PUBLIC_BASE_URL / NEXT_PUBLIC_SOCKET_URL get inlined into the browser
# bundle by `next build` below — there is no way around that for browser
# code (see web/config/url.config.ts). Baking a fixed placeholder token here
# instead of a real, environment-specific URL means this image needs NO
# build-time input and can be built once and reused across environments —
# scripts/inject-runtime-env.ts swaps these tokens for the real values from
# THIS container's actual environment, once, right before the server starts
# (see the runner stage's CMD below).
ENV NEXT_PUBLIC_BASE_URL=__RUNTIME_NEXT_PUBLIC_BASE_URL__
ENV NEXT_PUBLIC_SOCKET_URL=__RUNTIME_NEXT_PUBLIC_SOCKET_URL__

RUN npm run build

# Compile the typed startup utility to plain CommonJS for the minimal runtime
# image. The runner does not include TypeScript or development dependencies.
RUN npx tsc scripts/inject-runtime-env.ts \
    --outDir .runtime-scripts \
    --module commonjs \
    --moduleResolution node \
    --target ES2022 \
    --esModuleInterop \
    --skipLibCheck

# ── Stage 3: runtime ────────────────────────────────────────────────────────
FROM node:22-slim AS runner

WORKDIR /app

ENV NODE_ENV=production
ENV PORT=5500
ENV HOSTNAME="0.0.0.0"

RUN groupadd --gid 1001 --system nodejs \
    && useradd  --uid 1001 --system --gid nodejs nextjs


COPY --from=builder /app/public                          ./public
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static     ./.next/static
COPY --from=builder --chown=nextjs:nodejs /app/.runtime-scripts/inject-runtime-env.js ./scripts/inject-runtime-env.js

USER nextjs

EXPOSE 5500

# Swap the placeholder tokens baked in at build time for this container's
# real NEXT_PUBLIC_* values, then start the server. See
# scripts/inject-runtime-env.ts for why this step exists.
CMD ["sh", "-c", "node scripts/inject-runtime-env.js && node server.js"]
