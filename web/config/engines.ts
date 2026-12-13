// web/config/engines.ts
//
// PURPOSE:
//   Frontend single source of truth for supported database engine metadata.
//   Drives engine card rendering, port auto-fill, auth method tabs, and TLS labels.
//
// BACKEND MIRROR:
//   api/app/config/engines_config.py is the backend equivalent.
//   When adding a new engine or auth method, update BOTH files.
//
// ADDING A NEW ENGINE:
//   1. Add its entry here (below)
//   2. Add its entry in api/app/config/engines_config.py
//   3. Add EngineType enum value in api/app/modules/datasources/schemas.py
//   4. Write a new driver in api/app/modules/datasources/drivers/
//   5. Register it in api/app/modules/datasources/connection_tester.py

export interface AuthMethodOption {
  value: string;
  label: string;
}

export interface TLSModeOption {
  value: string;
  label: string;
}

export interface EngineConfig {
  label: string; // Display name shown in the UI
  defaultPort: number; // Auto-filled in the port field on engine selection
  hasConnectionTypeToggle: boolean; // Oracle only: SID vs Service Name toggle
  authMethods: AuthMethodOption[];
  tls: {
    defaultMode: string;
    modes: TLSModeOption[];
  };
}

export const ENGINES: Record<string, EngineConfig> = {
  postgresql: {
    label: "PostgreSQL",
    defaultPort: 5432,
    hasConnectionTypeToggle: false,
    authMethods: [
      { value: "password", label: "Username & Password" },
      { value: "ldap", label: "LDAP" },
    ],
    tls: {
      defaultMode: "require",
      modes: [
        { value: "disable", label: "Disable" },
        { value: "allow", label: "Allow" },
        { value: "prefer", label: "Prefer" },
        { value: "require", label: "Require (recommended)" },
        { value: "verify-ca", label: "Verify CA" },
        { value: "verify-full", label: "Verify Full (strictest)" },
      ],
    },
  },

  oracle: {
    label: "Oracle 12c+",
    defaultPort: 1521,
    hasConnectionTypeToggle: true,
    authMethods: [
      { value: "password", label: "Username & Password" },
      { value: "wallet", label: "Oracle Wallet (.sso / .p12)" },
      { value: "kerberos", label: "Kerberos (requires Thick Mode)" },
    ],
    tls: {
      defaultMode: "ssl",
      modes: [{ value: "ssl", label: "SSL / TCPS" }],
    },
  },

  mssql: {
    label: "MS SQL Server",
    defaultPort: 1433,
    hasConnectionTypeToggle: false,
    authMethods: [
      { value: "password", label: "Username & Password" },
      { value: "windows", label: "Windows Authentication (NTLM)" },
      { value: "azure_ad", label: "Azure Active Directory" },
    ],
    tls: {
      defaultMode: "encrypt",
      modes: [{ value: "encrypt", label: "Encrypt (SSL/TLS)" }],
    },
  },

  // Delta Lake tables behind a Spark Connect endpoint (sc://host:port).
  // "Database" is the Spark catalog (normally spark_catalog) and "Schema" is a
  // Spark database inside it. TLS belongs to the gRPC channel, so the form
  // hides the TLS section for this engine.
  delta_lakehouse: {
    label: "Delta Lakehouse",
    defaultPort: 15002,
    hasConnectionTypeToggle: false,
    authMethods: [{ value: "spark_connect", label: "Spark Connect" }],
    tls: {
      defaultMode: "grpc",
      modes: [{ value: "grpc", label: "Managed by Spark Connect" }],
    },
  },
};

/** Engine display icons — used in engine cards and list page */
export const ENGINE_ICONS: Record<string, string> = {
  postgresql: "🐘",
  oracle: "🔶",
  mssql: "⚙️",
  delta_lakehouse: "🔺",
};

// ---------------------------------------------------------------------------
// UI display maps
//
// Moved here from app/datasource/page.tsx so the page and the shared
// ConnectionModal can both use them without one importing constants out of
// the other. They sit next to ENGINES because they are keyed by the same
// engine ids and must be updated together when an engine is added.
// ---------------------------------------------------------------------------

/**
 * The engine-picker cards use short UI slugs (`postgres`), while the API and
 * every stored record use EngineType (`postgresql`). This is the one-way map
 * between them; ENGINE_DISPLAY[engine].slug goes back the other way.
 */
export const TO_ENGINE: Record<string, string> = {
  oracle: "oracle",
  postgres: "postgresql",
  sqlserver: "mssql",
  delta_lakehouse: "delta_lakehouse",
};

export const ENGINE_DISPLAY: Record<
  string,
  { slug: string; letter: string; color: string; label: string }
> = {
  oracle: {
    slug: "oracle",
    letter: "O",
    color: "var(--engine-oracle)",
    label: "Oracle DB",
  },
  postgresql: {
    slug: "postgres",
    letter: "P",
    color: "var(--engine-postgresql)",
    label: "PostgreSQL",
  },
  mssql: {
    slug: "sqlserver",
    letter: "S",
    color: "var(--engine-mssql)",
    label: "SQL Server",
  },
  delta_lakehouse: {
    slug: "delta_lakehouse",
    letter: "Δ",
    color: "var(--engine-delta)",
    label: "Delta Lakehouse",
  },
};

/** Fallback TLS mode when an engine config doesn't specify one. */
export const DEFAULT_TLS_MODE: Record<string, string> = {
  oracle: "ssl",
  postgresql: "require",
  mssql: "encrypt",
  delta_lakehouse: "grpc",
};
