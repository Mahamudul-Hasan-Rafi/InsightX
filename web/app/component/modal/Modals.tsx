"use client";

import { useEffect, useMemo, useState } from "react";
import useSWR, { mutate } from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import { NOTIFICATIONS } from "@/lib/dummy-data";
import { useAuth } from "@/app/component/auth/AuthProvider";
import { hasRole } from "@/lib/utils/roles.utils";
import { get, del, put, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import {
  deleteArtifact,
  deleteOpenrouterKey,
  getArtifactDownloadUrl,
  getArtifacts,
  getModelConfig,
  getModelConfigAvailableCloud,
  getModelConfigAvailableLocal,
  postModelConfigTestOpenrouter,
  putModelConfig,
} from "@/config/url.config";
import type {
  ArtifactDownloadResult,
  ArtifactListResult,
  ArtifactSummary,
} from "@/lib/types/interface/features/artifact.interface";
import type {
  AvailableCloudModelsResponse,
  AvailableLocalModelsResponse,
  ModelConfig,
  ModelConfigUpsert,
  ModelPurpose,
  ModelProvider,
  TestOpenRouterKeyRequest,
  TestOpenRouterKeyResponse,
} from "@/lib/types/interface/features/modelConfig.interface";

function initials(name?: string, email?: string): string {
  const source = (name ?? email ?? "?").trim();
  const parts = source.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return source.slice(0, 2).toUpperCase();
}

/* ─── Settings Modal (M9 — real, SWR-driven) ────────────────────────────────
 *
 * Loads the tenant's effective model config from the backend, lets an admin
 * edit local/cloud picks per task, and saves via PUT. Non-admin users see
 * the same modal with all inputs disabled — the effective config is useful
 * context even if you can't edit it.
 *
 * The API key is never returned by the backend. `has_api_key` says whether
 * one is stored; the input renders masked-with-placeholder in that state
 * and only sends a new value when the admin types one.
 */
const TASKS: Array<{ purpose: ModelPurpose; label: string; description: string }> = [
  { purpose: "sql",        label: "SQL generation",     description: "Turns your question into a database query." },
  { purpose: "narrative",  label: "Narrative writing",  description: "Explains query results in plain English." },
  { purpose: "annotation", label: "Column annotation",  description: "Writes AI-suggested table/column descriptions." },
  { purpose: "embed",      label: "Embeddings",         description: "Powers semantic table search. Local-only (index is dim-locked)." },
];

export function SettingsModal({ onClose }: { onClose: () => void }) {
  const { user } = useAuth();
  const isAdmin = hasRole(user.roles, "insightx-admin");

  // ── Effective config from backend ────────────────────────────────────
  const { data: config, isLoading, error } = useSWR<ModelConfig>(
    getModelConfig,
    get,
  );

  // ── Available models (populate the dropdowns) ────────────────────────
  const { data: localModels } = useSWR<AvailableLocalModelsResponse>(
    getModelConfigAvailableLocal,
    get,
  );
  // Fetch cloud catalog only when it's usable — needs a saved key.
  const cloudUrl = config?.has_api_key ? getModelConfigAvailableCloud : null;
  const { data: cloudModels } = useSWR<AvailableCloudModelsResponse>(cloudUrl, get);

  // ── Local draft state ────────────────────────────────────────────────
  // `draft` holds ONLY the fields the admin has changed since the modal
  // opened. On save we send just those, so the backend leaves everything
  // else alone (mirrors GlossaryTermUpdate's partial-update convention).
  const [draft, setDraft] = useState<ModelConfigUpsert>({});
  // Fresh key the admin has typed. `null` = no change (keep existing);
  // "" = wipe the key; non-empty = replace.
  const [pendingKey, setPendingKey] = useState<string | null>(null);
  // "Verify key" pill state — { ok: true|false, message } after each probe.
  const [verifyResult, setVerifyResult] = useState<TestOpenRouterKeyResponse | null>(null);

  // Live view = server value overlaid with local edits.
  const view: ModelConfig | null = useMemo(() => {
    if (!config) return null;
    return { ...config, ...draft } as ModelConfig;
  }, [config, draft]);

  // Reset the verify result whenever the pending key or endpoint changes.
  useEffect(() => setVerifyResult(null), [pendingKey, draft.openrouter_endpoint]);

  const setField = <K extends keyof ModelConfigUpsert>(k: K, v: ModelConfigUpsert[K]) =>
    setDraft((d) => ({ ...d, [k]: v }));

  // ── Save ─────────────────────────────────────────────────────────────
  const { trigger: triggerSave, isMutating: isSaving } = useSWRMutation<
    ModelConfig,
    Error,
    string,
    ModelConfigUpsert
  >(putModelConfig, (url, { arg }) => put<ModelConfig, ModelConfigUpsert>(url, arg));

  async function handleSave() {
    if (!isAdmin) return;
    const payload: ModelConfigUpsert = { ...draft };
    if (pendingKey !== null) payload.openrouter_api_key = pendingKey;
    try {
      const updated = await triggerSave(payload);
      // Refresh both the main config SWR key and the cloud-models catalog
      // (whose availability toggles with has_api_key).
      mutate(getModelConfig, updated, { revalidate: false });
      mutate(getModelConfigAvailableCloud);
      toast.success("Settings saved.");
      onClose();
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : "Save failed.";
      toast.error(message);
    }
  }

  // ── Verify key (never persists) ──────────────────────────────────────
  const { trigger: triggerVerify, isMutating: isVerifying } = useSWRMutation<
    TestOpenRouterKeyResponse,
    Error,
    string,
    TestOpenRouterKeyRequest
  >(postModelConfigTestOpenrouter, (url, { arg }) =>
    post<TestOpenRouterKeyResponse, TestOpenRouterKeyRequest>(url, arg),
  );

  async function handleVerifyKey() {
    if (!isAdmin) return;
    if (!pendingKey) return; // nothing to test
    try {
      const result = await triggerVerify({
        api_key: pendingKey,
        endpoint: (draft.openrouter_endpoint ?? config?.openrouter_endpoint) || undefined,
      });
      setVerifyResult(result);
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : "Verification failed.";
      setVerifyResult({ ok: false, message });
    }
  }

  // ── Wipe saved API key ───────────────────────────────────────────────
  const { trigger: triggerWipe, isMutating: isWiping } = useSWRMutation<
    ModelConfig,
    Error,
    string
  >(deleteOpenrouterKey, (url) => del<ModelConfig>(url));

  async function handleWipeKey() {
    if (!isAdmin || !config?.has_api_key) return;
    if (!window.confirm("Remove the saved OpenRouter API key and disable cloud models?")) return;
    try {
      const updated = await triggerWipe();
      mutate(getModelConfig, updated, { revalidate: false });
      setDraft({});
      setPendingKey(null);
      setVerifyResult(null);
      toast.success("OpenRouter key removed.");
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : "Could not remove key.";
      toast.error(message);
    }
  }

  // ── Model pickers per task ───────────────────────────────────────────
  // The embed task locks to local; SQL/narrative/annotation can flip to cloud.
  function providerForTask(purpose: ModelPurpose): ModelProvider {
    if (purpose === "embed") return "ollama";
    if (!view) return "ollama";
    return purpose === "sql"
      ? view.provider_sql
      : purpose === "narrative"
        ? view.provider_narrative
        : view.provider_annotation;
  }

  function setProviderForTask(purpose: ModelPurpose, provider: ModelProvider) {
    if (purpose === "embed") return;
    const key = ("provider_" + purpose) as "provider_sql" | "provider_narrative" | "provider_annotation";
    setField(key, provider);
  }

  function modelForTask(purpose: ModelPurpose): string {
    if (!view) return "";
    const provider = providerForTask(purpose);
    if (provider === "openrouter") {
      return (view as unknown as Record<string, string | null>)[
        `openrouter_${purpose}_model`
      ] ?? "";
    }
    return (view as unknown as Record<string, string>)[`ollama_${purpose}_model`] ?? "";
  }

  function setModelForTask(purpose: ModelPurpose, value: string) {
    const provider = providerForTask(purpose);
    if (provider === "openrouter" && purpose !== "embed") {
      const key = ("openrouter_" + purpose + "_model") as
        | "openrouter_sql_model"
        | "openrouter_narrative_model"
        | "openrouter_annotation_model";
      setField(key, value);
    } else {
      const key = ("ollama_" + purpose + "_model") as
        | "ollama_sql_model"
        | "ollama_narrative_model"
        | "ollama_annotation_model"
        | "ollama_embed_model";
      setField(key, value);
    }
  }

  // Dropdown options for a given task: intersect installed local models
  // (Ollama /api/tags) with the embed allow-list for the embed task.
  function optionsForTask(purpose: ModelPurpose): string[] {
    const provider = providerForTask(purpose);
    if (provider === "openrouter") {
      return cloudModels?.models.map((m) => m.id) ?? [];
    }
    if (purpose === "embed") {
      return localModels?.embed_candidates.map((m) => m.name) ?? [];
    }
    return localModels?.all_models.map((m) => m.name) ?? [];
  }

  // ── Render ───────────────────────────────────────────────────────────
  return (
    <div className="overlay" onClick={onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 680 }}
      >
        <div className="modal-head">
          <Icon name="settings" size={19} style={{ color: "var(--accent-text)" }} />
          <h2>Model Settings</h2>
          <button className="icon-btn x" onClick={onClose}>
            <Icon name="x" />
          </button>
        </div>

        <div className="modal-body">
          {/* Non-admin read-only banner */}
          {!isAdmin && (
            <div
              className="card card-pad"
              style={{ marginBottom: 16, background: "var(--surface-2)", fontSize: 12.5 }}
            >
              You&apos;re viewing the current effective configuration. Only tenant admins
              can change these settings.
            </div>
          )}

          {isLoading && <p className="muted">Loading current configuration…</p>}
          {error && (
            <div className="card card-pad" style={{ background: "var(--danger-soft)", marginBottom: 16 }}>
              Failed to load configuration. {error instanceof Error ? error.message : ""}
            </div>
          )}

          {view && (
            <>
              {/* Cloud toggle at top — gates the cloud/local radios below */}
              <div
                className="between"
                style={{
                  marginBottom: 18,
                  paddingBottom: 14,
                  borderBottom: "1px solid var(--border-soft)",
                }}
              >
                <div>
                  <b style={{ fontSize: 13.5 }}>Use cloud-hosted models (OpenRouter)</b>
                  <p className="muted" style={{ margin: "2px 0 0", fontSize: 12.5 }}>
                    Requires a saved API key. When off, all tasks use local Ollama.
                  </p>
                </div>
                <button
                  className={"toggle" + (view.use_cloud ? " on" : "")}
                  onClick={() => setField("use_cloud", !view.use_cloud)}
                  aria-label="toggle cloud"
                  disabled={!isAdmin}
                >
                  <span className="toggle-knob" />
                </button>
              </div>

              {/* Ollama base URL */}
              <div className="field" style={{ marginBottom: 14 }}>
                <label>Ollama base URL</label>
                <input
                  className="input mono"
                  value={view.ollama_base_url}
                  onChange={(e) => setField("ollama_base_url", e.target.value)}
                  disabled={!isAdmin}
                  placeholder="http://10.11.200.99:11434"
                />
              </div>

              {/* Four task rows */}
              <div className="grid" style={{ gap: 12 }}>
                {TASKS.map((task) => {
                  const provider = providerForTask(task.purpose);
                  const options = optionsForTask(task.purpose);
                  const currentModel = modelForTask(task.purpose);
                  const isEmbed = task.purpose === "embed";
                  const canPickCloud = view.use_cloud && !isEmbed;
                  return (
                    <div
                      key={task.purpose}
                      className="card card-pad"
                      style={{ background: "var(--surface-2)" }}
                    >
                      <div style={{ marginBottom: 10 }}>
                        <b style={{ fontSize: 13.5 }}>{task.label}</b>
                        <p className="muted" style={{ margin: "2px 0 0", fontSize: 12 }}>
                          {task.description}
                        </p>
                      </div>

                      {/* Provider radio-pair (embed locks to local) */}
                      <div className="row" style={{ gap: 12, marginBottom: 10 }}>
                        <label className="row" style={{ gap: 6, cursor: canPickCloud ? "pointer" : "default" }}>
                          <input
                            type="radio"
                            checked={provider === "ollama"}
                            onChange={() => setProviderForTask(task.purpose, "ollama")}
                            disabled={!isAdmin || isEmbed}
                          />
                          <span>Local (Ollama)</span>
                        </label>
                        <label
                          className="row"
                          style={{
                            gap: 6,
                            cursor: canPickCloud && isAdmin ? "pointer" : "not-allowed",
                            opacity: canPickCloud ? 1 : 0.5,
                          }}
                        >
                          <input
                            type="radio"
                            checked={provider === "openrouter"}
                            onChange={() => setProviderForTask(task.purpose, "openrouter")}
                            disabled={!isAdmin || !canPickCloud}
                          />
                          <span>Cloud (OpenRouter)</span>
                        </label>
                      </div>

                      {/* Model dropdown */}
                      <select
                        className="select"
                        value={currentModel}
                        onChange={(e) => setModelForTask(task.purpose, e.target.value)}
                        disabled={!isAdmin}
                      >
                        {/* Preserve the currently saved value even if not in the fetched list */}
                        {currentModel && !options.includes(currentModel) && (
                          <option value={currentModel}>{currentModel} (saved)</option>
                        )}
                        {options.length === 0 && !currentModel && (
                          <option value="">
                            {provider === "openrouter"
                              ? "No cloud models — save an API key first."
                              : "No models detected on the Ollama server."}
                          </option>
                        )}
                        {options.map((name) => (
                          <option key={name} value={name}>
                            {name}
                          </option>
                        ))}
                      </select>
                    </div>
                  );
                })}
              </div>

              {/* Cloud model credentials — only when cloud toggle is on */}
              {view.use_cloud && (
                <div
                  className="card card-pad fade-up"
                  style={{ marginTop: 18, background: "var(--surface-2)" }}
                >
                  <div className="row" style={{ alignItems: "center", gap: 9, marginBottom: 14 }}>
                    <Icon name="cloud" size={18} style={{ color: "var(--purple)" }} />
                    <b style={{ fontSize: 13.5 }}>OpenRouter credentials</b>
                    {view.has_api_key && pendingKey === null ? (
                      <span className="pill pill-green" style={{ marginLeft: "auto" }}>
                        Key saved
                      </span>
                    ) : (
                      <span className="pill pill-purple" style={{ marginLeft: "auto" }}>
                        Required
                      </span>
                    )}
                  </div>
                  <div className="grid" style={{ gap: 12 }}>
                    <div className="field">
                      <label>Provider API key</label>
                      <input
                        className="input mono"
                        type="password"
                        placeholder={
                          view.has_api_key
                            ? "•••••••••••••••••••• (leave blank to keep saved key)"
                            : "sk-or-v1-••••••••••••••••••••"
                        }
                        value={pendingKey ?? ""}
                        onChange={(e) => setPendingKey(e.target.value || (view.has_api_key ? null : ""))}
                        disabled={!isAdmin}
                      />
                    </div>
                    <div className="row" style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                      <button
                        className="btn btn-subtle btn-sm"
                        onClick={handleVerifyKey}
                        disabled={!isAdmin || !pendingKey || isVerifying}
                      >
                        {isVerifying ? "Verifying…" : "Verify key"}
                      </button>
                      {verifyResult && (
                        <span
                          className={"pill " + (verifyResult.ok ? "pill-green" : "pill-red")}
                          style={{ fontSize: 11 }}
                        >
                          {verifyResult.ok
                            ? `Valid${verifyResult.label ? ` — ${verifyResult.label}` : ""}`
                            : `Invalid: ${verifyResult.message ?? "unknown error"}`}
                        </span>
                      )}
                      {view.has_api_key && (
                        <button
                          className="btn btn-ghost btn-sm"
                          onClick={handleWipeKey}
                          disabled={!isAdmin || isWiping}
                          style={{ marginLeft: "auto", color: "var(--danger)" }}
                        >
                          {isWiping ? "Removing…" : "Remove saved key"}
                        </button>
                      )}
                    </div>
                    <div className="field">
                      <label>Endpoint (optional)</label>
                      <input
                        className="input mono"
                        placeholder="https://openrouter.ai/api/v1"
                        value={view.openrouter_endpoint ?? ""}
                        onChange={(e) => setField("openrouter_endpoint", e.target.value)}
                        disabled={!isAdmin}
                      />
                    </div>
                    <p className="faint" style={{ fontSize: 11.5, margin: 0, lineHeight: 1.5 }}>
                      Credentials are AES-256-GCM encrypted at rest and never returned by
                      the API. Data sent to cloud models leaves your on-prem environment —
                      confirm this complies with your data policy.
                    </p>
                  </div>
                </div>
              )}
            </>
          )}
        </div>

        <div className="modal-foot">
          <button className="btn btn-ghost" onClick={onClose} disabled={isSaving}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            onClick={handleSave}
            disabled={!isAdmin || isSaving || !view}
          >
            {isSaving ? "Saving…" : "Save settings"}
          </button>
        </div>
      </div>
    </div>
  );
}

/* ─── Notifications Drawer ─── */
export function NotificationsDrawer({ onClose }: { onClose: () => void }) {
  const unreadCount = NOTIFICATIONS.filter((n) => n.unread).length;

  return (
    <div className="drawer-wrap">
      <div className="drawer-scrim" onClick={onClose} />
      <div className="drawer">
        <div className="modal-head">
          <Icon name="bell" size={19} style={{ color: "var(--accent-text)" }} />
          <h2>Notifications</h2>
          {unreadCount > 0 && (
            <span className="pill pill-red" style={{ marginLeft: 4 }}>
              {unreadCount} new
            </span>
          )}
          <button
            className="icon-btn x"
            onClick={onClose}
            style={{ marginLeft: "auto" }}
          >
            <Icon name="x" />
          </button>
        </div>
        <div style={{ overflowY: "auto", flex: 1 }}>
          {NOTIFICATIONS.map((n, i) => (
            <div className={"notif-item" + (n.unread ? " unread" : "")} key={i}>
              <div className={"notif-ic " + n.tint}>
                <Icon name={n.icon} />
              </div>
              <div className="notif-body" style={{ flex: 1 }}>
                <b>{n.title}</b>
                <p>{n.body}</p>
                <span className="t">{n.time} ago</span>
              </div>
              {n.unread && (
                <span
                  style={{
                    width: 8,
                    height: 8,
                    borderRadius: 99,
                    background: "var(--accent)",
                    flexShrink: 0,
                    marginTop: 4,
                  }}
                />
              )}
            </div>
          ))}
        </div>
        <div className="modal-foot" style={{ justifyContent: "space-between" }}>
          <button className="btn btn-subtle btn-sm">
            <Icon name="check" size={13} /> Mark all read
          </button>
          <button className="btn btn-ghost btn-sm">
            Notification settings
          </button>
        </div>
      </div>
    </div>
  );
}

/* ─── Profile Drawer ─── */
export function ProfileDrawer({ onClose }: { onClose: () => void }) {
  const { user, logout } = useAuth();
  const displayName = user?.name ?? user?.username ?? "Signed-in user";
  const email = user?.email ?? "";
  // Show only realm roles (e.g. "insightx-analyst").
  // Client feature roles (feat:*:*) are operational guards, not display labels.
  const realmRoles = (user?.roles ?? []).filter((r) => !r.includes(":"));

  return (
    <div className="drawer-wrap drawer-left">
      <div className="drawer-scrim" onClick={onClose} />
      <div className="drawer">
        <div className="modal-head">
          <h2>Profile</h2>
          <button
            className="icon-btn x"
            onClick={onClose}
            style={{ marginLeft: "auto" }}
          >
            <Icon name="x" />
          </button>
        </div>
        <div className="modal-body" style={{ flex: 1 }}>
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              gap: 10,
              padding: "8px 0 20px",
              borderBottom: "1px solid var(--border-soft)",
            }}
          >
            <div
              className="avatar"
              style={{
                width: 68,
                height: 68,
                fontSize: 24,
                background:
                  "linear-gradient(140deg, oklch(0.62 0.15 28), oklch(0.58 0.16 350))",
              }}
            >
              {initials(user?.name, user?.email)}
            </div>
            <div style={{ textAlign: "center" }}>
              <div style={{ fontSize: 17, fontWeight: 800 }}>{displayName}</div>
              {email && (
                <div className="faint" style={{ fontSize: 13 }}>
                  {email}
                </div>
              )}
            </div>
            {realmRoles.length > 0 && (
              <div
                className="row"
                style={{ gap: 7, flexWrap: "wrap", justifyContent: "center" }}
              >
                {realmRoles.map((r) => (
                  <span key={r} className="pill pill-purple">
                    {r}
                  </span>
                ))}
              </div>
            )}
          </div>

          <div className="grid" style={{ gap: 14, marginTop: 20 }}>
            <div className="field">
              <label>Display name</label>
              <input className="input" defaultValue={displayName} readOnly />
            </div>
            <div className="field">
              <label>Email</label>
              <input className="input mono" defaultValue={email} readOnly />
            </div>
            <div className="field">
              <label>Username</label>
              <input
                className="input mono"
                defaultValue={user?.username ?? ""}
                readOnly
              />
            </div>
            <p
              className="faint"
              style={{ fontSize: 11.5, margin: 0, lineHeight: 1.5 }}
            >
              Profile details are managed in Keycloak (SSO). Update them in your
              identity provider to change them here.
            </p>
          </div>
        </div>
        <div className="modal-foot" style={{ justifyContent: "flex-end" }}>
          <button className="btn btn-danger btn-sm" onClick={logout}>
            <Icon name="logout" size={14} /> Sign out
          </button>
        </div>
      </div>
    </div>
  );
}

/* ─── Shared Files Drawer (M4) ───────────────────────────────────────────────
   Lists this user's chat artifacts — CSV exports of query results and the
   JSON chart spec behind any visualization — auto-archived to MinIO by
   app/modules/chat/service.py's run_message_pipeline() after every
   successful chat turn. The Messenger/Teams "shared files" panel analogue
   for InsightX: a running history of everything a chat has produced,
   independent of scrolling back through the conversation itself. */

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i += 1;
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[i]}`;
}

const ARTIFACT_ICON_CLASS: Record<ArtifactSummary["artifact_type"], string> = {
  csv: "blue",
  chart_spec: "purple",
  chart_image: "green",
  pdf_report: "amber",
  excel_export: "green",
};
const ARTIFACT_ICON_NAME: Record<ArtifactSummary["artifact_type"], string> = {
  csv: "table",
  chart_spec: "chart",
  chart_image: "image",
  pdf_report: "table",
  excel_export: "table",
};
const ARTIFACT_TYPE_LABEL: Record<ArtifactSummary["artifact_type"], string> = {
  csv: "CSV export",
  chart_spec: "Chart spec",
  chart_image: "Chart image",
  pdf_report: "PDF report",
  excel_export: "Excel export",
};

function timeAgo(iso: string): string {
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  return new Date(iso).toLocaleDateString();
}

export function ArtifactsDrawer({ onClose }: { onClose: () => void }) {
  const [busyId, setBusyId] = useState<string | null>(null);

  // SWR (not a one-shot useEffect fetch) so a fresh chat-turn's artifacts —
  // revalidated via mutate(getArtifacts(50, 0)) from web/app/insight/page.tsx
  // right after the "done" socket event — show up here immediately, even if
  // this drawer was already open when the turn finished.
  const {
    data,
    isLoading: loading,
    error,
  } = useSWR<ArtifactListResult>(getArtifacts(50, 0), get);
  const items = data?.items ?? [];

  useEffect(() => {
    if (error) {
      toast.error(
        error instanceof Error ? error.message : "Failed to load shared files",
      );
    }
  }, [error]);

  // Imperative triggers (useSWRMutation) over the common fetcher — keyed on
  // a constant string, not a URL, since the target artifact varies per row
  // (same convention as web/app/datasource/page.tsx's triggerRetest/
  // triggerDeactivate). `busyId` still tracks which row is in flight, since
  // isMutating is per-hook-instance, not per-argument.
  const { trigger: triggerDownload } = useSWRMutation(
    "artifact-download",
    (_key: string, { arg }: { arg: string }) =>
      get<ArtifactDownloadResult>(getArtifactDownloadUrl(arg)),
  );
  const { trigger: triggerDelete } = useSWRMutation(
    "artifact-delete",
    (_key: string, { arg }: { arg: string }) => del(deleteArtifact(arg)),
  );

  async function handleDownload(artifact: ArtifactSummary) {
    setBusyId(artifact.id);
    try {
      const result = await triggerDownload(artifact.id);
      if (!result) return;
      // MinIO serves the bytes directly to the browser via the pre-signed
      // URL — the FastAPI backend is never in this download's data path.
      const a = document.createElement("a");
      a.href = result.download_url;
      a.download = artifact.filename;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.click();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Download failed");
    } finally {
      setBusyId(null);
    }
  }

  async function handleDelete(artifact: ArtifactSummary) {
    setBusyId(artifact.id);
    try {
      await triggerDelete(artifact.id);
      mutate<ArtifactListResult>(
        getArtifacts(50, 0),
        (prev) =>
          prev && {
            ...prev,
            items: prev.items.filter((a) => a.id !== artifact.id),
          },
        { revalidate: false },
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to delete file");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="drawer-wrap">
      <div className="drawer-scrim" onClick={onClose} />
      <div className="drawer">
        <div className="modal-head">
          <Icon name="doc" size={19} style={{ color: "var(--accent-text)" }} />
          <h2>Shared files</h2>
          {items.length > 0 && (
            <span className="pill" style={{ marginLeft: 4 }}>
              {items.length}
            </span>
          )}
          <button
            className="icon-btn x"
            onClick={onClose}
            style={{ marginLeft: "auto" }}
          >
            <Icon name="x" />
          </button>
        </div>
        <div style={{ overflowY: "auto", flex: 1 }}>
          {loading && (
            <div className="faint" style={{ padding: 20, fontSize: 13 }}>
              Loading…
            </div>
          )}
          {!loading && items.length === 0 && (
            <div className="faint" style={{ padding: 20, fontSize: 13 }}>
              Files you generate in chat — result exports and charts — will show
              up here.
            </div>
          )}
          {items.map((a) => (
            <div
              key={a.id}
              className="notif-item"
              style={{ opacity: busyId === a.id ? 0.6 : 1 }}
            >
              <div
                className={"notif-ic " + ARTIFACT_ICON_CLASS[a.artifact_type]}
              >
                <Icon name={ARTIFACT_ICON_NAME[a.artifact_type]} />
              </div>
              <div className="notif-body" style={{ flex: 1, minWidth: 0 }}>
                <b
                  style={{
                    display: "block",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {a.title}
                </b>
                <p style={{ margin: "2px 0 0" }}>
                  {formatBytes(a.size_bytes)} ·{" "}
                  {ARTIFACT_TYPE_LABEL[a.artifact_type]}
                </p>
                <span className="t">{timeAgo(a.created_at)}</span>
              </div>
              <div className="row" style={{ gap: 4, flexShrink: 0 }}>
                <button
                  className="icon-btn"
                  title="Download"
                  disabled={busyId === a.id}
                  onClick={() => handleDownload(a)}
                >
                  <Icon name="download" size={14} />
                </button>
                <button
                  className="icon-btn"
                  title="Delete"
                  disabled={busyId === a.id}
                  onClick={() => handleDelete(a)}
                >
                  <Icon name="trash" size={14} />
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
