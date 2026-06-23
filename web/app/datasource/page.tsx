'use client';

import { useState, useEffect } from 'react';
import useSWR from 'swr';
import useSWRMutation from 'swr/mutation';
import Icon from '@/app/component/Icon';
import DBLogo from '@/app/component/DBLogo';
import { DB_TYPES } from '@/lib/dummy-data';
import type { DbType } from '@/lib/types';
import {
  getDatasources,
  postDatasource,
  postDatasourceTest,
  postDatasourceUpload,
  postDatasourceRetest,
  getDatasourceTables,
  getDatasourceSearch,
  deleteDatasourceUrl,
} from '@/config/url.config';
import { get, post, del } from '@/lib/utils/fetch.utils';
import type {
  DatasourceRecord,
  DatasourcePayload,
  DatasourceListResponse,
  FileUploadResponse,
  TestConnectionResult,
  EngineType,
  AuthMethod,
  SchemaObject,
  TableBrowseResult,
  SearchTableResult,
} from '@/lib/types/interface/features/datasource.interface';
import { ENGINES } from '@/config/engines';

/* ─── Engine metadata helpers ─── */

const TO_ENGINE: Record<string, EngineType> = {
  oracle: 'oracle',
  postgres: 'postgresql',
  sqlserver: 'mssql',
};

const ENGINE_DISPLAY: Record<
  EngineType,
  { slug: string; letter: string; color: string; label: string }
> = {
  oracle: {
    slug: 'oracle',
    letter: 'O',
    color: 'oklch(0.6 0.17 28)',
    label: 'Oracle DB',
  },
  postgresql: {
    slug: 'postgres',
    letter: 'P',
    color: 'oklch(0.55 0.13 250)',
    label: 'PostgreSQL',
  },
  mssql: {
    slug: 'sqlserver',
    letter: 'S',
    color: 'oklch(0.58 0.15 18)',
    label: 'SQL Server',
  },
};

const DEFAULT_TLS_MODE: Record<EngineType, string> = {
  oracle: 'ssl',
  postgresql: 'require',
  mssql: 'encrypt',
};

/* ─── Credential Modal ─── */

function CredentialModal({
  db,
  onClose,
  onCreated,
}: {
  db: DbType;
  onClose: () => void;
  onCreated: () => void;
}) {
  const engineId = (TO_ENGINE[db.id] ?? 'postgresql') as EngineType;
  const engineConfig = ENGINES[engineId] ?? ENGINES['postgresql'];
  const availableAuthMethods = engineConfig.authMethods;
  const tlsModes = engineConfig.tls?.modes ?? [];

  // Connection fields
  const [name, setName] = useState('');
  const [host, setHost] = useState('');
  const [port, setPort] = useState(db.port);
  const [database, setDatabase] = useState('');
  const [defaultSchema, setDefaultSchema] = useState('');
  const [oracleConnType, setOracleConnType] = useState<'service_name' | 'sid'>(
    'service_name',
  );

  // Auth
  const [authMethod, setAuthMethod] = useState<string>(
    availableAuthMethods[0]?.value ?? 'password',
  );
  const [authCredentials, setAuthCredentials] = useState<
    Record<string, unknown>
  >({});

  // TLS
  const [useTls, setUseTls] = useState(true);
  const [tlsMode, setTlsMode] = useState(
    engineConfig.tls?.defaultMode ?? DEFAULT_TLS_MODE[engineId] ?? '',
  );
  const [tlsVerify, setTlsVerify] = useState(true);
  const [caCertFile, setCaCertFile] = useState<File | null>(null);
  const [clientCertFile, setClientCertFile] = useState<File | null>(null);
  const [clientKeyFile, setClientKeyFile] = useState<File | null>(null);

  // Test / save state
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{
    success: boolean;
    latency_ms?: number;
    message?: string;
  } | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [resolvedCredentials, setResolvedCredentials] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [resolvedTlsExtra, setResolvedTlsExtra] = useState<
    Record<string, string | null>
  >({});

  // API mutations — imperative triggers (useSWRMutation) over the common fetcher.
  const { trigger: triggerUpload } = useSWRMutation(
    postDatasourceUpload,
    (
      url: string,
      {
        arg,
      }: {
        arg: {
          file: File;
          type: 'ca_cert' | 'client_cert' | 'client_key' | 'wallet' | 'keytab';
        };
      },
    ) => {
      const form = new FormData();
      form.append('file', arg.file);
      form.append('type', arg.type);
      return post<FileUploadResponse, FormData>(url, form);
    },
  );
  const { trigger: triggerTest } = useSWRMutation(
    postDatasourceTest,
    (url: string, { arg }: { arg: DatasourcePayload }) =>
      post<TestConnectionResult, DatasourcePayload>(url, arg),
  );
  const { trigger: triggerCreate } = useSWRMutation(
    postDatasource,
    (url: string, { arg }: { arg: DatasourcePayload }) =>
      post<DatasourceRecord, DatasourcePayload>(url, arg),
  );

  function resetTest() {
    setTestResult(null);
    setSaveError(null);
    setResolvedCredentials(null);
    setResolvedTlsExtra({});
  }

  // Upload any File objects before test/save; returns clean credential +
  // TLS extra objects with server-side paths substituted in.
  async function resolveUploads(): Promise<{
    credentials: Record<string, unknown>;
    tlsExtra: Record<string, string | null>;
  }> {
    const creds: Record<string, unknown> = { ...authCredentials };
    const tlsExtra: Record<string, string | null> = {};

    if (creds.walletFile instanceof File) {
      const res = await triggerUpload({ file: creds.walletFile, type: 'wallet' });
      creds.walletLocation = res?.path;
      delete creds.walletFile;
      delete creds.walletFileName;
    }
    if (creds.keytabFile instanceof File) {
      const res = await triggerUpload({ file: creds.keytabFile, type: 'keytab' });
      creds.keytabPath = res?.path;
      delete creds.keytabFile;
      delete creds.keytabFileName;
    }
    if (caCertFile) {
      const res = await triggerUpload({ file: caCertFile, type: 'ca_cert' });
      tlsExtra.ca_cert_path = res?.path ?? null;
    }
    if (clientCertFile) {
      const res = await triggerUpload({ file: clientCertFile, type: 'client_cert' });
      tlsExtra.client_cert_path = res?.path ?? null;
    }
    if (clientKeyFile) {
      const res = await triggerUpload({ file: clientKeyFile, type: 'client_key' });
      tlsExtra.client_key_path = res?.path ?? null;
    }

    return { credentials: creds, tlsExtra };
  }

  function buildPayload(
    credentials: Record<string, unknown> = authCredentials,
    tlsExtra: Record<string, string | null> = {},
  ): DatasourcePayload {
    return {
      name,
      engine: engineId,
      host,
      port: parseInt(String(port), 10),
      database,
      oracle_connection_type:
        engineId === 'oracle' ? oracleConnType : undefined,
      default_schema: defaultSchema.trim(),
      auth_method: authMethod as AuthMethod,
      credentials,
      tls: {
        enabled: useTls,
        mode: tlsMode,
        verify_server_cert: tlsVerify,
        ca_cert_path: tlsExtra.ca_cert_path ?? null,
        client_cert_path: tlsExtra.client_cert_path ?? null,
        client_key_path: tlsExtra.client_key_path ?? null,
      },
    };
  }

  function credentialsReady(): boolean {
    if (authMethod === 'password' || authMethod === 'ldap') {
      return (
        !!((authCredentials.username as string) ?? '').trim() &&
        !!(authCredentials.password as string)
      );
    }
    if (authMethod === 'wallet') {
      return authCredentials.walletFile instanceof File;
    }
    if (authMethod === 'kerberos') {
      return (
        authCredentials.keytabFile instanceof File &&
        !!((authCredentials.principal as string) ?? '').trim()
      );
    }
    if (authMethod === 'windows') return true;
    if (authMethod === 'azure_ad') {
      return !!((authCredentials.access_token as string) ?? '').trim();
    }
    return false;
  }

  const canTest = !!(
    name.trim() &&
    host.trim() &&
    database.trim() &&
    defaultSchema.trim() &&
    credentialsReady()
  );

  async function handleTest() {
    if (!canTest) return;
    setTesting(true);
    resetTest();
    try {
      const { credentials, tlsExtra } = await resolveUploads();
      const result = await triggerTest(buildPayload(credentials, tlsExtra));
      if (!result) return;
      setResolvedCredentials(credentials);
      setResolvedTlsExtra(tlsExtra);
      setTestResult({
        success: result.success,
        latency_ms: result.latency_ms,
        message: result.message,
      });
    } catch (err) {
      setTestResult({
        success: false,
        message:
          err instanceof Error ? err.message : 'Connection test failed',
      });
    } finally {
      setTesting(false);
    }
  }

  async function handleSave() {
    if (!testResult?.success) return;
    setSaving(true);
    setSaveError(null);
    try {
      const creds = resolvedCredentials ?? authCredentials;
      const tlsExtra = resolvedTlsExtra ?? {};
      await triggerCreate(buildPayload(creds, tlsExtra));
      onCreated();
      onClose();
    } catch (err) {
      setSaveError(
        err instanceof Error ? err.message : 'Failed to save connection',
      );
    } finally {
      setSaving(false);
    }
  }

  const dbLabel =
    engineId === 'oracle'
      ? oracleConnType === 'sid'
        ? 'SID'
        : 'Service name'
      : 'Database';

  const infoBoxStyle: React.CSSProperties = {
    fontSize: 12,
    color: 'var(--text-faint)',
    background: 'var(--surface-2)',
    borderRadius: 6,
    padding: '8px 12px',
    border: '1px solid var(--border-soft)',
  };

  return (
    <div className="overlay" onClick={onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 520 }}
      >
        <div className="modal-head">
          <DBLogo
            slug={db.id}
            size={38}
            radius={10}
            letter={db.letter}
            color={db.color}
          />
          <div>
            <h2>Connect {db.name}</h2>
          </div>
          <button className="icon-btn x" onClick={onClose}>
            <Icon name="x" />
          </button>
        </div>

        <div className="modal-body">
          <div className="grid" style={{ gap: 14 }}>

            {/* ── Connection fields ── */}
            <div className="field">
              <label>Connection name</label>
              <input
                className="input"
                placeholder={
                  engineId === 'oracle'
                    ? 'e.g. Core Banking'
                    : `e.g. ${db.name}`
                }
                value={name}
                onChange={(e) => { setName(e.target.value); resetTest(); }}
              />
            </div>

            <div className="row">
              <div className="field" style={{ flex: 2 }}>
                <label>Host</label>
                <input
                  className="input mono"
                  placeholder="db.bank.internal"
                  value={host}
                  onChange={(e) => { setHost(e.target.value); resetTest(); }}
                />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label>Port</label>
                <input
                  className="input mono"
                  value={port}
                  onChange={(e) => { setPort(e.target.value); resetTest(); }}
                />
              </div>
            </div>

            {engineId === 'oracle' && (
              <div className="field">
                <label>Connection type</label>
                <select
                  className="select"
                  value={oracleConnType}
                  onChange={(e) => {
                    setOracleConnType(
                      e.target.value as 'service_name' | 'sid',
                    );
                    resetTest();
                  }}
                >
                  <option value="service_name">Service name</option>
                  <option value="sid">SID</option>
                </select>
              </div>
            )}

            <div className="field">
              <label>{dbLabel}</label>
              <input
                className="input mono"
                placeholder={engineId === 'oracle' ? 'COREPDB' : 'analytics'}
                value={database}
                onChange={(e) => { setDatabase(e.target.value); resetTest(); }}
              />
            </div>

            <div className="field">
              <label>
                Schema
                <span
                  className="faint"
                  style={{ fontWeight: 400, marginLeft: 6, fontSize: 11.5 }}
                >
                  (required — for the object browser)
                </span>
              </label>
              <input
                className="input mono"
                placeholder={
                  engineId === 'oracle' ? 'ANALYTICS_OWNER' : 'public'
                }
                value={defaultSchema}
                onChange={(e) => {
                  setDefaultSchema(e.target.value);
                  resetTest();
                }}
              />
            </div>

            {/* ── Auth method selector ── */}
            {availableAuthMethods.length > 1 && (
              <div className="field">
                <label>Authentication method</label>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  {availableAuthMethods.map((m) => (
                    <button
                      key={m.value}
                      type="button"
                      className={`btn btn-sm ${
                        authMethod === m.value ? 'btn-primary' : 'btn-ghost'
                      }`}
                      onClick={() => {
                        setAuthMethod(m.value);
                        setAuthCredentials({});
                        resetTest();
                      }}
                    >
                      {m.label}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* ── Password / LDAP ── */}
            {(authMethod === 'password' || authMethod === 'ldap') && (
              <>
                {authMethod === 'ldap' && (
                  <div style={infoBoxStyle}>
                    💡 Your credentials will be forwarded to the LDAP server
                    configured on the database.
                  </div>
                )}
                <div className="row">
                  <div className="field" style={{ flex: 1 }}>
                    <label>Username</label>
                    <input
                      className="input"
                      placeholder="readonly_svc"
                      value={(authCredentials.username as string) ?? ''}
                      onChange={(e) => {
                        setAuthCredentials((p) => ({
                          ...p,
                          username: e.target.value,
                        }));
                        resetTest();
                      }}
                    />
                  </div>
                  <div className="field" style={{ flex: 1 }}>
                    <label>Password</label>
                    <input
                      className="input"
                      type="password"
                      placeholder="••••••••••"
                      value={(authCredentials.password as string) ?? ''}
                      onChange={(e) => {
                        setAuthCredentials((p) => ({
                          ...p,
                          password: e.target.value,
                        }));
                        resetTest();
                      }}
                    />
                  </div>
                </div>
              </>
            )}

            {/* ── Oracle Wallet ── */}
            {authMethod === 'wallet' && (
              <>
                <div style={infoBoxStyle}>
                  💡 Upload your Oracle Wallet file (.sso or .p12). Credentials
                  are encrypted server-side and never stored in plaintext.
                </div>
                <div className="field">
                  <label>Oracle Wallet File</label>
                  <input
                    type="file"
                    accept=".sso,.p12"
                    title="Oracle Wallet file (.sso or .p12)"
                    className="input"
                    style={{ padding: '6px 10px', cursor: 'pointer' }}
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (file) {
                        setAuthCredentials((p) => ({
                          ...p,
                          walletFile: file,
                          walletFileName: file.name,
                        }));
                        resetTest();
                      }
                    }}
                  />
                  {(authCredentials.walletFileName as string) && (
                    <div
                      className="faint mono"
                      style={{ fontSize: 11.5, marginTop: 4 }}
                    >
                      {authCredentials.walletFileName as string}
                    </div>
                  )}
                </div>
                <div className="field">
                  <label>
                    Wallet Password
                    <span
                      className="faint"
                      style={{ fontWeight: 400, marginLeft: 6, fontSize: 11.5 }}
                    >
                      (optional)
                    </span>
                  </label>
                  <input
                    className="input"
                    type="password"
                    placeholder="Leave empty if no wallet password"
                    value={(authCredentials.walletPassword as string) ?? ''}
                    onChange={(e) => {
                      setAuthCredentials((p) => ({
                        ...p,
                        walletPassword: e.target.value,
                      }));
                      resetTest();
                    }}
                  />
                </div>
              </>
            )}

            {/* ── Kerberos ── */}
            {authMethod === 'kerberos' && (
              <>
                <div style={infoBoxStyle}>
                  💡 Requires a keytab file and principal. The backend must run
                  with Oracle Instant Client in Thick Mode.
                </div>
                <div className="field">
                  <label>Kerberos Keytab File</label>
                  <input
                    type="file"
                    title="Kerberos keytab file"
                    className="input"
                    style={{ padding: '6px 10px', cursor: 'pointer' }}
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (file) {
                        setAuthCredentials((p) => ({
                          ...p,
                          keytabFile: file,
                          keytabFileName: file.name,
                        }));
                        resetTest();
                      }
                    }}
                  />
                  {(authCredentials.keytabFileName as string) && (
                    <div
                      className="faint mono"
                      style={{ fontSize: 11.5, marginTop: 4 }}
                    >
                      {authCredentials.keytabFileName as string}
                    </div>
                  )}
                </div>
                <div className="field">
                  <label>Principal</label>
                  <input
                    className="input mono"
                    placeholder="user@REALM.COM"
                    value={(authCredentials.principal as string) ?? ''}
                    onChange={(e) => {
                      setAuthCredentials((p) => ({
                        ...p,
                        principal: e.target.value,
                      }));
                      resetTest();
                    }}
                  />
                </div>
              </>
            )}

            {/* ── Windows Auth (NTLM) ── */}
            {authMethod === 'windows' && (
              <>
                <div style={infoBoxStyle}>
                  💡 Uses NTLM system credentials. Only works when the InsightX
                  backend runs on a Windows host in the same Active Directory
                  domain as SQL Server.
                </div>
                <div className="field">
                  <label>
                    Domain
                    <span
                      className="faint"
                      style={{ fontWeight: 400, marginLeft: 6, fontSize: 11.5 }}
                    >
                      (optional)
                    </span>
                  </label>
                  <input
                    className="input mono"
                    placeholder="CORP"
                    value={(authCredentials.domain as string) ?? ''}
                    onChange={(e) => {
                      setAuthCredentials((p) => ({
                        ...p,
                        domain: e.target.value,
                      }));
                      resetTest();
                    }}
                  />
                </div>
              </>
            )}

            {/* ── Azure AD ── */}
            {authMethod === 'azure_ad' && (
              <>
                <div style={infoBoxStyle}>
                  💡 Obtain an Azure AD access token and paste it below.
                  Browser-based OAuth2 login will be available in a future
                  release.
                </div>
                <div className="field">
                  <label>Access Token</label>
                  <textarea
                    className="input mono"
                    rows={4}
                    placeholder="Paste your Azure AD access token here"
                    style={{ resize: 'none', fontSize: 12 }}
                    value={(authCredentials.access_token as string) ?? ''}
                    onChange={(e) => {
                      setAuthCredentials((p) => ({
                        ...p,
                        access_token: e.target.value,
                      }));
                      resetTest();
                    }}
                  />
                </div>
              </>
            )}

            {/* ── TLS toggle ── */}
            <label
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 9,
                cursor: 'pointer',
                fontSize: 13,
                color: 'var(--text-muted)',
                fontWeight: 500,
              }}
            >
              <input
                type="checkbox"
                checked={useTls}
                onChange={(e) => { setUseTls(e.target.checked); resetTest(); }}
              />
              Use SSL / TLS encrypted connection
            </label>

            {/* ── TLS options ── */}
            {useTls && (
              <>
                {tlsModes.length > 1 && (
                  <div className="field">
                    <label>SSL mode</label>
                    <select
                      className="select"
                      title="SSL / TLS mode"
                      value={tlsMode}
                      onChange={(e) => {
                        setTlsMode(e.target.value);
                        resetTest();
                      }}
                    >
                      {tlsModes.map((m) => (
                        <option key={m.value} value={m.value}>
                          {m.label}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <label
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 9,
                    cursor: 'pointer',
                    fontSize: 13,
                    color: 'var(--text-muted)',
                    fontWeight: 500,
                  }}
                >
                  <input
                    type="checkbox"
                    checked={tlsVerify}
                    onChange={(e) => {
                      setTlsVerify(e.target.checked);
                      resetTest();
                    }}
                  />
                  Verify server certificate
                </label>

                {!tlsVerify && (
                  <div
                    style={{
                      fontSize: 12,
                      color: 'oklch(0.65 0.15 55)',
                      background: 'oklch(0.2 0.04 55)',
                      border: '1px solid oklch(0.35 0.08 55)',
                      borderRadius: 6,
                      padding: '8px 12px',
                    }}
                  >
                    ⚠ Skipping cert verification exposes this connection to
                    man-in-the-middle attacks. Only use for testing with
                    self-signed certificates.
                  </div>
                )}

                {tlsVerify && (
                  <div className="field">
                    <label>
                      CA Certificate
                      <span
                        className="faint"
                        style={{
                          fontWeight: 400,
                          marginLeft: 6,
                          fontSize: 11.5,
                        }}
                      >
                        (optional)
                      </span>
                    </label>
                    <input
                      type="file"
                      accept=".pem,.crt,.cer"
                      title="CA certificate file (.pem or .crt)"
                      className="input"
                      style={{ padding: '6px 10px', cursor: 'pointer' }}
                      onChange={(e) => {
                        setCaCertFile(e.target.files?.[0] ?? null);
                        resetTest();
                      }}
                    />
                    {caCertFile && (
                      <div
                        className="faint mono"
                        style={{ fontSize: 11.5, marginTop: 4 }}
                      >
                        {caCertFile.name}
                      </div>
                    )}
                  </div>
                )}

                <div className="field">
                  <label>
                    Client Certificate
                    <span
                      className="faint"
                      style={{ fontWeight: 400, marginLeft: 6, fontSize: 11.5 }}
                    >
                      (optional — for mTLS)
                    </span>
                  </label>
                  <input
                    type="file"
                    accept=".pem,.crt,.cer"
                    title="Client certificate file (.pem or .crt)"
                    className="input"
                    style={{ padding: '6px 10px', cursor: 'pointer' }}
                    onChange={(e) => {
                      setClientCertFile(e.target.files?.[0] ?? null);
                      resetTest();
                    }}
                  />
                  {clientCertFile && (
                    <div
                      className="faint mono"
                      style={{ fontSize: 11.5, marginTop: 4 }}
                    >
                      {clientCertFile.name}
                    </div>
                  )}
                </div>

                <div className="field">
                  <label>
                    Client Private Key
                    <span
                      className="faint"
                      style={{ fontWeight: 400, marginLeft: 6, fontSize: 11.5 }}
                    >
                      (optional — for mTLS)
                    </span>
                  </label>
                  <input
                    type="file"
                    accept=".pem,.key"
                    title="Client private key file (.pem or .key)"
                    className="input"
                    style={{ padding: '6px 10px', cursor: 'pointer' }}
                    onChange={(e) => {
                      setClientKeyFile(e.target.files?.[0] ?? null);
                      resetTest();
                    }}
                  />
                  {clientKeyFile && (
                    <div
                      className="faint mono"
                      style={{ fontSize: 11.5, marginTop: 4 }}
                    >
                      {clientKeyFile.name}
                    </div>
                  )}
                </div>
              </>
            )}

            {testResult?.success && (
              <div
                className="pill pill-green"
                style={{ alignSelf: 'flex-start', padding: '6px 12px' }}
              >
                <Icon name="check" size={14} />
                Connection successful
                {testResult.latency_ms != null
                  ? ` · ${testResult.latency_ms}ms`
                  : ''}
              </div>
            )}
            {testResult && !testResult.success && (
              <div
                className="pill pill-red"
                style={{ alignSelf: 'flex-start', padding: '6px 12px' }}
              >
                ⚠ {testResult.message || 'Connection failed'}
              </div>
            )}
            {saveError && (
              <div
                className="pill pill-red"
                style={{ alignSelf: 'flex-start', padding: '6px 12px' }}
              >
                ⚠ {saveError}
              </div>
            )}
          </div>
        </div>

        <div className="modal-foot">
          <button
            className="btn btn-ghost"
            onClick={handleTest}
            disabled={testing || !canTest}
          >
            <Icon name="plug" size={14} />
            {testing ? 'Testing…' : 'Test connection'}
          </button>
          <button
            className="btn btn-primary"
            onClick={handleSave}
            disabled={!testResult?.success || saving}
          >
            <Icon name="check" size={14} />
            {saving ? 'Connecting…' : 'Connect'}
          </button>
        </div>
      </div>
    </div>
  );
}

/* ─── Table Card ─── */

function TableCard({ obj }: { obj: SchemaObject }) {
  const isView = obj.type === 'VIEW';
  const rowsLabel = obj.row_count > 0 ? obj.row_count.toLocaleString() : '—';

  return (
    <div
      style={{
        padding: '16px',
        borderRadius: '8px',
        border: '1px solid var(--border-soft)',
        backgroundColor: 'var(--surface-2)',
        display: 'flex',
        flexDirection: 'column',
        gap: '10px',
        height: '100%',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: '10px' }}>
        <span style={{ fontSize: 18, width: 24 }}>
          {isView ? '👁' : '📋'}
        </span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div
            style={{
              fontFamily: 'var(--mono)',
              fontWeight: 700,
              fontSize: 13,
              color: 'var(--text)',
              wordBreak: 'break-word',
              marginBottom: 2,
            }}
          >
            {obj.name}
          </div>
          <span
            className="pill"
            style={{
              fontSize: 10.5,
              backgroundColor: isView ? 'oklch(0.4 0.15 280)' : 'var(--accent)',
              color: isView ? '#fff' : 'var(--bg)',
            }}
          >
            {obj.type}
          </span>
        </div>
      </div>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: '1fr 1fr',
          gap: '12px',
          fontSize: 12,
          color: 'var(--text-faint)',
          paddingTop: '8px',
          borderTop: '1px solid var(--border-soft)',
        }}
      >
        <div>
          <div style={{ fontSize: 10.5, marginBottom: 2 }}>Columns</div>
          <div style={{ fontWeight: 600, fontSize: 13, color: 'var(--text)' }}>
            {obj.column_count}
          </div>
        </div>
        <div>
          <div style={{ fontSize: 10.5, marginBottom: 2 }}>Rows</div>
          <div style={{ fontWeight: 600, fontSize: 13, color: 'var(--text)' }}>
            {rowsLabel}
          </div>
        </div>
      </div>
    </div>
  );
}

/* ─── Table Browser — Card Grid with Pagination & Search ─── */

function TableBrowserView({
  source,
  onBack,
  onRetested,
}: {
  source: DatasourceRecord;
  onBack: () => void;
  onRetested: (updated: DatasourceRecord) => void;
}) {
  const meta =
    ENGINE_DISPLAY[source.engine] ??
    { slug: 'oracle', letter: '?', color: '#888', label: source.engine };
  const schema = source.default_schema;

  const [currentPage, setCurrentPage] = useState(1);
  const [allObjects, setAllObjects] = useState<SchemaObject[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [retesting, setRetesting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<SchemaObject[] | null>(null);
  const [isSearching, setIsSearching] = useState(false);

  // API mutations — imperative triggers (useSWRMutation) over the common fetcher.
  const { trigger: triggerBrowse } = useSWRMutation(
    'datasource-browse',
    (_key: string, { arg }: { arg: { offset: number } }) =>
      get<TableBrowseResult>(getDatasourceTables(source.id, schema, arg.offset, 100)),
  );
  const { trigger: triggerSearch } = useSWRMutation(
    'datasource-search',
    (_key: string, { arg }: { arg: string }) =>
      get<SearchTableResult>(getDatasourceSearch(source.id, schema, arg)),
  );
  const { trigger: triggerRetest } = useSWRMutation(
    'datasource-retest',
    (_key: string, { arg }: { arg: string }) =>
      post<TestConnectionResult>(postDatasourceRetest(arg)),
  );

  const PAGE_SIZE = 10;
  const displayObjects = searchResults ?? allObjects;
  const totalPages = Math.ceil(displayObjects.length / PAGE_SIZE);
  const startIdx = (currentPage - 1) * PAGE_SIZE;
  const endIdx = startIdx + PAGE_SIZE;
  const pageObjects = displayObjects.slice(startIdx, endIdx);

  async function loadAllTables() {
    setLoading(true);
    setError(null);
    setSearchResults(null);
    setCurrentPage(1);

    try {
      let allData: SchemaObject[] = [];
      let offset = 0;
      let hasMore = true;

      while (hasMore) {
        const data = await triggerBrowse({ offset });
        if (!data) break;
        allData = allData.concat(data.objects);
        hasMore = data.has_more;
        offset += 100;
      }

      setAllObjects(allData);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load tables');
    } finally {
      setLoading(false);
    }
  }

  async function handleSearch(query: string) {
    setSearchQuery(query);
    if (!query.trim()) {
      setSearchResults(null);
      setCurrentPage(1);
      return;
    }

    setIsSearching(true);
    try {
      const result = await triggerSearch(query.trim());
      setSearchResults(result?.objects ?? []);
      setCurrentPage(1);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Search failed');
    } finally {
      setIsSearching(false);
    }
  }

  useEffect(() => {
    loadAllTables();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [source.id]);

  async function handleRetest() {
    setRetesting(true);
    try {
      await triggerRetest(source.id);
      onRetested({
        ...source,
        last_tested_at: new Date().toISOString(),
        last_test_status: 'success',
      });
    } catch {
      onRetested({
        ...source,
        last_tested_at: new Date().toISOString(),
        last_test_status: 'failed',
      });
    } finally {
      setRetesting(false);
    }
  }

  async function handleSync() {
    setSyncing(true);
    try {
      await loadAllTables();
    } finally {
      setSyncing(false);
    }
  }

  const statusClass =
    source.last_test_status === 'success'
      ? 'pill-green dot'
      : source.last_test_status === 'failed'
        ? 'pill-red dot'
        : '';
  const statusLabel =
    source.last_test_status === 'success'
      ? 'Connected'
      : source.last_test_status === 'failed'
        ? 'Failed'
        : 'Not tested';

  const totalObjects = allObjects.length;

  return (
    <div className="page-inner fade-up">
      <button className="back-link" onClick={onBack}>
        <Icon name="chevronL" /> Data sources
      </button>

      <div
        className="between"
        style={{ margin: '6px 0 22px' }}
      >
        <div
          className="row"
          style={{ alignItems: 'center', gap: 14 }}
        >
          <DBLogo
            slug={meta.slug}
            size={44}
            radius={12}
            letter={meta.letter}
            color={meta.color}
          />
          <div>
            <h1 className="section-title">{source.name}</h1>
            <div
              className="faint mono"
              style={{ fontSize: 12.5, marginTop: 3 }}
            >
              {source.host}:{source.port}/{source.database_name}
            </div>
          </div>
        </div>

        <div
          className="row"
          style={{ alignItems: 'center', gap: 8 }}
        >
          <span className={`pill ${statusClass}`}>{statusLabel}</span>
          <button
            className="btn btn-ghost btn-sm"
            onClick={handleRetest}
            disabled={retesting}
          >
            <Icon name="refresh" size={14} />
            {retesting ? 'Testing…' : 'Re-test'}
          </button>
          <button
            className="btn btn-ghost btn-sm"
            onClick={handleSync}
            disabled={syncing || loading}
          >
            <Icon name="refresh" size={14} />
            {syncing ? 'Syncing…' : 'Sync now'}
          </button>
        </div>
      </div>

      {/* Search bar */}
      <div className="card card-pad" style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
          <Icon name="search" size={16} style={{ color: 'var(--text-faint)' }} />
          <input
            className="input"
            placeholder={`Search tables in ${schema}…`}
            value={searchQuery}
            onChange={(e) => handleSearch(e.target.value)}
            style={{ flex: 1, padding: '8px 12px' }}
          />
          {searchQuery && (
            <button
              type="button"
              title="Clear search"
              onClick={() => handleSearch('')}
              style={{
                background: 'none',
                border: 'none',
                cursor: 'pointer',
                color: 'var(--text-faint)',
              }}
            >
              <Icon name="x" size={16} />
            </button>
          )}
        </div>
      </div>

      {/* Loading state */}
      {loading && (
        <div
          className="card card-pad"
          style={{ textAlign: 'center', color: 'var(--text-faint)' }}
        >
          Loading tables from <span className="mono">{schema}</span>…
        </div>
      )}

      {/* Error state */}
      {error && !loading && (
        <div
          className="card card-pad"
          style={{
            color: 'var(--danger)',
            display: 'flex',
            alignItems: 'center',
            gap: 12,
          }}
        >
          <span>⚠ {error}</span>
          <button
            className="btn btn-ghost btn-sm"
            onClick={() => loadAllTables()}
            style={{ marginLeft: 'auto' }}
          >
            Retry
          </button>
        </div>
      )}

      {/* Empty state */}
      {!loading &&
        !error &&
        (searchResults !== null
          ? searchResults.length === 0
          : totalObjects === 0) && (
          <div className="empty-state">
            <div className="es-ic">
              <Icon name="table" size={22} />
            </div>
            <h3>
              {searchResults !== null
                ? 'No matching tables'
                : `No objects in ${schema}`}
            </h3>
            <p>
              {searchResults !== null
                ? 'Try a different search term'
                : 'The schema may be empty or the credentials may have limited permissions.'}
            </p>
          </div>
        )}

      {/* Results grid */}
      {!loading &&
        !error &&
        displayObjects.length > 0 && (
          <>
            {/* Summary */}
            <div
              style={{
                fontSize: 13,
                color: 'var(--text-faint)',
                marginBottom: 16,
              }}
            >
              {searchResults !== null
                ? `Found ${displayObjects.length} matching table${displayObjects.length !== 1 ? 's' : ''}`
                : `Showing ${startIdx + 1}–${Math.min(endIdx, totalObjects)} of ${totalObjects} tables`}
            </div>

            {/* Card grid */}
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))',
                gap: '14px',
                marginBottom: 24,
              }}
            >
              {pageObjects.map((obj) => (
                <TableCard
                  key={`${obj.type}-${obj.name}`}
                  obj={obj}
                />
              ))}
            </div>

            {/* Pagination controls */}
            {!searchResults && totalPages > 1 && (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: '8px',
                  padding: '16px',
                  borderTop: '1px solid var(--border-soft)',
                }}
              >
                <button
                  className="btn btn-ghost btn-sm"
                  onClick={() => setCurrentPage(1)}
                  disabled={currentPage === 1}
                >
                  ⟨⟨
                </button>
                <button
                  className="btn btn-ghost btn-sm"
                  onClick={() =>
                    setCurrentPage((p) => Math.max(1, p - 1))
                  }
                  disabled={currentPage === 1}
                >
                  ⟨
                </button>

                {/* Page numbers */}
                <div
                  style={{
                    display: 'flex',
                    gap: '4px',
                    alignItems: 'center',
                  }}
                >
                  {Array.from(
                    {
                      length: Math.min(
                        5,
                        totalPages,
                      ),
                    },
                    (_, i) => {
                      const startPage = Math.max(
                        1,
                        currentPage -
                          Math.floor(5 / 2),
                      );
                      const page =
                        startPage + i;
                      if (page > totalPages)
                        return null;
                      return (
                        <button
                          key={page}
                          className={`btn btn-sm ${currentPage === page
                            ? 'btn-primary'
                            : 'btn-ghost'
                            }`}
                          onClick={() =>
                            setCurrentPage(
                              page,
                            )
                          }
                          style={{
                            minWidth: '32px',
                          }}
                        >
                          {page}
                        </button>
                      );
                    },
                  )}
                </div>

                <button
                  className="btn btn-ghost btn-sm"
                  onClick={() =>
                    setCurrentPage((p) =>
                      Math.min(
                        totalPages,
                        p + 1,
                      ),
                    )
                  }
                  disabled={currentPage === totalPages}
                >
                  ⟩
                </button>
                <button
                  className="btn btn-ghost btn-sm"
                  onClick={() => setCurrentPage(totalPages)}
                  disabled={currentPage === totalPages}
                >
                  ⟩⟩
                </button>
              </div>
            )}
          </>
        )}
    </div>
  );
}

/* ─── Main Data Source page ─── */

export default function DataSourcePage() {
  const [credDb, setCredDb] = useState<DbType | null>(null);
  const [selectedSource, setSelectedSource] =
    useState<DatasourceRecord | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  // List (GET) — declarative read via useSWR using the common `get` fetcher.
  // The endpoint wraps rows in { data, count }; unwrap to the array.
  const {
    data: datasources = [],
    error: listFetchError,
    isLoading: loadingList,
    mutate: mutateDatasources,
  } = useSWR<DatasourceRecord[]>(getDatasources, (url: string) =>
    get<DatasourceListResponse>(url).then((r) => r.data),
  );
  
  const listError = listFetchError
    ? 'Could not load data sources. Is the backend running?'
    : null;

  const { trigger: triggerDelete } = useSWRMutation(
    'datasource-delete',
    (_key: string, { arg }: { arg: string }) => del(deleteDatasourceUrl(arg)),
  );

  function handleRetested(updated: DatasourceRecord) {
    // Optimistic cache update (no refetch) — matches the previous local update.
    mutateDatasources(
      (prev) => (prev ?? []).map((s) => (s.id === updated.id ? updated : s)),
      { revalidate: false },
    );
    if (selectedSource?.id === updated.id) setSelectedSource(updated);
  }

  async function handleDelete(
    e: React.MouseEvent,
    source: DatasourceRecord,
  ) {
    e.stopPropagation();
    if (
      !window.confirm(
        `Remove "${source.name}"? This cannot be undone.`,
      )
    )
      return;
    setDeletingId(source.id);
    try {
      await triggerDelete(source.id);
      mutateDatasources(
        (prev) => (prev ?? []).filter((s) => s.id !== source.id),
        { revalidate: false },
      );
      if (selectedSource?.id === source.id) setSelectedSource(null);
    } catch (err) {
      alert(
        err instanceof Error ? err.message : 'Failed to delete connection',
      );
    } finally {
      setDeletingId(null);
    }
  }

  if (selectedSource) {
    return (
      <TableBrowserView
        source={selectedSource}
        onBack={() => setSelectedSource(null)}
        onRetested={handleRetested}
      />
    );
  }

  return (
    <div className="page-inner fade-up">
      <div className="eyebrow">Connections</div>
      <h1 className="section-title" style={{ margin: '4px 0 4px' }}>
        Data Source
      </h1>
      <p className="muted" style={{ margin: '0 0 24px', fontSize: 14 }}>
        Connect a database to start generating insights. InsightX connects to
        one source at a time.
      </p>

      <h3
        style={{
          fontSize: 14,
          margin: '0 0 13px',
          color: 'var(--text-muted)',
        }}
      >
        Add a connection
      </h3>
      <div className="conn-cards">
        {DB_TYPES.map((db) => (
          <div
            className="card conn-card"
            key={db.id}
            onClick={() => setCredDb(db)}
          >
            <div className="between" style={{ alignItems: 'flex-start' }}>
              <DBLogo
                slug={db.id}
                size={46}
                radius={12}
                letter={db.letter}
                color={db.color}
              />
              <span className="pill">{db.tag}</span>
            </div>
            <h3>{db.name}</h3>
            <p className="blurb">{db.blurb}</p>
            <div className="conn-cta">
              Enter credentials <Icon name="chevronR" />
            </div>
          </div>
        ))}
      </div>

      <div className="between" style={{ margin: '34px 0 13px' }}>
        <h3 style={{ fontSize: 14, margin: 0, color: 'var(--text-muted)' }}>
          Connected sources
          {!loadingList && (
            <span className="pill" style={{ marginLeft: 6 }}>
              {datasources.length}
            </span>
          )}
        </h3>
      </div>

      {loadingList && (
        <div
          className="card card-pad"
          style={{
            textAlign: 'center',
            color: 'var(--text-faint)',
          }}
        >
          Loading…
        </div>
      )}

      {listError && (
        <div className="card card-pad" style={{ color: 'var(--danger)' }}>
          ⚠ {listError}
        </div>
      )}

      {!loadingList && !listError && datasources.length === 0 && (
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="database" size={22} />
          </div>
          <h3>No connections yet</h3>
          <p>Add your first database above to start generating insights.</p>
        </div>
      )}

      {!loadingList && !listError && datasources.length > 0 && (
        <div className="card">
          {datasources.map((source) => {
            const m =
              ENGINE_DISPLAY[source.engine] ??
              {
                slug: 'oracle',
                letter: '?',
                color: '#888',
                label: source.engine,
              };
            const statusClass =
              source.last_test_status === 'success'
                ? 'pill-green dot'
                : source.last_test_status === 'failed'
                  ? 'pill-red dot'
                  : '';
            const statusLabel =
              source.last_test_status === 'success'
                ? 'Connected'
                : source.last_test_status === 'failed'
                  ? 'Failed'
                  : 'Not tested';
            const isDeleting = deletingId === source.id;

            return (
              <div
                className="connected-row"
                key={source.id}
                onClick={() => setSelectedSource(source)}
                style={{ opacity: isDeleting ? 0.5 : 1 }}
              >
                <DBLogo
                  slug={m.slug}
                  size={38}
                  radius={10}
                  letter={m.letter}
                  color={m.color}
                />
                <div className="connected-meta">
                  <b>{source.name}</b>
                  <div className="host">
                    {source.host}:{source.port}/{source.database_name}
                    <span className="faint" style={{ marginLeft: 6 }}>
                      · schema:{' '}
                      <span className="mono">
                        {source.default_schema}
                      </span>
                    </span>
                  </div>
                </div>
                <div style={{ textAlign: 'right', flexShrink: 0 }}>
                  <div
                    className="faint"
                    style={{ fontSize: 11.5, fontWeight: 600 }}
                  >
                    {m.label}
                  </div>
                  {source.last_tested_at && (
                    <div
                      className="faint"
                      style={{ fontSize: 11, marginTop: 2 }}
                    >
                      {new Date(
                        source.last_tested_at,
                      ).toLocaleDateString()}
                    </div>
                  )}
                </div>
                <span className={`pill ${statusClass}`}>
                  {statusLabel}
                </span>
                <button
                  className="icon-btn"
                  title="Remove connection"
                  disabled={isDeleting}
                  onClick={(e) => handleDelete(e, source)}
                  style={{
                    color: 'var(--text-faint)',
                    padding: '4px 6px',
                    borderRadius: 6,
                    border: '1px solid transparent',
                    background: 'none',
                    cursor: 'pointer',
                    flexShrink: 0,
                    transition:
                      'color 0.15s, border-color 0.15s',
                  }}
                  onMouseEnter={(e) => {
                    const btn =
                      e.currentTarget as HTMLButtonElement;
                    btn.style.color = 'var(--danger)';
                    btn.style.borderColor = 'var(--danger)';
                  }}
                  onMouseLeave={(e) => {
                    const btn =
                      e.currentTarget as HTMLButtonElement;
                    btn.style.color = 'var(--text-faint)';
                    btn.style.borderColor = 'transparent';
                  }}
                >
                  {isDeleting ? '…' : <Icon name="x" size={13} />}
                </button>
                <Icon
                  name="chevronR"
                  size={16}
                  style={{ color: 'var(--text-faint)' }}
                />
              </div>
            );
          })}
        </div>
      )}

      {credDb && (
        <CredentialModal
          db={credDb}
          onClose={() => setCredDb(null)}
          onCreated={() => mutateDatasources()}
        />
      )}
    </div>
  );
}
