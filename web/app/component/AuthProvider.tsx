'use client';

import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from 'react';
import type Keycloak from 'keycloak-js';
import useSWR from 'swr';
import useSWRMutation from 'swr/mutation';

import { getKeycloak } from '@/lib/keycloak';
import { installWebCryptoPolyfill } from '@/lib/webcrypto-polyfill';
import {
  getKeycloakUserInfo,
  postKeycloakLogout,
  keycloakClientId,
} from '@/config/url.config';
import { get, post } from '@/lib/utils/fetch.utils';
import type { KeycloakUserInfo } from '@/lib/types/interface/features/auth.interface';

export interface AuthUser {
  sub?: string;
  username?: string;
  name?: string;
  email?: string;
  roles?: string[];
}

interface AuthContextValue {
  keycloak: Keycloak;
  user: AuthUser;
  /** Live profile from the Keycloak /userinfo endpoint (useSWR). */
  userInfo?: KeycloakUserInfo;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

// Guard against keycloak-js being initialised twice (React StrictMode in dev
// mounts effects twice; init() may only be called once per instance).
let initPromise: Promise<boolean> | null = null;

function toUser(keycloak: Keycloak): AuthUser {
  const t = keycloak.tokenParsed as Record<string, unknown> | undefined;
  const realmAccess = t?.realm_access as { roles?: string[] } | undefined;
  return {
    sub: t?.sub as string | undefined,
    username: t?.preferred_username as string | undefined,
    name: t?.name as string | undefined,
    email: t?.email as string | undefined,
    roles: realmAccess?.roles,
  };
}

/**
 * Initialises Keycloak with `login-required`, so every child screen is only
 * rendered once the user is authenticated. While Keycloak is checking the
 * session (and redirecting to the login page when needed) a loader is shown.
 */
export default function AuthProvider({ children }: { children: ReactNode }) {
  const [authenticated, setAuthenticated] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);

  // Keycloak /userinfo — fetched via useSWR only once authenticated, using the
  // common `get` fetcher (Bearer token injected by authFetch). Supplements the
  // JWT-decoded `user`.
  const { data: userInfo } = useSWR<KeycloakUserInfo>(
    authenticated ? getKeycloakUserInfo : null,
    get,
  );

  // Back-channel logout (POST) via useSWRMutation; arg is the refresh token.
  // Form-encoded body goes through the common `post` fetcher as-is.
  const { trigger: triggerLogout } = useSWRMutation(
    postKeycloakLogout,
    (url: string, { arg }: { arg: string }) =>
      post(url, new URLSearchParams({ client_id: keycloakClientId, refresh_token: arg })),
  );

  useEffect(() => {
    // Provide crypto.subtle.digest when running over plain HTTP (non-secure
    // context), so keycloak-js PKCE S256 works. No-op in secure contexts.
    installWebCryptoPolyfill();

    const keycloak = getKeycloak();

    if (!initPromise) {
      initPromise = keycloak.init({
        onLoad: 'login-required',
        pkceMethod: 'S256',
        checkLoginIframe: false,
      });
    }

    let active = true;
    initPromise
      .then((auth) => {
        if (!active) return;
        setAuthenticated(auth);
        // Keep the access token fresh in the background.
        keycloak.onTokenExpired = () => {
          keycloak.updateToken(30).catch(() => keycloak.login());
        };
      })
      .catch((err) => {
        console.error('[auth] Keycloak init failed:', err);
        if (active) setFailed('Could not reach the authentication server.');
      });

    return () => {
      active = false;
    };
  }, []);

  if (failed) {
    return (
      <div style={fullscreen}>
        <div style={{ textAlign: 'center' }}>
          <p style={{ fontWeight: 700, marginBottom: 6 }}>Sign-in unavailable</p>
          <p style={{ opacity: 0.7, fontSize: 13 }}>{failed}</p>
        </div>
      </div>
    );
  }

  if (!authenticated) {
    return (
      <div style={fullscreen}>
        <span style={{ opacity: 0.6, fontSize: 14 }}>Signing you in…</span>
      </div>
    );
  }

  const keycloak = getKeycloak();
  const value: AuthContextValue = {
    keycloak,
    user: toUser(keycloak),
    userInfo,
    logout: async () => {
      try {
        // RP-initiated back-channel logout, then clear local tokens and reload.
        if (keycloak.refreshToken) await triggerLogout(keycloak.refreshToken);
        keycloak.clearToken();
        window.location.href = window.location.origin;
      } catch {
        // Fall back to keycloak-js redirect logout if the POST call fails.
        keycloak.logout({ redirectUri: window.location.origin });
      }
    },
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

const fullscreen: React.CSSProperties = {
  minHeight: '100vh',
  display: 'grid',
  placeItems: 'center',
};

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used within <AuthProvider>');
  }
  return ctx;
}
