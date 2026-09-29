'use client';

// BFF Authorization Code + PKCE S256 flow.
//
// Authentication is entirely server-driven:
//   1. This component calls GET /api/auth/me (credentials: include).
//   2. If 401 → redirect browser to GET /api/auth/login (backend starts PKCE flow).
//   3. After Keycloak callback, backend opens a server-side session, sets an
//      opaque HttpOnly `insightx_session` cookie and redirects back here.
//   4. /me is called again and returns the decoded identity — now we render children.
//
// Tokens never touch JavaScript — or the browser at all: they stay on the
// server, keyed by the session cookie. (They used to BE the cookies, which
// broke for users with many table roles: an access token over 4 KB is
// silently dropped by the browser, and step 2 then looped forever. The
// redirect in step 2 is now also loop-guarded — see redirectToLogin().)
//
// PUBLIC-PATH BYPASS
// ──────────────────
// M6 — Export Insight (Feature 107130, Stories 115259 + 115260): the
// /share/{token} and /embed/{token} routes are viewable by people with no
// InsightX account. If those routes hit the redirect above they'd bounce to a
// Keycloak login screen, defeating the whole point.
//
// So when the current path matches a prefix in `PUBLIC_PATH_PREFIXES`
// (lib/utils/public-paths.ts — one edit point, keep it short), this component
// skips the /me check entirely and renders children immediately. Crucially it
// ALSO does not install an AuthContext, which means any accidental
// `useAuth()` call from a public page throws loudly at render — the correct
// fail-loud posture, so a page that shouldn't reveal identity can't
// accidentally do so through a stale hook.
//
// Do NOT widen the check to arbitrary URL patterns or make it toggleable at
// runtime. Its whole safety story is that the prefix list is a compile-time
// constant reviewers can grep in one place.

import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { usePathname } from 'next/navigation';

import { getAuthLogin, getAuthLogout, getAuthMe } from '@/config/url.config';
import { isPublicPath } from '@/lib/utils/public-paths';
import {
  redirectToLogin,
  refreshAccessToken,
  resetLoginRedirectGuard,
} from '@/lib/utils/auth-fetch.utils';

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface AuthUser {
  sub?: string;
  username?: string;
  name?: string;
  given_name?: string;
  email?: string;
  roles?: string[];
  tenant_id?: string;
}

interface AuthContextValue {
  user: AuthUser;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

/** What the full-page error shows when sign-in can't complete. */
interface AuthFailure {
  title: string;
  message: string;
  /** Show "Try again" / "Sign out" — only useful when Keycloak is reachable. */
  offerRetry: boolean;
}

// Shown when redirectToLogin() refuses because the tab has already bounced
// through Keycloak repeatedly without ending up with a valid session.
// "Sign out" matters here: Keycloak's SSO session is what keeps silently
// re-signing the same account in, so ending it is how a user switches to a
// different account (or forces a clean login) from this dead end.
const LOGIN_LOOP_FAILURE: AuthFailure = {
  title: 'Sign-in could not be completed',
  message:
    'Your account was signed in, but the session could not be established, so we stopped ' +
    'retrying automatically. Try again, or sign out to use a different account. If this keeps ' +
    'happening, contact your administrator.',
  offerRetry: true,
};

const UNREACHABLE_FAILURE: AuthFailure = {
  title: 'Sign-in unavailable',
  message: 'Could not reach the authentication server. Please try refreshing.',
  offerRetry: false,
};

// ---------------------------------------------------------------------------
// Provider
// ---------------------------------------------------------------------------

export default function AuthProvider({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const publicPath = isPublicPath(pathname);

  const [user, setUser] = useState<AuthUser | null>(null);
  const [failed, setFailed] = useState<AuthFailure | null>(null);
  // Guards against React StrictMode's dev-only double-invoke of effects.
  // Without this, /api/auth/me can fire twice on mount; if both see no
  // session, both redirect to /api/auth/login — and since each /login call
  // generates a fresh state/PKCE pair (overwriting the cookie from the other
  // in-flight call), the callback's state check fails even on a clean login.
  const checkStarted = useRef(false);

  useEffect(() => {
    // Public pages must never trigger a Keycloak redirect. Skipping the /me
    // call is what makes anonymous share/embed views actually work.
    if (publicPath) return;
    if (checkStarted.current) return;
    checkStarted.current = true;

    // Bounded via AbortController — this is the one fetch in the app that
    // bypasses authFetch's built-in resilience, so it needs its own timeout.
    // Without one, a stalled request (proxy hiccup, slow Keycloak JWKS
    // lookup, dropped connection with no RST) never resolves OR rejects,
    // `user` stays null forever, and this component — which wraps the
    // ENTIRE app — is stuck rendering "Signing you in…" on every route with
    // no way out. That's what a reported "the page freezes on refresh" bug
    // turned out to be: not a hung render loop, a promise that never settles.
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15_000);

    fetch(getAuthMe, { credentials: 'include', signal: controller.signal })
      .then(async (res) => {
        if (res.status === 401) {
          // Try a silent refresh BEFORE bouncing to Keycloak. /me now verifies
          // the access token properly (it used to accept an expired one), so an
          // ordinary expiry lands here on every reload — and the refresh_token
          // cookie outlives the access_token precisely so that case costs a
          // token rotation, not a full redirect. Shares authFetch's promise, so
          // a concurrent 401 elsewhere does not trigger a second rotation.
          const refreshed = await refreshAccessToken();
          if (refreshed) {
            const retry = await fetch(getAuthMe, {
              credentials: 'include',
              signal: controller.signal,
            });
            if (retry.ok) {
              setUser(await retry.json());
              return;
            }
          }
          // Refresh token itself is gone/expired/revoked — genuinely signed out.
          // redirectToLogin() refuses if this tab is already looping through
          // Keycloak; show why instead of bouncing forever.
          if (!redirectToLogin()) {
            setFailed(LOGIN_LOOP_FAILURE);
          }
          return;
        }
        if (!res.ok) {
          throw new Error(`Auth check returned HTTP ${res.status}`);
        }
        setUser(await res.json());
      })
      .catch((err) => {
        console.error('[auth] Could not reach auth service:', err);
        setFailed(UNREACHABLE_FAILURE);
      })
      .finally(() => clearTimeout(timeout));
  }, [publicPath]);

  // Public route — render bare, with NO AuthContext.Provider around it. That
  // is deliberate: any `useAuth()` call from a public page throws, which is
  // the correct fail-loud behaviour (see the module docstring).
  if (publicPath) {
    return <>{children}</>;
  }

  if (failed) {
    return (
      <div style={fullscreen}>
        <div style={{ textAlign: 'center', maxWidth: 440, padding: '0 16px' }}>
          <p style={{ fontWeight: 700, marginBottom: 6 }}>{failed.title}</p>
          <p style={{ opacity: 0.7, fontSize: 13 }}>{failed.message}</p>
          {failed.offerRetry && (
            <div style={{ display: 'flex', gap: 8, justifyContent: 'center', marginTop: 16 }}>
              {/* Both are deliberate user actions, so they clear the loop
                  guard first — otherwise the guard would block them too. */}
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => {
                  resetLoginRedirectGuard();
                  window.location.href = getAuthLogin;
                }}
              >
                Try again
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => {
                  resetLoginRedirectGuard();
                  window.location.href = getAuthLogout;
                }}
              >
                Sign out
              </button>
            </div>
          )}
        </div>
      </div>
    );
  }

  if (!user) {
    return (
      <div style={fullscreen}>
        <span style={{ opacity: 0.6, fontSize: 14 }}>Signing you in…</span>
      </div>
    );
  }

  return (
    <AuthContext.Provider
      value={{
        user,
        // Explicit sign-out: clear the loop guard so the automatic redirect
        // that follows it is never mistaken for part of a loop.
        logout: () => {
          resetLoginRedirectGuard();
          window.location.href = getAuthLogout;
        },
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

const fullscreen: React.CSSProperties = {
  minHeight: '100vh',
  display: 'grid',
  placeItems: 'center',
};

// ---------------------------------------------------------------------------
// Hook
// ---------------------------------------------------------------------------

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within <AuthProvider>');
  return ctx;
}
