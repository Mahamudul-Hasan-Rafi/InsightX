import Keycloak from 'keycloak-js';

/**
 * Browser-only Keycloak singleton.
 *
 * Created lazily so the module can be imported during SSR without touching
 * browser APIs. Config comes from NEXT_PUBLIC_* env vars (see .env.example).
 */
let instance: Keycloak | null = null;

export function getKeycloak(): Keycloak {
  if (!instance) {
    instance = new Keycloak({
      url: process.env.NEXT_PUBLIC_KEYCLOAK_URL!,
      realm: process.env.NEXT_PUBLIC_KEYCLOAK_REALM!,
      clientId: process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID!,
    });
  }
  return instance;
}
