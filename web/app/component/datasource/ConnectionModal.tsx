"use client";

/*
 * ConnectionModal — the connection form for BOTH creating a data source and
 * repointing an existing one.
 *
 * Extracted from app/datasource/page.tsx, where it lived inline as a
 * create-only `CredentialModal`. Two modes now share one form because the
 * fields, the engine-specific rendering, the file uploads and the validation
 * are identical; only the endpoints and the confirmation step differ:
 *
 *   create (`db`)       Test connection  ->  POST /datasources
 *   edit   (`existing`) Check impact     ->  POST /datasources/{id}/connection-preview
 *                       Apply update     ->  PUT  /datasources/{id}/connection
 *
 * WHY EDIT MODE EXISTS
 *   Connection details used to be write-once, so moving from a partial test
 *   database to the live one meant deleting and re-onboarding — which
 *   hard-deletes every annotation for that data source. Repointing in place
 *   keeps them: annotations are keyed by (datasource_id, schema, table), not
 *   by host, so the existing schema-drift machinery can then report exactly
 *   what changed in the new database.
 *
 * THE IMPACT CHECK IS NOT OPTIONAL
 *   Edit mode cannot apply without first running the preview, and the server
 *   independently re-runs the same overlap check and returns 409 on a blocked
 *   verdict. The disabled Apply button is a courtesy; the API is the guard.
 */

import { useRef, useState } from 'react';
import useSWRMutation from 'swr/mutation';

import Icon from '@/app/component/common/Icon';
import { ModalPortal } from '@/app/component/modal/Modal';
import DBLogo from '@/app/component/datasource/DBLogo';
import { ENGINES, ENGINE_DISPLAY, DEFAULT_TLS_MODE, TO_ENGINE } from '@/config/engines';
import {
  postConnectionPreview,
  postDatasource,
  postDatasourceTest,
  postDatasourceUpload,
  putDatasourceConnection,
} from '@/config/url.config';
import { post, put } from '@/lib/utils/fetch.utils';
import { toast } from '@/lib/utils/toast.utils';
import type { DbType } from '@/lib/types';
import type {
  AuthMethod,
  ConnectionPreviewResult,
  DatasourcePayload,
  DatasourceRecord,
  EngineType,
  FileUploadResponse,
  TestConnectionResult,
} from '@/lib/types/interface/features/datasource.interface';


export default function ConnectionModal({
  db,
  existing,
  onClose,
  onCreated,
  onUpdated,
}: {
  /** Create mode: the engine-picker card that was clicked. */
  db?: DbType;
  /**
   * Edit mode: the datasource being repointed. Its connection fields seed the
   * form and its id drives the preview/apply endpoints. Mutually exclusive
   * with `db` in practice — `existing` wins when both are somehow supplied.
   */
  existing?: DatasourceRecord;
  onClose: () => void;
  /** Create mode only. */
  onCreated?: () => void;
  /** Edit mode only — fired after a successful apply. */
  onUpdated?: (updated: DatasourceRecord) => void;
}) {
  const isEdit = !!existing;

  // An existing record stores an EngineType ('postgresql'); a picker card
  // carries a UI slug ('postgres'). Normalise to EngineType either way.
  const engineId = (
    existing ? existing.engine : (TO_ENGINE[db?.id ?? ''] ?? 'postgresql')
  ) as EngineType;
  const display = ENGINE_DISPLAY[engineId] ?? ENGINE_DISPLAY.postgresql;
  const engineConfig = ENGINES[engineId] ?? ENGINES['postgresql'];
  const availableAuthMethods = engineConfig.authMethods;
  const tlsModes = engineConfig.tls?.modes ?? [];

  // Connection fields
  const [name, setName] = useState(existing?.name ?? '');
  const [host, setHost] = useState(existing?.host ?? '');
  const [port, setPort] = useState<string | number>(existing?.port ?? db?.port ?? '');
  // The record exposes `database_name`; the payload field is `database`.
  const [database, setDatabase] = useState(existing?.database_name ?? '');
  const [defaultSchema, setDefaultSchema] = useState(existing?.default_schema ?? '');
  const [oracleConnType, setOracleConnType] = useState<'service_name' | 'sid'>(
    (existing?.oracle_connection_type as 'service_name' | 'sid') ?? 'service_name',
  );

  // Auth
  const [authMethod, setAuthMethod] = useState<string>(
    existing?.auth_method ?? availableAuthMethods[0]?.value ?? 'password',
  );
  const [authCredentials, setAuthCredentials] = useState<
    Record<string, unknown>
  >({});

  // TLS
  // Spark Connect negotiates TLS on its own channel, so the toggle is hidden and off.
  const isDelta = engineId === 'delta_lakehouse';
  const [useTls, setUseTls] = useState(existing ? existing.tls_enabled : !isDelta);
  const [tlsMode, setTlsMode] = useState(
    existing?.tls_mode ?? engineConfig.tls?.defaultMode ?? DEFAULT_TLS_MODE[engineId] ?? '',
  );
  // DatasourceRecord deliberately does not expose verify_server_cert (it is
  // not sensitive, just never surfaced), so edit mode falls back to the same
  // secure default as create rather than guessing.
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
  // Edit mode. Keyed on a constant string rather than the URL because the id
  // varies per row — same convention as the page's other per-row triggers.
  const { trigger: triggerPreview } = useSWRMutation(
    'datasource-connection-preview',
    (_key: string, { arg }: { arg: { id: string; payload: DatasourcePayload } }) =>
      post<ConnectionPreviewResult, DatasourcePayload>(
        postConnectionPreview(arg.id), arg.payload,
      ),
  );
  const { trigger: triggerApply } = useSWRMutation(
    'datasource-connection-apply',
    (_key: string, { arg }: { arg: { id: string; payload: DatasourcePayload } }) =>
      put<DatasourceRecord, DatasourcePayload>(
        putDatasourceConnection(arg.id), arg.payload,
      ),
  );
  const [preview, setPreview] = useState<ConnectionPreviewResult | null>(null);

  /**
   * Monotonic id for test/preview requests.
   *
   * The connection inputs stay editable while a request is in flight (only
   * the footer buttons are disabled), so a user can click "Check impact",
   * then edit the host before the response lands. resetTest() nulls the
   * preview on that keystroke — but the earlier promise still resolves and
   * used to call setPreview(result), restoring a verdict computed against
   * the OLD values while handleApply() rebuilt its payload from the NEW ones.
   * The impact report then described something other than what was about to
   * be sent, which matters most for a `warn` verdict — exactly when the
   * operator is relying on it.
   *
   * A generation counter is more robust than disabling the inputs: it also
   * covers the identical race in handleTest(), and it doesn't fight the user
   * mid-edit.
   */
  const requestGeneration = useRef(0);

  function resetTest() {
    // Any in-flight test/preview is now describing stale input.
    requestGeneration.current += 1;
    setTestResult(null);
    setPreview(null);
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
      creds.wallet_location = res?.path;
      delete creds.walletFile;
      delete creds.walletFileName;
    }
    if (creds.keytabFile instanceof File) {
      const res = await triggerUpload({ file: creds.keytabFile, type: 'keytab' });
      creds.keytab_path = res?.path;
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
    // Editing a datasource that already has a wallet/keytab on the server:
    // the stored file is reused unless a new one is picked, so an unchanged
    // file is NOT a missing credential. (`keepsStoredFile` is only true when
    // the record already had credentials AND the auth method hasn't changed —
    // switching from password to wallet still demands an actual upload.)
    const keepsStoredFile =
      isEdit && !!existing?.has_credentials && existing.auth_method === authMethod;

    if (authMethod === 'wallet') {
      return authCredentials.walletFile instanceof File || keepsStoredFile;
    }
    if (authMethod === 'kerberos') {
      const hasPrincipal = !!((authCredentials.principal as string) ?? '').trim();
      return (
        (authCredentials.keytabFile instanceof File || keepsStoredFile) &&
        hasPrincipal
      );
    }
    // The bearer token is optional: an open Spark Connect server needs none.
    if (authMethod === 'windows' || authMethod === 'spark_connect') return true;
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
    const generation = requestGeneration.current;
    try {
      const { credentials, tlsExtra } = await resolveUploads();
      const result = await triggerTest(buildPayload(credentials, tlsExtra));
      if (!result) return;
      // The form changed while this was in flight — its answer describes
      // inputs the user has already replaced.
      if (generation !== requestGeneration.current) return;
      setResolvedCredentials(credentials);
      setResolvedTlsExtra(tlsExtra);
      setTestResult({
        success: result.success,
        latency_ms: result.latency_ms,
        message: result.message,
      });
    } catch (err) {
      if (generation !== requestGeneration.current) return;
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
    try {
      const creds = resolvedCredentials ?? authCredentials;
      const tlsExtra = resolvedTlsExtra ?? {};
      await triggerCreate(buildPayload(creds, tlsExtra));
      onCreated?.();
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to save connection');
    } finally {
      setSaving(false);
    }
  }

  /**
   * Edit mode step 1 — dry run. Reports how much of the existing annotation
   * work survives repointing at these details. Writes nothing server-side.
   */
  async function handlePreview() {
    if (!canTest || !existing) return;
    setTesting(true);
    // resetTest() already nulls the preview — the extra setPreview(null) that
    // used to sit here was redundant.
    resetTest();
    const generation = requestGeneration.current;
    try {
      const { credentials, tlsExtra } = await resolveUploads();
      const payload = buildPayload(credentials, tlsExtra);
      const result = await triggerPreview({ id: existing.id, payload });
      if (!result) return;
      // Discard a verdict computed against inputs the user has since edited —
      // see requestGeneration.
      if (generation !== requestGeneration.current) return;

      setResolvedCredentials(credentials);
      setResolvedTlsExtra(tlsExtra);
      setPreview(result);
      // Mirror the connection outcome into the shared pill so both modes
      // surface a failed handshake the same way.
      setTestResult({
        success: result.connection.success,
        latency_ms: result.connection.latency_ms,
        message: result.connection.message,
      });
    } catch (err) {
      if (generation !== requestGeneration.current) return;
      setTestResult({
        success: false,
        message: err instanceof Error ? err.message : 'Preview failed',
      });
    } finally {
      setTesting(false);
    }
  }

  /**
   * Edit mode step 2 — apply. The server re-runs the same overlap check and
   * 409s on a blocked verdict, so this button being enabled is a convenience,
   * not the actual guard.
   */
  async function handleApply() {
    if (!existing || !preview || preview.verdict === 'blocked') return;
    setSaving(true);
    try {
      const creds = resolvedCredentials ?? authCredentials;
      const tlsExtra = resolvedTlsExtra ?? {};
      const updated = await triggerApply({
        id: existing.id,
        payload: buildPayload(creds, tlsExtra),
      });
      const kept = preview.overlap.matched_count;
      toast.success(
        kept > 0
          ? `Connection updated — ${kept} annotated table${kept === 1 ? '' : 's'} kept.`
          : 'Connection updated.',
      );
      if (updated) onUpdated?.(updated);
      onClose();
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : 'Failed to update connection',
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
    // ModalPortal: renders on document.body. This modal is rendered inside
    // the Data Source page's `.page-inner.fade-up`, whose lingering transform
    // made the fixed overlay position against the PAGE box — it appeared in
    // one part of the page only. Also locks background scroll. Escape is not
    // wired here on purpose: an accidental Escape mid-connection would lose a
    // half-typed credential form. See component/modal/Modal.tsx.
    <ModalPortal>
    <div className="overlay" onClick={onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 520 }}
      >
        <div className="modal-head">
          <DBLogo
            slug={display.slug}
            size={38}
            radius={10}
            letter={display.letter}
            color={display.color}
          />
          <div>
            <h2>
              {isEdit ? `Update ${existing?.name}` : `Connect ${db?.name ?? display.label}`}
            </h2>
            {isEdit && (
              <div className="faint" style={{ fontSize: 12 }}>
                Annotations are kept — only tables that disappear are marked stale.
              </div>
            )}
          </div>
          <button className="icon-btn x" onClick={onClose}>
            <Icon name="x" />
          </button>
        </div>

        <div className="modal-body">
          <div className="grid" style={{ gap: 14 }}>

            {/* ── Connection fields ── */}
            <div className="field">
              <label>
                Connection name
                {isEdit && (
                  <span className="faint" style={{ fontWeight: 400, marginLeft: 6 }}>
                    — cannot be changed
                  </span>
                )}
              </label>
              <input
                className="input"
                placeholder={
                  engineId === 'oracle'
                    ? 'e.g. Core Banking'
                    : `e.g. ${db?.name ?? display.label}`
                }
                value={name}
                /* Immutable after creation: Keycloak access roles are derived
                   from the name as feat:{name}:read and the role sync never
                   renames, so changing it here would silently revoke every
                   user's existing grant on this data source. */
                disabled={isEdit}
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
                placeholder={engineId === 'oracle' ? 'COREPDB' : isDelta ? 'spark_catalog' : 'analytics'}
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
                  engineId === 'oracle' ? 'ANALYTICS_OWNER' : isDelta ? 'default' : 'public'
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
                    value={(authCredentials.wallet_password as string) ?? ''}
                    onChange={(e) => {
                      setAuthCredentials((p) => ({
                        ...p,
                        wallet_password: e.target.value,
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

            {/* ── Spark Connect (Delta Lakehouse) ── */}
            {authMethod === 'spark_connect' && (
              <div className="field">
                <label>Bearer token (optional)</label>
                <input
                  className="input mono"
                  type="password"
                  autoComplete="off"
                  placeholder="Leave empty for an open server"
                  value={(authCredentials.token as string) ?? ''}
                  onChange={(e) => {
                    setAuthCredentials((p) => ({ ...p, token: e.target.value }));
                    resetTest();
                  }}
                />
                <div style={infoBoxStyle}>
                  A token makes the connection use TLS. If the server does not
                  use TLS, leave this empty.
                </div>
              </div>
            )}

            {/* ── TLS toggle (not for Spark Connect, see isDelta) ── */}
            {!isDelta && (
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
            )}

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
                      color: 'var(--warn)',
                      background: 'var(--warn-soft)',
                      border: '1px solid color-mix(in oklab, var(--warn) 34%, transparent)',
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

            {/* Impact report — edit mode only. The verdict is the server's,
                and Apply re-checks it, so this is a explanation rather than
                the enforcement point. */}
            {isEdit && preview && (
              <div
                className="card card-pad"
                style={{
                  background:
                    preview.verdict === 'blocked'
                      ? 'var(--danger-soft)'
                      : preview.verdict === 'warn'
                        ? 'var(--warn-soft)'
                        : 'var(--surface-2)',
                  border: 'none',
                }}
              >
                <div className="row" style={{ gap: 8, alignItems: 'center', marginBottom: 6 }}>
                  <span
                    className={
                      'pill ' +
                      (preview.verdict === 'blocked'
                        ? 'pill-red'
                        : preview.verdict === 'warn'
                          ? 'pill-amber'
                          : 'pill-green')
                    }
                    style={{ fontSize: 10.5 }}
                  >
                    {preview.verdict === 'blocked'
                      ? 'Update blocked'
                      : preview.verdict === 'warn'
                        ? 'Review recommended'
                        : 'Safe to apply'}
                  </span>
                  {preview.schema_renamed && (
                    <span className="pill" style={{ fontSize: 10.5 }}>
                      Schema {preview.current.schema_name} → {preview.incoming.schema_name}
                    </span>
                  )}
                  {preview.engine_changed && (
                    <span className="pill pill-amber" style={{ fontSize: 10.5 }}>
                      Engine changed
                    </span>
                  )}
                </div>

                <p className="muted" style={{ margin: 0, fontSize: 12.5, lineHeight: 1.5 }}>
                  {preview.reason}
                </p>

                {/* Table-level overlap stats only mean something once we actually
                    connected and compared live tables against annotations. When
                    the connection itself failed, matched is trivially 0 and
                    "missing" is trivially every annotated table — that's not real
                    impact data, it's just noise on top of the reason above, which
                    already says exactly what the admin needs to fix. */}
                {preview.connection.success && preview.current.annotated_table_count > 0 && (
                  <div
                    className="row"
                    style={{ gap: 14, marginTop: 10, flexWrap: 'wrap', fontSize: 12.5 }}
                  >
                    <span>
                      <b>{preview.overlap.matched_count}</b> table
                      {preview.overlap.matched_count === 1 ? '' : 's'} retained
                    </span>
                    {preview.overlap.missing_count > 0 && (
                      <span style={{ color: 'var(--danger)' }}>
                        <b>{preview.overlap.missing_count}</b> table
                        {preview.overlap.missing_count === 1 ? '' : 's'} will be marked stale
                      </span>
                    )}
                    {preview.overlap.added_count > 0 && (
                      <span className="faint">
                        <b>{preview.overlap.added_count}</b> new table
                        {preview.overlap.added_count === 1 ? '' : 's'} to annotate
                      </span>
                    )}
                  </div>
                )}

                {preview.connection.success && preview.overlap.missing.length > 0 && (
                  <div className="mono faint" style={{ fontSize: 11.5, marginTop: 8 }}>
                    Tables to be marked stale: {preview.overlap.missing.slice(0, 8).join(', ')}
                    {preview.overlap.missing.length > 8
                      ? ` +${preview.overlap.missing.length - 8} more`
                      : ''}
                  </div>
                )}
              </div>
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
            {/* Suppressed once an edit-mode preview exists: when the connection
                itself fails, the backend's blocked-verdict `reason` IS
                `connection.message` verbatim (see service.py's
                `preview_connection_update`), so the Impact report card above
                already shows this exact text — repeating it here read as the
                same error rendered twice. Still shown when the preview call
                never got that far (network/transport error, `preview` still
                null) or in create mode, where there is no Impact report card
                to cover it. */}
            {testResult && !testResult.success && !(isEdit && preview) && (
              <div
                className="pill pill-red"
                style={{ alignSelf: 'flex-start', padding: '6px 12px' }}
              >
                ⚠ {testResult.message || 'Connection failed'}
              </div>
            )}
          </div>
        </div>

        <div className="modal-foot">
          <button
            className="btn btn-ghost"
            onClick={isEdit ? handlePreview : handleTest}
            disabled={testing || saving || !canTest}
          >
            <Icon name="plug" size={14} />
            {testing
              ? (isEdit ? 'Checking…' : 'Testing…')
              : (isEdit ? 'Check impact' : 'Test connection')}
          </button>
          {isEdit ? (
            <button
              className="btn btn-primary"
              onClick={handleApply}
              disabled={!preview || preview.verdict === 'blocked' || saving}
              title={
                !preview
                  ? 'Run "Check impact" first'
                  : preview.verdict === 'blocked'
                    ? 'This change is blocked — see the report above'
                    : undefined
              }
            >
              <Icon name="check" size={14} />
              {saving ? 'Updating…' : 'Apply update'}
            </button>
          ) : (
            <button
              className="btn btn-primary"
              onClick={handleSave}
              disabled={!testResult?.success || saving}
            >
              <Icon name="check" size={14} />
              {saving ? 'Connecting…' : 'Connect'}
            </button>
          )}
        </div>
      </div>
    </div>
    </ModalPortal>
  );
}
