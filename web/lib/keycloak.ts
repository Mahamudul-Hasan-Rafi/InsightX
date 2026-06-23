import Keycloak from 'keycloak-js';

import {
  keycloakURL,
  keycloakRealm,
  keycloakClientId,
} from '@/config/url.config';

/**
 * Browser-only Keycloak singleton.
 *
 * Created lazily so the module can be imported during SSR without touching
 * browser APIs. Config comes from config/url.config.ts (the single place that
 * reads the NEXT_PUBLIC_KEYCLOAK_* env vars).
 */
let instance: Keycloak | null = null;

export function getKeycloak(): Keycloak {
  if (!instance) {
    instance = new Keycloak({
      url: keycloakURL,
      realm: keycloakRealm,
      clientId: keycloakClientId,
    });
  }
  return instance;
}
