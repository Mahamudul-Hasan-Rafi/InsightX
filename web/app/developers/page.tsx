'use client';

/**
 * web/app/developers/page.tsx
 *
 * M11 — API Specifications, SDK & Widgets (Feature 107135, User Story 116901).
 *
 * Was a static mock (hardcoded API_KEYS/API_ENDPOINTS, no handlers on any
 * button). Now backed by /api/v1/admin/api-keys, with the API reference tab
 * documenting the real external surface.
 *
 * "REVEAL" IS GONE, DELIBERATELY
 * ──────────────────────────────
 * The mock had a Reveal button that toggled a hardcoded literal. It cannot
 * exist against the real backend: only a SHA-256 hash is stored, so no
 * endpoint can return the secret after creation — that is the security
 * property, not a limitation to work around. The raw key is shown once, in
 * CreateKeyModal, and the row now shows a permanent mask built from the
 * key_prefix/last_four the server does keep. The copy button copies the key's
 * public identifier (useful for matching a key against an audit log entry),
 * not the secret.
 *
 * Key management is admin-only server-side (require_role("insightx-admin")),
 * so the page renders an explanatory state for non-admins rather than a list
 * of failed requests.
 */

import { useState, useCallback, Suspense } from 'react';
import { useSearchParams, useRouter, usePathname } from 'next/navigation';
import useSWR from 'swr';
import Icon from '@/app/component/common/Icon';
import Spinner from '@/app/component/common/Spinner';
import CreateKeyModal from '@/app/component/developers/CreateKeyModal';
import ConfirmModal from '@/app/component/modal/ConfirmModal';
import { useAuth } from '@/app/component/auth/AuthProvider';
import { hasRole } from '@/lib/utils/roles.utils';
import { del, get } from '@/lib/utils/fetch.utils';
import { toast } from '@/lib/utils/toast.utils';
import {
  deleteApiKey,
  externalApiBase,
  externalApiDocs,
  getApiKeys,
} from '@/config/url.config';
import type {
  ApiKeyRecord,
  ApiKeyListResult,
} from '@/lib/types/interface/features/apiKey.interface';

/** The endpoints the external surface actually exposes (see external_api/router.py). */
const EXTERNAL_ENDPOINTS: { method: 'GET' | 'POST'; path: string; desc: string }[] = [
  {
    method: 'POST',
    path: '/{datasource_id}/query',
    desc: 'Ask a natural-language question. Returns SQL, columns, rows and a narrative.',
  },
  {
    method: 'GET',
    path: '/datasources',
    desc: 'List the datasources this key can query, with their default schema.',
  },
  {
    method: 'GET',
    path: '/health',
    desc: 'Check a key is valid and unrevoked without running a query.',
  },
];

/** Same relative-time shape used by the notifications drawer and version timeline. */
function timeAgo(iso: string | null): string {
  if (!iso) return 'never';
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return 'just now';
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} days ago`;
  return new Date(iso).toLocaleDateString();
}

function scopeLabel(scopes: string[]): string {
  if (scopes.length === 0) return 'No scopes';
  const canQuery = scopes.includes('nl_query:execute');
  const canList = scopes.includes('datasource:read');
  if (canQuery && canList) return 'Query · List sources';
  if (canQuery) return 'Query only';
  if (canList) return 'List sources only';
  return scopes.join(' · ');
}

// Split into an inner component + Suspense wrapper because useSearchParams()
// requires a Suspense boundary in the App Router — same shape as
// web/app/datasource/page.tsx and web/app/insight/page.tsx.
function DevelopersPageInner() {
  const { user } = useAuth();
  const isAdmin = hasRole(user.roles, 'insightx-admin');

  // Which tab you're on lives in the URL, so a refresh (or a shared link to
  // the API reference) doesn't silently bounce you back to Keys.
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const tab: 'keys' | 'docs' = searchParams.get('tab') === 'docs' ? 'docs' : 'keys';
  const setTab = useCallback(
    (next: 'keys' | 'docs') => {
      // replace, not push — flipping a tab shouldn't add a history entry the
      // user then has to Back through to leave the page.
      const qs = next === 'docs' ? '?tab=docs' : '';
      router.replace(`${pathname}${qs}`, { scroll: false });
    },
    [pathname, router],
  );
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<ApiKeyRecord | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const { data, error, isLoading, mutate } = useSWR<ApiKeyListResult>(
    isAdmin ? getApiKeys : null,
    get,
  );
  const keys = data?.items ?? [];

  async function handleRevoke(key: ApiKeyRecord) {
    setBusyId(key.id);
    try {
      await del(deleteApiKey(key.id));
      await mutate();
      toast.success(`"${key.name}" revoked. Calls using it now fail immediately.`);
    } catch (exc) {
      toast.error(exc instanceof Error ? exc.message : 'Could not revoke the key.');
    } finally {
      setBusyId(null);
      setRevoking(null);
    }
  }

  async function handleCopyIdentifier(key: ApiKeyRecord) {
    try {
      await navigator.clipboard.writeText(`${key.key_prefix}…${key.last_four}`);
      toast.success('Key identifier copied.');
    } catch {
      toast.error('Could not copy to clipboard.');
    }
  }

  return (
    <div className="page-inner fade-up">
      <div className="between" style={{ marginBottom: 8 }}>
        <div>
          <div className="eyebrow">Integrate</div>
          <h1 className="section-title" style={{ marginTop: 4 }}>Developers</h1>
        </div>
        {/* Points at the live Swagger UI for the external surface, which is
            generated from the route objects themselves and so can never drift
            from what the API actually does. */}
        <a
          className="btn btn-ghost"
          href={externalApiDocs}
          target="_blank"
          rel="noreferrer"
        >
          <Icon name="doc" size={15} /> Full reference
        </a>
      </div>
      <p className="muted" style={{ margin: '0 0 22px', fontSize: 14, maxWidth: 620 }}>
        Generate insights programmatically with the InsightX REST API. Authenticate with a secret key
        and the same annotated schema your team uses in chat.
      </p>

      <div className="tabs">
        <button className={'tab' + (tab === 'keys' ? ' active' : '')} onClick={() => setTab('keys')}>
          API keys
        </button>
        <button className={'tab' + (tab === 'docs' ? ' active' : '')} onClick={() => setTab('docs')}>
          API reference
        </button>
      </div>

      {tab === 'keys' ? (
        !isAdmin ? (
          <div className="empty-state">
            <div className="es-ic"><Icon name="lock" size={22} /></div>
            <h3>Administrators only</h3>
            <p>
              API keys grant programmatic access to this workspace&apos;s data, so
              only users with the <b>insightx-admin</b> role can view or create
              them. The API reference tab is available to everyone.
            </p>
          </div>
        ) : (
          <>
            <div className="card" style={{ marginBottom: 18 }}>
              <div className="card-head">
                <Icon name="key" size={17} style={{ color: 'var(--accent-text)' }} />
                <div>
                  <h3>Secret keys</h3>
                  <div className="sub">Keep these private. Treat them like database passwords.</div>
                </div>
                <button
                  className="btn btn-primary btn-sm"
                  style={{ marginLeft: 'auto' }}
                  onClick={() => setCreating(true)}
                >
                  <Icon name="plus" size={13} /> Create key
                </button>
              </div>

              {isLoading && !data && (
                <div
                  className="faint"
                  style={{ padding: 20, fontSize: 13, display: 'flex', alignItems: 'center' }}
                >
                  <Spinner size={13} />
                  Loading keys…
                </div>
              )}
              {error && !isLoading && (
                <div style={{ padding: 20, fontSize: 13, color: 'var(--danger)' }}>
                  ⚠ Could not load API keys.
                </div>
              )}
              {!isLoading && !error && keys.length === 0 && (
                <div className="faint" style={{ padding: 20, fontSize: 13 }}>
                  No API keys yet. Create one to let an external application query
                  this workspace.
                </div>
              )}

              {keys.map((k) => (
                <div
                  className="key-row"
                  key={k.id}
                  style={k.is_active ? undefined : { opacity: 0.55 }}
                >
                  <div className="key-ic"><Icon name="key" /></div>
                  <div className="key-meta">
                    <b style={k.is_active ? undefined : { textDecoration: 'line-through' }}>
                      {k.name}
                    </b>
                    <div className="key-token">
                      {k.key_prefix}••••••••{k.last_four}
                    </div>
                  </div>
                  <div style={{ textAlign: 'right', fontSize: 11.5 }} className="faint">
                    <div>
                      {k.is_active
                        ? scopeLabel(k.scopes)
                        : <span className="pill pill-red" style={{ fontSize: 10 }}>Revoked</span>}
                    </div>
                    <div style={{ marginTop: 2 }}>
                      {k.is_active
                        ? `Last used ${timeAgo(k.last_used_at)}`
                        : `Revoked ${timeAgo(k.revoked_at)}`}
                    </div>
                  </div>
                  <button
                    className="icon-btn"
                    title="Copy key identifier"
                    onClick={() => handleCopyIdentifier(k)}
                  >
                    <Icon name="copy" size={15} />
                  </button>
                  <button
                    className="icon-btn"
                    title={k.is_active ? 'Revoke' : 'Already revoked'}
                    disabled={!k.is_active || busyId === k.id}
                    onClick={() => setRevoking(k)}
                    style={!k.is_active ? { opacity: 0.4, cursor: 'not-allowed' } : undefined}
                  >
                    <Icon name="trash" size={15} />
                  </button>
                </div>
              ))}
            </div>

            <div className="card card-pad row" style={{ gap: 13, alignItems: 'flex-start' }}>
              <Icon name="shield" size={18} style={{ color: 'var(--warn)', marginTop: 1, flexShrink: 0 }} />
              <div>
                <b style={{ fontSize: 13.5 }}>Rotate keys regularly</b>
                <p className="muted" style={{ margin: '3px 0 0', fontSize: 13 }}>
                  For compliance, production keys should be rotated every 90 days.
                  Revoking a key takes effect immediately. A key&apos;s secret is
                  shown only once when it is created and is never recoverable
                  afterwards — to rotate, create the replacement first, switch
                  your application over, then revoke the old key.
                </p>
              </div>
            </div>
          </>
        )
      ) : (
        <>
          <div className="card" style={{ marginBottom: 18 }}>
            <div className="card-head">
              <Icon name="developers" size={17} style={{ color: 'var(--accent-text)' }} />
              <h3>Endpoints</h3>
              <span className="pill mono" style={{ marginLeft: 'auto', fontSize: 11 }}>
                {externalApiBase}
              </span>
            </div>
            {EXTERNAL_ENDPOINTS.map((e) => (
              <div className="endpoint-row" key={e.method + e.path}>
                <span className={`method ${e.method.toLowerCase()}`}>{e.method}</span>
                <span className="endpoint-path">{e.path}</span>
                <span className="endpoint-desc">{e.desc}</span>
              </div>
            ))}
          </div>

          <div className="card card-pad row" style={{ gap: 13, alignItems: 'flex-start', marginBottom: 18 }}>
            <Icon name="lock" size={18} style={{ color: 'var(--accent-text)', marginTop: 1, flexShrink: 0 }} />
            <div>
              <b style={{ fontSize: 13.5 }}>Authentication</b>
              <p className="muted" style={{ margin: '3px 0 0', fontSize: 13 }}>
                Send your secret key in an <span className="mono">X-API-Key</span>{' '}
                header — not an <span className="mono">Authorization</span> bearer
                token, which is reserved for signed-in InsightX users. Requests
                are rate limited per key; exceeding the limit returns{' '}
                <span className="mono">429</span>. Generated SQL is always
                read-only.
              </p>
            </div>
          </div>

          <h3 style={{ fontSize: 14, margin: '0 0 11px', color: 'var(--text-muted)' }}>Example request</h3>
          <div className="code-sample">
            <pre>
              <span className="cc"># Ask a question against a registered datasource</span>{'\n'}
              {`curl ${externalApiBase}/{datasource_id}/query \\\n`}
              {'  -H '}<span className="cs">&quot;X-API-Key: ix_live_…&quot;</span>{' \\\n'}
              {'  -H '}<span className="cs">&quot;Content-Type: application/json&quot;</span>{' \\\n'}
              {'  -d '}<span className="cs">{"'{ \"schema_name\": \"public\","}</span>{'\n'}
              {'       '}<span className="cs">{"\"question\": \"Top branches by deposit growth in Q1 2026\" }'"}</span>
            </pre>
          </div>
        </>
      )}

      {creating && (
        <CreateKeyModal
          onClose={() => setCreating(false)}
          onCreated={() => mutate()}
        />
      )}

      {revoking && (
        <ConfirmModal
          title="Revoke this key?"
          message={
            <>
              Any application using <b>{revoking.name}</b> will start failing
              immediately. This cannot be undone — the key stays listed as
              revoked for the audit record, but it can never be reactivated.
            </>
          }
          confirmLabel="Revoke key"
          variant="danger"
          onConfirm={() => handleRevoke(revoking)}
          onCancel={() => setRevoking(null)}
        />
      )}
    </div>
  );
}

export default function DevelopersPage() {
  return (
    <Suspense fallback={<div className="page-inner" />}>
      <DevelopersPageInner />
    </Suspense>
  );
}
