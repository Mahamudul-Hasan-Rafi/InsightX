"use client";

import { useEffect, useMemo, useState } from "react";
import useSWR, { mutate } from "swr";
import useSWRMutation from "swr/mutation";
import { Bar } from "react-chartjs-2";
import type { ChartOptions, TooltipItem } from "chart.js";
import { useRouter } from "next/navigation";
import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import SearchableSelect from "@/app/component/common/SearchableSelect";
import type { SearchableSelectOption } from "@/app/component/common/SearchableSelect";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import { useAuth } from "@/app/component/auth/AuthProvider";
import { hasRole } from "@/lib/utils/roles.utils";
import { get, del, put, post, patch } from "@/lib/utils/fetch.utils";
import { NOTIFICATION_POLL_MS } from "@/lib/utils/notification-poll";
import { toast } from "@/lib/utils/toast.utils";
import { useActiveConversationId } from "@/lib/utils/use-active-conversation";
// Chart.js requires an explicit register call before the first render.
// Reuse the one-shot registration the visualization components already do.
import { ensureChartsRegistered } from "@/app/component/visualization/chart-setup";
import { useThemeColors } from "@/hooks/useThemeColors";
import {
  deleteArtifact,
  deleteOpenrouterKey,
  getArtifactDownloadUrl,
  getArtifacts,
  getModelConfig,
  getModelConfigAvailableCloud,
  getModelConfigAvailableCloudEmbed,
  getModelConfigAvailableLocal,
  getModelConfigUsageActivity,
  getNotifications,
  getNotificationsUnreadCount,
  patchNotificationRead,
  postModelConfigTestOpenrouter,
  postNotificationsReadAll,
  putModelConfig,
} from "@/config/url.config";
import type {
  AppNotification,
  MarkReadResult,
  NotificationListResult,
  NotificationType,
} from "@/lib/types/interface/features/notification.interface";
import type {
  ArtifactDownloadResult,
  ArtifactListResult,
  ArtifactSummary,
} from "@/lib/types/interface/features/artifact.interface";
import type {
  AvailableCloudEmbedModel,
  AvailableCloudEmbedModelsResponse,
  AvailableCloudModelsResponse,
  AvailableLocalModelsResponse,
  BudgetStatus,
  ModelConfig,
  ModelConfigUpsert,
  ModelPurpose,
  ModelProvider,
  StageInfo,
  StageModelChoice,
  TestOpenRouterKeyRequest,
  TestOpenRouterKeyResponse,
  UsageActivityResponse,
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
const TASKS: Array<{
  purpose: ModelPurpose;
  label: string;
  description: string;
}> = [
  {
    purpose: "sql",
    label: "SQL generation",
    description: "Turns your question into a database query.",
  },
  {
    purpose: "narrative",
    label: "Narrative writing",
    description: "Explains query results in plain English.",
  },
  {
    purpose: "annotation",
    label: "Column annotation",
    description: "Writes AI-suggested table/column descriptions.",
  },
  {
    purpose: "embed",
    label: "Embeddings",
    description:
      "Powers semantic table search. Local or Cloud, restricted to 1024-dimensional models (the index is dim-locked).",
  },
];

export function SettingsModal({ onClose }: { onClose: () => void }) {
  const { user } = useAuth();
  const isAdmin = hasRole(user.roles, "insightx-admin");
  const [confirmWipeKey, setConfirmWipeKey] = useState(false);

  // ── Effective config from backend ────────────────────────────────────
  const {
    data: config,
    isLoading,
    error,
  } = useSWR<ModelConfig>(getModelConfig, get);

  // ── Available models (populate the dropdowns) ────────────────────────
  const { data: localModels } = useSWR<AvailableLocalModelsResponse>(
    getModelConfigAvailableLocal,
    get,
  );
  // Fetch cloud catalog only when it's usable — needs a saved key.
  const cloudUrl = config?.has_api_key ? getModelConfigAvailableCloud : null;
  const { data: cloudModels } = useSWR<AvailableCloudModelsResponse>(
    cloudUrl,
    get,
  );
  // Embed's cloud picker sources from a SEPARATE OpenRouter catalog (the
  // chat catalog above doesn't list embedding models at all) — see
  // fullOptionsForTask's embed branch.
  const cloudEmbedUrl = config?.has_api_key
    ? getModelConfigAvailableCloudEmbed
    : null;
  const { data: cloudEmbedModels } = useSWR<AvailableCloudEmbedModelsResponse>(
    cloudEmbedUrl,
    get,
  );

  // Token usage is fetched by BudgetAndUsagePanel itself (it owns its
  // period selector); `mutate(getModelConfig)` after save refreshes the
  // budget_status embedded in the config response.

  // ── Local draft state ────────────────────────────────────────────────
  // `draft` holds ONLY the fields the admin has changed since the modal
  // opened. On save we send just those, so the backend leaves everything
  // else alone (mirrors GlossaryTermUpdate's partial-update convention).
  const [draft, setDraft] = useState<ModelConfigUpsert>({});
  // Fresh key the admin has typed. `null` = no change (keep existing);
  // "" = wipe the key; non-empty = replace.
  const [pendingKey, setPendingKey] = useState<string | null>(null);
  // "Verify key" pill state — { ok: true|false, message } after each probe.
  const [verifyResult, setVerifyResult] =
    useState<TestOpenRouterKeyResponse | null>(null);

  // "Change key" affordance — when a key is already saved and the admin
  // hasn't typed anything yet, we display the field as a read-only
  // masked chip instead of an empty input with a ghosted placeholder.
  // Clicking "Change key" flips this on, unlocking the input for a
  // fresh key. Cancel/Save resets it. This addresses the user's report
  // that "opening the window looks blank" — with this, the saved state
  // reads as a solid value rather than an empty box.
  const [editingKey, setEditingKey] = useState(false);

  // Live view = server value overlaid with local edits.
  const view: ModelConfig | null = useMemo(() => {
    if (!config) return null;
    return { ...config, ...draft } as ModelConfig;
  }, [config, draft]);

  // Reset the verify result whenever the pending key or endpoint changes.
  useEffect(
    () => setVerifyResult(null),
    [pendingKey, draft.openrouter_endpoint],
  );

  const setField = <K extends keyof ModelConfigUpsert>(
    k: K,
    v: ModelConfigUpsert[K],
  ) => setDraft((d) => ({ ...d, [k]: v }));

  // Per-stage choices the admin changed, kept apart from `draft` because the
  // server's `stage_models` holds only stored choices while a draft entry can
  // be `null` ("back to Default"). Merged into the PUT payload on save.
  const [stageDraft, setStageDraft] = useState<
    Record<string, StageModelChoice | null>
  >({});
  const setStageChoice = (id: string, choice: StageModelChoice | null) =>
    setStageDraft((d) => ({ ...d, [id]: choice }));

  // ── Save ─────────────────────────────────────────────────────────────
  const { trigger: triggerSave, isMutating: isSaving } = useSWRMutation<
    ModelConfig,
    Error,
    string,
    ModelConfigUpsert
  >(putModelConfig, (url, { arg }) =>
    put<ModelConfig, ModelConfigUpsert>(url, arg),
  );

  async function handleSave() {
    if (!isAdmin) return;
    const payload: ModelConfigUpsert = { ...draft };
    if (pendingKey !== null) payload.openrouter_api_key = pendingKey;
    if (Object.keys(stageDraft).length > 0) {
      // A Local/Cloud choice with no model picked yet would be refused by the
      // API; say which stage instead of a generic validation error.
      const missing = Object.entries(stageDraft).find(
        ([, c]) => c !== null && !c.model.trim(),
      );
      if (missing) {
        const label =
          config?.stages.find((s) => s.id === missing[0])?.label ?? missing[0];
        toast.error(`Choose a model for “${label}”, or set it back to Default.`);
        return;
      }
      payload.stage_models = stageDraft;
    }
    try {
      const updated = await triggerSave(payload);
      // Refresh the main config SWR key and both cloud-model catalogs
      // (whose availability toggles with has_api_key).
      mutate(getModelConfig, updated, { revalidate: false });
      mutate(getModelConfigAvailableCloud);
      mutate(getModelConfigAvailableCloudEmbed);
      // Reset the key-editing UI so the next open shows the saved-chip
      // path again rather than a stale "pendingKey = ''" wipe state.
      setEditingKey(false);
      setPendingKey(null);
      setStageDraft({});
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
        endpoint:
          (draft.openrouter_endpoint ?? config?.openrouter_endpoint) ||
          undefined,
      });
      setVerifyResult(result);
    } catch (exc) {
      const message =
        exc instanceof Error ? exc.message : "Verification failed.";
      setVerifyResult({ ok: false, message });
    }
  }

  // ── Wipe saved API key ───────────────────────────────────────────────
  const { trigger: triggerWipe, isMutating: isWiping } = useSWRMutation<
    ModelConfig,
    Error,
    string
  >(deleteOpenrouterKey, (url) => del<ModelConfig>(url));

  async function doWipeKey() {
    setConfirmWipeKey(false);
    if (!isAdmin || !config?.has_api_key) return;
    try {
      const updated = await triggerWipe();
      mutate(getModelConfig, updated, { revalidate: false });
      setDraft({});
      setPendingKey(null);
      setEditingKey(false);
      setVerifyResult(null);
      toast.success("OpenRouter key removed.");
    } catch (exc) {
      const message =
        exc instanceof Error ? exc.message : "Could not remove key.";
      toast.error(message);
    }
  }

  // ── Model pickers per task ───────────────────────────────────────────
  // All four tasks (including embed, as of the OpenRouter-embedding
  // feature) can independently pick Local or Cloud.
  function providerForTask(purpose: ModelPurpose): ModelProvider {
    if (!view) return "ollama";
    return purpose === "sql"
      ? view.provider_sql
      : purpose === "narrative"
        ? view.provider_narrative
        : purpose === "annotation"
          ? view.provider_annotation
          : view.provider_embed;
  }

  function setProviderForTask(purpose: ModelPurpose, provider: ModelProvider) {
    const key = ("provider_" + purpose) as
      | "provider_sql"
      | "provider_narrative"
      | "provider_annotation"
      | "provider_embed";
    setField(key, provider);
  }

  function modelForTask(purpose: ModelPurpose): string {
    if (!view) return "";
    const provider = providerForTask(purpose);
    if (provider === "openrouter") {
      return (
        (view as unknown as Record<string, string | null>)[
          `openrouter_${purpose}_model`
        ] ?? ""
      );
    }
    return (
      (view as unknown as Record<string, string>)[`ollama_${purpose}_model`] ??
      ""
    );
  }

  function setModelForTask(purpose: ModelPurpose, value: string) {
    const provider = providerForTask(purpose);
    if (provider === "openrouter") {
      const key = ("openrouter_" + purpose + "_model") as
        | "openrouter_sql_model"
        | "openrouter_narrative_model"
        | "openrouter_annotation_model"
        | "openrouter_embed_model";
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

  // OpenRouter's embeddings catalog has no structured dimensions field —
  // AvailableCloudEmbedModel.dimensions is a best-effort parse of each
  // model's free-text description (see service.py's
  // _extract_dimensions_from_description). A model is excluded from the
  // picker only when its dimensions are CONFIRMED to exclude 1024; an
  // empty/unconfirmed list is shown rather than hidden, since we have no
  // basis to assume it's wrong — the live embed-and-measure check the
  // backend runs at save time is the real authority, this is just a
  // best-effort narrowing so the dropdown isn't 300+ unfiltered entries.
  function couldBe1024Dim(m: AvailableCloudEmbedModel): boolean {
    return m.dimensions.length === 0 || m.dimensions.includes(1024);
  }

  // Dropdown options for a given task: the OpenRouter catalog when the task
  // is routed to cloud, otherwise the installed local models — narrowed to
  // the 1024-dim allow-list for the embed task.
  //
  // The embed task is checked BEFORE the generic cloud branch, because
  // embed+cloud draws from a DIFFERENT catalog: OpenRouter's chat catalog
  // (`cloudModels`) doesn't list embedding models at all, so falling into
  // the generic branch would offer a list of chat models for an embedding
  // slot. Embed's cloud list is additionally narrowed by couldBe1024Dim —
  // a stricter filter than the other three tasks get, because a wrong embed
  // dimension is a hard failure that invalidates the whole index, not a soft
  // capability gap like a model lacking tool support.
  //
  // Filtering is NOT done here any more. SearchableSelect owns its own query
  // state and matches on label / value / keywords, so this function just
  // hands it the full option list. (`keywords` carries the OpenRouter
  // human-readable name — "Claude Sonnet 4.5" isn't a substring of every
  // model id, so without it a search for "sonnet" would miss real matches.)
  function optionsForTask(purpose: ModelPurpose): SearchableSelectOption[] {
    const provider = providerForTask(purpose);
    let opts: SearchableSelectOption[];

    if (purpose === "embed") {
      opts =
        provider === "openrouter"
          ? (cloudEmbedModels?.models ?? []).filter(couldBe1024Dim).map((m) => ({
              value: m.id,
              label: m.id,
              keywords: m.name,
            }))
          : (localModels?.embed_candidates ?? []).map((m) => ({
              value: m.name,
              label: m.name,
            }));
    } else if (provider === "openrouter") {
      opts = (cloudModels?.models ?? []).map((m) => ({
        value: m.id,
        label: m.id,
        keywords: m.name,
      }));
    } else {
      opts = (localModels?.all_models ?? []).map((m) => ({
        value: m.name,
        label: m.name,
      }));
    }

    // Keep the saved value selectable even when the catalog doesn't list it
    // (Ollama host unreachable, model pulled out from under us, key just
    // swapped) — otherwise the trigger would show a model that isn't the
    // configured one, which is worse than an unrecognised entry.
    const current = modelForTask(purpose);
    if (current && !opts.some((o) => o.value === current))
      opts = [{ value: current, label: current, hint: "saved" }, ...opts];

    return opts;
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
          <Icon
            name="settings"
            size={19}
            style={{ color: "var(--accent-text)" }}
          />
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
              style={{
                marginBottom: 16,
                background: "var(--surface-2)",
                fontSize: 12.5,
              }}
            >
              You&apos;re viewing the current effective configuration. Only
              tenant admins can change these settings.
            </div>
          )}

          {/* ── M9 Story 115263 — Budget alert banner ─────────────────────
             Fires when the tenant has a monthly cloud budget AND usage has
             crossed 80% ('warn') or 100% ('over'). Hidden entirely when the
             budget is unset ('disabled') or below 80% ('ok'). */}
          <BudgetAlertBanner status={view?.budget_status ?? null} />

          {isLoading && (
            <p className="muted" style={{ display: "flex", alignItems: "center" }}>
              <Spinner size={13} />
              Loading current configuration…
            </p>
          )}
          {error && (
            <div
              className="card card-pad"
              style={{ background: "var(--danger-soft)", marginBottom: 16 }}
            >
              Failed to load configuration.{" "}
              {error instanceof Error ? error.message : ""}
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
                  <b style={{ fontSize: 13.5 }}>
                    Use cloud-hosted models (OpenRouter)
                  </b>
                  <p
                    className="muted"
                    style={{ margin: "2px 0 0", fontSize: 12.5 }}
                  >
                    Requires a saved API key. When off, all tasks use local
                    Ollama.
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
                  // Embed used to be locked to Local (the pgvector columns
                  // are dim-locked, and Ollama exposes no dimension metadata
                  // so only a static allow-list was defensible). It can now
                  // pick Cloud too, restricted to 1024-dim OpenRouter models
                  // — see optionsForTask's embed branch, and upsert_config's
                  // live embed-and-measure dimension check on the backend,
                  // which is the actual guarantee.
                  const canPickCloud = view.use_cloud;
                  // Embed+Cloud's empty state needs its own wording: unlike
                  // sql/narrative/annotation (where an empty cloud list only
                  // ever means "no key saved yet"), embed's list can ALSO be
                  // empty because a real, loaded catalog just has zero
                  // 1024-dim entries — a materially different situation the
                  // generic "save an API key first" message would misstate.
                  const noCloudOptionsMessage =
                    task.purpose === "embed" && cloudEmbedModels
                      ? "No 1024-dimensional embedding models found in your OpenRouter catalog."
                      : "No cloud models — save an API key first.";
                  return (
                    <div
                      key={task.purpose}
                      className="card card-pad"
                      style={{ background: "var(--surface-2)" }}
                    >
                      <div
                        className="between"
                        style={{
                          alignItems: "flex-start",
                          gap: 12,
                          marginBottom: 12,
                        }}
                      >
                        <div style={{ flex: 1, minWidth: 0 }}>
                          <b style={{ fontSize: 13.5 }}>{task.label}</b>
                          <p
                            className="muted"
                            style={{ margin: "2px 0 0", fontSize: 12 }}
                          >
                            {task.description}
                          </p>
                        </div>
                        {/* Provider radio-pair — every task (including
                            embed, as of the OpenRouter-embedding feature)
                            can flip between Local and Cloud once cloud is
                            enabled. Moved to the right side of the
                            task-card header so each task row reads as one
                            self-contained "label + provider + model"
                            unit rather than three stacked strips. */}
                        <div className="row" style={{ gap: 12, flexShrink: 0 }}>
                          <label
                            className="row"
                            style={{
                              gap: 6,
                              cursor: isAdmin ? "pointer" : "default",
                              fontSize: 12.5,
                            }}
                          >
                            <input
                              type="radio"
                              checked={provider === "ollama"}
                              onChange={() =>
                                setProviderForTask(task.purpose, "ollama")
                              }
                              disabled={!isAdmin}
                            />
                            <span>Local</span>
                          </label>
                          <label
                            className="row"
                            style={{
                              gap: 6,
                              cursor:
                                canPickCloud && isAdmin
                                  ? "pointer"
                                  : "not-allowed",
                              opacity: canPickCloud ? 1 : 0.5,
                              fontSize: 12.5,
                            }}
                          >
                            <input
                              type="radio"
                              checked={provider === "openrouter"}
                              onChange={() =>
                                setProviderForTask(task.purpose, "openrouter")
                              }
                              disabled={!isAdmin || !canPickCloud}
                            />
                            <span>Cloud</span>
                          </label>
                        </div>
                      </div>

                      {/* Model picker — one control. The search box lives
                          inside the popover (and only appears once the
                          catalog is big enough to need it, so the 2-3
                          item embed list stays a plain list), instead of
                          the old loose filter <input> stacked above a
                          native <select>. */}
                      <SearchableSelect
                        value={currentModel}
                        options={options}
                        onChange={(v) => setModelForTask(task.purpose, v)}
                        disabled={!isAdmin}
                        ariaLabel={`${task.label} model`}
                        placeholder={
                          provider === "openrouter"
                            ? "No cloud model selected"
                            : "No model selected"
                        }
                        searchPlaceholder={`Search ${options.length} model${options.length === 1 ? "" : "s"}…`}
                        emptyLabel={
                          provider === "openrouter"
                            ? noCloudOptionsMessage
                            : "No models detected on the Ollama server."
                        }
                        noMatchLabel="No models match “{q}”."
                      />
                    </div>
                  );
                })}
              </div>

              {/* Per-stage models — pipeline stages that used to borrow a
                  slot above or read a model name from the server's .env. */}
              <StageModelsSection
                view={view}
                stageDraft={stageDraft}
                setStageChoice={setStageChoice}
                isAdmin={isAdmin}
                localOptions={(localModels?.all_models ?? []).map((m) => ({
                  value: m.name,
                  label: m.name,
                }))}
                cloudOptions={(cloudModels?.models ?? []).map((m) => ({
                  value: m.id,
                  label: m.id,
                  keywords: m.name,
                }))}
              />

              {/* Cloud model credentials — only when cloud toggle is on */}
              {view.use_cloud && (
                <div
                  className="card card-pad fade-up"
                  style={{ marginTop: 18, background: "var(--surface-2)" }}
                >
                  <div
                    className="row"
                    style={{ alignItems: "center", gap: 9, marginBottom: 14 }}
                  >
                    <Icon
                      name="cloud"
                      size={18}
                      style={{ color: "var(--slate)" }}
                    />
                    <b style={{ fontSize: 13.5 }}>OpenRouter credentials</b>
                    {view.has_api_key && pendingKey === null ? (
                      <span
                        className="pill pill-green"
                        style={{ marginLeft: "auto" }}
                      >
                        Key saved
                      </span>
                    ) : (
                      <span
                        className="pill pill-slate"
                        style={{ marginLeft: "auto" }}
                      >
                        Required
                      </span>
                    )}
                  </div>
                  <div className="grid" style={{ gap: 12 }}>
                    <div className="field">
                      <label>Provider API key</label>
                      {/* Saved-key display path: read-only chip that
                          shows the key exists as a SOLID value (not
                          a ghosted placeholder that reads as "blank").
                          Clicking Change key unlocks the input for a
                          replacement. Fixes the user report that the
                          modal "looks blank" when a key is already saved. */}
                      {view.has_api_key &&
                      !editingKey &&
                      pendingKey === null ? (
                        <div
                          className="row"
                          style={{
                            gap: 8,
                            alignItems: "center",
                            padding: "8px 12px",
                            border: "1px solid var(--border-soft)",
                            borderRadius: 8,
                            background: "var(--surface)",
                          }}
                        >
                          <Icon
                            name="check"
                            size={14}
                            style={{ color: "var(--success)" }}
                          />
                          <span
                            className="mono"
                            style={{
                              flex: 1,
                              fontSize: 13,
                              color: "var(--text-muted)",
                              letterSpacing: 2,
                            }}
                          >
                            ••••••••••••••••••••
                          </span>
                          <span
                            className="pill pill-green"
                            style={{ fontSize: 11 }}
                          >
                            Saved &amp; encrypted
                          </span>
                          <button
                            className="btn btn-ghost btn-sm"
                            onClick={() => {
                              setEditingKey(true);
                              setPendingKey("");
                            }}
                            disabled={!isAdmin}
                            style={{ marginLeft: 4 }}
                          >
                            Change key
                          </button>
                        </div>
                      ) : (
                        <>
                          <input
                            className="input mono"
                            type="password"
                            placeholder={
                              view.has_api_key
                                ? "Paste a new key to replace the saved one, or Cancel to keep it"
                                : "sk-or-v1-••••••••••••••••••••"
                            }
                            value={pendingKey ?? ""}
                            onChange={(e) => setPendingKey(e.target.value)}
                            disabled={!isAdmin}
                            autoFocus={editingKey}
                          />
                          {view.has_api_key && editingKey && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              onClick={() => {
                                setEditingKey(false);
                                setPendingKey(null);
                                setVerifyResult(null);
                              }}
                              style={{ alignSelf: "flex-start", marginTop: 4 }}
                            >
                              Cancel — keep the saved key
                            </button>
                          )}
                        </>
                      )}
                    </div>
                    <div
                      className="row"
                      style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}
                    >
                      <button
                        className="btn btn-subtle btn-sm"
                        onClick={handleVerifyKey}
                        disabled={!isAdmin || !pendingKey || isVerifying}
                      >
                        {isVerifying ? "Verifying…" : "Verify key"}
                      </button>
                      {verifyResult && (
                        <span
                          className={
                            "pill " +
                            (verifyResult.ok ? "pill-green" : "pill-red")
                          }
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
                          onClick={() => setConfirmWipeKey(true)}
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
                        onChange={(e) =>
                          setField("openrouter_endpoint", e.target.value)
                        }
                        disabled={!isAdmin}
                      />
                    </div>
                    <p
                      className="faint"
                      style={{ fontSize: 11.5, margin: 0, lineHeight: 1.5 }}
                    >
                      Credentials are AES-256-GCM encrypted at rest and never
                      returned by the API. Data sent to cloud models leaves your
                      on-prem environment — confirm this complies with your data
                      policy.
                    </p>
                  </div>
                </div>
              )}

              {/* ── M9 Story 115263 — Budget + token usage ────────────────
                 Rendered inside the modal body deliberately: the user's
                 direction was "everything goes into this card/modal" — no
                 new page. Two sub-sections: an admin-only budget input,
                 and a read-anyone usage summary + daily bar chart. */}
              <BudgetAndUsagePanel
                view={view}
                isAdmin={isAdmin}
                pendingBudget={draft.monthly_budget_usd}
                onBudgetChange={(v) => setField("monthly_budget_usd", v)}
              />
            </>
          )}
        </div>

        <div className="modal-foot">
          <button
            className="btn btn-ghost"
            onClick={onClose}
            disabled={isSaving}
          >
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

      {confirmWipeKey && (
        <ConfirmModal
          title="Remove OpenRouter key"
          message="The saved API key is deleted and every task that was set to a cloud model falls back to local Ollama. You will need to paste the key again to re-enable cloud models."
          confirmLabel="Remove key"
          onConfirm={doWipeKey}
          onCancel={() => setConfirmWipeKey(false)}
        />
      )}
    </div>
  );
}

/* ─── Notifications Drawer ─── */

/**
 * Per-type presentation. Same shape as ARTIFACT_ICON_CLASS/_NAME below, and
 * the single place a notification type maps to a look — the backend sends
 * only a `type` string, never an icon or colour.
 */
const NOTIF_ICON_CLASS: Record<NotificationType, string> = {
  schema_drift:   "amber",
  insight_ready:  "green",
  insight_failed: "red",
  security_alert: "red",
};
const NOTIF_ICON_NAME: Record<NotificationType, string> = {
  schema_drift:   "database",
  insight_ready:  "insight",
  insight_failed: "bolt",
  security_alert: "shield",
};

/**
 * Where clicking a notification takes you. Returns null for types with no
 * meaningful destination, and those rows render as plain non-clickable divs.
 *
 * Reads the payload keys documented in notification.interface.ts — this is the
 * consumer that contract exists for.
 */
function notificationHref(n: AppNotification): string | null {
  const payload = n.payload ?? {};
  switch (n.type) {
    case "insight_ready":
    case "insight_failed": {
      const conversationId = payload.conversation_id;
      return typeof conversationId === "string" && conversationId
        ? `/insight?chat=${encodeURIComponent(conversationId)}`
        : null;
    }
    case "schema_drift": {
      // The data dictionary is a view inside the Data Source page (there is no
      // standalone /dictionary route in this app — see web/app/datasource).
      // notify_schema_drift's payload is schema-scoped (a single reconcile
      // can touch many tables), not table-scoped, so the accurate deep link
      // is that datasource's "Schema Drift" tab, not a single table.
      const dsId = payload.datasource_id;
      return typeof dsId === "string" && dsId
        ? `/datasource?ds=${encodeURIComponent(dsId)}&tab=drift`
        : "/datasource";
    }
    case "security_alert":
      return "/activity-log";
    default:
      return null;
  }
}

export function NotificationsDrawer({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const { user } = useAuth();
  // The activity log is admin-only (backend gates it with
  // require_role("insightx-admin")), so don't offer a shortcut that would
  // just land a regular analyst on a "not for you" screen.
  const isAdmin = hasRole(user.roles, "insightx-admin");
  const [markingAll, setMarkingAll] = useState(false);

  // Poll while the drawer is open so a notification raised by a background
  // job (a long-running query finishing, a rule firing) appears without the
  // user reopening the drawer. The sidebar badge polls on the same interval
  // via its own hook — SWR dedupes the two by key, so this is not two
  // requests. NOTIFICATION_POLL_MS comfortably satisfies M7's "alerts trigger
  // within 2 minutes of threshold breach" acceptance criterion.
  const { data, error, isLoading, mutate: mutateList } =
    useSWR<NotificationListResult>(getNotifications(30, 0), get, {
      refreshInterval: NOTIFICATION_POLL_MS,
    });

  const items = data?.items ?? [];
  const unreadCount = data?.unread ?? 0;

  /** Refresh both this list and the sidebar badge after any read-state change. */
  async function refreshAll() {
    await Promise.all([
      mutateList(),
      mutate(getNotificationsUnreadCount),
    ]);
  }

  async function handleMarkAll() {
    setMarkingAll(true);
    try {
      await post<MarkReadResult>(postNotificationsReadAll);
      await refreshAll();
    } catch (exc) {
      toast.error(exc instanceof Error ? exc.message : "Could not mark all as read.");
    } finally {
      setMarkingAll(false);
    }
  }

  async function handleOpen(n: AppNotification) {
    const href = notificationHref(n);
    // Mark read optimistically — a navigation is a strictly stronger "I saw
    // this" signal than opening the drawer, and waiting on the round trip
    // before navigating would make the click feel laggy.
    if (!n.is_read) {
      try {
        await patch<MarkReadResult>(patchNotificationRead(n.id));
      } catch {
        /* Non-fatal: the row stays unread and the next poll re-reports it. */
      }
      void refreshAll();
    }
    if (href) {
      onClose();
      router.push(href);
    }
  }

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
          {/* Loading / empty / error all use the same plain treatment the
              ArtifactsDrawer uses — .empty-state is sized for a full page. */}
          {isLoading && !data && (
            <div
              className="faint"
              style={{ padding: 20, fontSize: 13, display: "flex", alignItems: "center" }}
            >
              <Spinner size={13} />
              Loading notifications…
            </div>
          )}
          {error && !isLoading && (
            <div style={{ padding: 20, fontSize: 13, color: "var(--danger)" }}>
              ⚠ Could not load notifications.
            </div>
          )}
          {!isLoading && !error && items.length === 0 && (
            <div className="faint" style={{ padding: 20, fontSize: 13 }}>
              You&apos;re all caught up — no notifications yet.
            </div>
          )}

          {items.map((n) => {
            const href = notificationHref(n);
            const body = (
              <>
                <div className={"notif-ic " + (NOTIF_ICON_CLASS[n.type] ?? "blue")}>
                  <Icon name={NOTIF_ICON_NAME[n.type] ?? "bell"} />
                </div>
                <div className="notif-body" style={{ flex: 1 }}>
                  <b>{n.title}</b>
                  {n.message && <p>{n.message}</p>}
                  <span className="t" title={new Date(n.created_at).toLocaleString()}>
                    {timeAgo(n.created_at)}
                    {/* Broadcasts are shared across admins, so marking one read
                        affects everyone — say so rather than surprising them. */}
                    {n.is_broadcast && " · sent to all admins"}
                  </span>
                </div>
                {!n.is_read && (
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
              </>
            );

            const className = "notif-item" + (n.is_read ? "" : " unread");
            return href ? (
              <button
                type="button"
                className={className}
                key={n.id}
                onClick={() => handleOpen(n)}
              >
                {body}
              </button>
            ) : (
              <div className={className} key={n.id}>
                {body}
              </div>
            );
          })}
        </div>
        <div className="modal-foot" style={{ justifyContent: "space-between" }}>
          <button
            className="btn btn-subtle btn-sm"
            onClick={handleMarkAll}
            disabled={markingAll || unreadCount === 0}
          >
            <Icon name="check" size={13} />{" "}
            {markingAll ? "Marking…" : "Mark all read"}
          </button>
          {isAdmin && (
            <button
              className="btn btn-ghost btn-sm"
              onClick={() => {
                onClose();
                router.push("/activity-log");
              }}
            >
              Activity log
            </button>
          )}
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
                  "var(--avatar-gradient)",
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
                  <span key={r} className="pill pill-slate">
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

/* ─── M9 Story 115263 — Budget alert banner + Budget/Usage panel ───
   Both live in the same file as SettingsModal because the story is
   explicit: "add a monthly budget threshold in the Settings modal" and
   "usage dashboard renders as a simple bar chart plus a running total
   card, added to the existing Settings/Admin area". No new page, no new
   module — they compose into the same modal card.
*/

function formatUsd(value: number): string {
  // < $0.01 → four decimals so a fractional-cent local test is still
  // legible. Otherwise two decimals like a normal invoice line.
  if (Math.abs(value) < 0.01 && value !== 0) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(2)}`;
}

function formatCompactNumber(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}k`;
  return `${(n / 1_000_000).toFixed(1)}M`;
}

/* ─── Pipeline stages (per-stage model choices) ─────────────────────────────
 *
 * Stages added after the four slots above (intent classifier, gate, question
 * resolver, critic ...) each borrowed a slot or read a model name from the
 * server's .env. Each block follows the SAME pattern as those four slots:
 * Local / Cloud radios plus a model picker, preselected with the model the
 * stage uses right now (its Default, from the backend's llm_stages.py).
 *
 * Changing the provider or the model stores a choice for that stage. Picking
 * the Default's provider + model again clears the choice instead of pinning
 * it, so the stage keeps following its slot / server setting. "Reset to
 * default" does the same in one click. The stage list comes from the backend,
 * so a new stage needs no frontend change.
 */
function StageModelsSection({
  view,
  stageDraft,
  setStageChoice,
  isAdmin,
  localOptions,
  cloudOptions,
}: {
  view: ModelConfig;
  stageDraft: Record<string, StageModelChoice | null>;
  setStageChoice: (id: string, choice: StageModelChoice | null) => void;
  isAdmin: boolean;
  localOptions: SearchableSelectOption[];
  cloudOptions: SearchableSelectOption[];
}) {
  const stages = view.stages ?? [];
  if (stages.length === 0) return null;
  // Saving needs migration 0032; until then each block still shows the model
  // the stage uses, read-only.
  const canEdit = isAdmin && view.stage_models_available;

  // The draft wins over what is stored; `null` in the draft means Default.
  const choiceFor = (id: string): StageModelChoice | null =>
    id in stageDraft ? stageDraft[id] : (view.stage_models?.[id] ?? null);

  // Store a choice, or clear it when it is exactly the stage's Default.
  function choose(stage: StageInfo, next: StageModelChoice) {
    const d = stage.default;
    const isDefault = next.provider === d.provider && next.model === d.model;
    setStageChoice(stage.id, isDefault ? null : next);
  }

  // Model to preselect when the provider radio flips: the Default model when
  // the Default already runs on that provider, else the borrowed slot's model
  // on that provider — the same value the slot block above shows.
  function modelToStartWith(stage: StageInfo, provider: ModelProvider): string {
    if (stage.default.provider === provider) return stage.default.model;
    const key = `${provider === "openrouter" ? "openrouter" : "ollama"}_${stage.default.follows}_model`;
    return ((view as unknown as Record<string, string | null>)[key] ?? "") || "";
  }

  return (
    <div style={{ marginTop: 22 }}>
      <div style={{ marginBottom: 10 }}>
        <b style={{ fontSize: 13.5 }}>Pipeline stages</b>
        <p className="muted" style={{ margin: "2px 0 0", fontSize: 12.5 }}>
          Models used by individual steps of answering a question.
        </p>
      </div>
      {isAdmin && !view.stage_models_available && (
        <div
          className="card card-pad"
          style={{ marginBottom: 12, background: "var(--surface-2)", fontSize: 12.5 }}
        >
          These are read-only until the database is upgraded (migration 0032). Each block shows the
          model the stage uses now.
        </div>
      )}
      <div className="grid" style={{ gap: 12 }}>
        {stages.map((stage) => {
          const choice = choiceFor(stage.id);
          // What the stage runs: the stored/draft choice, else its Default.
          const effective: StageModelChoice = choice ?? {
            provider: stage.default.provider,
            model: stage.default.model,
          };
          const provider = effective.provider;
          const options = provider === "openrouter" ? cloudOptions : localOptions;
          const withCurrent =
            effective.model && !options.some((o) => o.value === effective.model)
              ? [{ value: effective.model, label: effective.model, hint: "current" }, ...options]
              : options;
          const canPickCloud = view.use_cloud;
          return (
            <div key={stage.id} className="card card-pad" style={{ background: "var(--surface-2)" }}>
              <div
                className="between"
                style={{ alignItems: "flex-start", gap: 12, marginBottom: 12 }}
              >
                <div style={{ flex: 1, minWidth: 0 }}>
                  <b style={{ fontSize: 13.5 }}>{stage.label}</b>
                  <p className="muted" style={{ margin: "2px 0 0", fontSize: 12 }}>
                    {stage.description}
                  </p>
                  {/* Only when a choice differs from the Default — the same
                      ghost button the key controls above use. */}
                  {choice && canEdit && (
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() => setStageChoice(stage.id, null)}
                      style={{ marginTop: 6 }}
                    >
                      Reset to default
                    </button>
                  )}
                </div>
                <div className="row" style={{ gap: 12, flexShrink: 0 }}>
                  <label
                    className="row"
                    style={{ gap: 6, cursor: canEdit ? "pointer" : "default", fontSize: 12.5 }}
                  >
                    <input
                      type="radio"
                      checked={provider === "ollama"}
                      onChange={() =>
                        choose(stage, { provider: "ollama", model: modelToStartWith(stage, "ollama") })
                      }
                      disabled={!canEdit}
                    />
                    <span>Local</span>
                  </label>
                  <label
                    className="row"
                    style={{
                      gap: 6,
                      cursor: canPickCloud && canEdit ? "pointer" : "not-allowed",
                      opacity: canPickCloud ? 1 : 0.5,
                      fontSize: 12.5,
                    }}
                  >
                    <input
                      type="radio"
                      checked={provider === "openrouter"}
                      onChange={() =>
                        choose(stage, {
                          provider: "openrouter",
                          model: modelToStartWith(stage, "openrouter"),
                        })
                      }
                      disabled={!canEdit || !canPickCloud}
                    />
                    <span>Cloud</span>
                  </label>
                </div>
              </div>
              <SearchableSelect
                value={effective.model}
                options={withCurrent}
                onChange={(v) => choose(stage, { provider, model: v })}
                disabled={!canEdit}
                ariaLabel={`${stage.label} model`}
                placeholder={provider === "openrouter" ? "No cloud model selected" : "No model selected"}
                searchPlaceholder={`Search ${withCurrent.length} model${withCurrent.length === 1 ? "" : "s"}…`}
                emptyLabel={
                  provider === "openrouter"
                    ? "No cloud models — save an API key first."
                    : "No models detected on the Ollama server."
                }
                noMatchLabel="No models match “{q}”."
              />
            </div>
          );
        })}
      </div>
    </div>
  );
}

function BudgetAlertBanner({ status }: { status: BudgetStatus | null }) {
  // 'disabled' means no budget set; 'ok' means well below 80% — hide either way.
  // Only 'warn' (≥80%) and 'over' (≥100%) show the banner.
  if (!status || status.tier === "disabled" || status.tier === "ok")
    return null;

  const over = status.tier === "over";
  const budget = status.monthly_budget_usd ?? 0;
  const spent = status.current_month_spend_usd;
  const pct =
    status.fraction_used == null ? 0 : Math.round(status.fraction_used * 100);

  return (
    <div
      role="alert"
      className="card card-pad"
      style={{
        marginBottom: 16,
        background: over ? "var(--danger-soft)" : "var(--warn-soft)",
        color: over ? "var(--danger)" : "var(--warn)",
        border: `1px solid ${over ? "var(--danger)" : "var(--warn)"}`,
        display: "flex",
        alignItems: "flex-start",
        gap: 10,
      }}
    >
      <Icon name="bell" size={18} />
      <div style={{ flex: 1, fontSize: 12.5, lineHeight: 1.5 }}>
        <b>
          {over
            ? "Monthly cloud budget exceeded."
            : "Approaching monthly cloud budget."}
        </b>
        <div style={{ marginTop: 2, opacity: 0.9 }}>
          Spent <b>{formatUsd(spent)}</b> of <b>{formatUsd(budget)}</b> ({pct}%)
          this month.{" "}
          {over
            ? "Switch some tasks back to local Ollama, or raise the budget below."
            : "You’ll cross the budget soon at this pace."}
        </div>
      </div>
    </div>
  );
}

interface BudgetAndUsagePanelProps {
  view: ModelConfig;
  isAdmin: boolean;
  /** Draft value the admin is currently typing (undefined = no unsaved edit). */
  pendingBudget: number | undefined;
  onBudgetChange: (value: number) => void;
}

/* ─── OpenRouter usage (activity of the app's key) ──────────────────────────
 *
 * Laid out like OpenRouter's Activity page: total spend, requests, token
 * volume, cache hit rate and blended $/1M, each against the previous window
 * of the same length, then spend per day stacked by model and the top models.
 *
 * Every figure is calculated from InsightX's OWN call log (token_usage_log),
 * restricted to calls made with the saved OpenRouter key — i.e. the
 * "InsightX" key only, not the whole OpenRouter account. Rolling windows
 * (Today / 7 days / 30 days), with days counted in the viewer's time zone.
 * It used to show the CALENDAR month, which on the 1st reads as one day of
 * spend; the budget below still uses the calendar month (budgets reset on
 * the 1st).
 */
const ACTIVITY_WINDOWS: Array<{ days: number; label: string }> = [
  { days: 1, label: "Today" },
  { days: 7, label: "7 days" },
  { days: 30, label: "30 days" },
];

function BudgetAndUsagePanel({
  view,
  isAdmin,
  pendingBudget,
  onBudgetChange,
}: BudgetAndUsagePanelProps) {
  // Register Chart.js DURING render, before <Bar> below draws — exactly as
  // visualization/BarChart.tsx does. A useEffect would fire only AFTER the
  // first render, and a cached response would then draw before the scales
  // exist ("linear" is not a registered scale). Idempotent.
  ensureChartsRegistered();
  // Canvas cannot read CSS variables: colours come from the resolved theme
  // palette, the same hook every visualization chart uses.
  const theme = useThemeColors();

  const [days, setDays] = useState(30);
  // The viewer's IANA zone, so "today" and each bar are the viewer's days.
  const timeZone = useMemo(
    () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
    [],
  );
  const { data: activity, error: activityError } = useSWR<UsageActivityResponse>(
    getModelConfigUsageActivity(days, timeZone),
    get,
    { keepPreviousData: true },
  );

  // Local-only mirror of the input value so an empty string doesn't get
  // eagerly coerced to 0 (which would clear the budget on every keystroke).
  // Fall through: pendingBudget (draft) → saved budget → empty.
  const displayBudget: string =
    pendingBudget !== undefined
      ? String(pendingBudget)
      : view.monthly_budget_usd != null
        ? String(view.monthly_budget_usd)
        : "";

  const totals = activity?.totals;
  const previous = activity?.previous_totals;

  // Spend per day stacked by model ("Other" = everything past the top six).
  const chartData = useMemo(() => {
    if (!activity) return { labels: [], datasets: [] };
    return {
      labels: activity.daily.map((d) => d.date.slice(5).replace("-", "/")),
      datasets: activity.chart_models.map((model, i) => ({
        label: model,
        data: activity.daily.map((d) => d.spend_by_model[i] ?? 0),
        backgroundColor:
          model === "Other" ? theme.slate : theme.palette[i % theme.palette.length],
        borderWidth: 0,
        stack: "spend",
      })),
    };
  }, [activity, theme]);

  const chartOptions: ChartOptions<"bar"> = useMemo(
    () => ({
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          display: true,
          position: "bottom",
          labels: { boxWidth: 10, boxHeight: 10, font: { size: 11 }, color: theme.textMuted },
        },
        tooltip: {
          mode: "index",
          intersect: false,
          // Hide models with no spend that day; show the day's total.
          filter: (item: TooltipItem<"bar">) => Number(item.parsed.y ?? 0) > 0,
          callbacks: {
            label: (ctx: TooltipItem<"bar">) =>
              `${ctx.dataset.label}: ${formatUsd(Number(ctx.parsed.y ?? 0))}`,
            footer: (items: TooltipItem<"bar">[]) =>
              `Total: ${formatUsd(items.reduce((s, it) => s + Number(it.parsed.y ?? 0), 0))}`,
          },
        },
      },
      scales: {
        y: {
          stacked: true,
          beginAtZero: true,
          grid: { color: theme.borderSoft },
          ticks: {
            color: theme.textMuted,
            callback: (v) => (typeof v === "number" ? formatUsd(v) : String(v)),
          },
        },
        x: {
          stacked: true,
          grid: { display: false },
          ticks: { color: theme.textMuted, maxRotation: 0, autoSkip: true },
        },
      },
    }),
    [theme],
  );

  const hasSpend = !!activity && activity.daily.some((d) => d.requests > 0);
  const windowLabel =
    ACTIVITY_WINDOWS.find((w) => w.days === days)?.label.toLowerCase() ?? `${days} days`;
  const estimatedPct = totals ? Math.round(totals.estimated_spend_share * 100) : 0;

  return (
    <div
      className="card card-pad fade-up"
      style={{ marginTop: 18, background: "var(--surface-2)" }}
    >
      <div
        className="row"
        style={{ alignItems: "center", gap: 9, marginBottom: 4, flexWrap: "wrap" }}
      >
        <Icon name="chart" size={18} style={{ color: "var(--accent-text)" }} />
        <b style={{ fontSize: 13.5 }}>OpenRouter usage</b>
        <div className="seg" role="radiogroup" aria-label="Period" style={{ marginLeft: "auto" }}>
          {ACTIVITY_WINDOWS.map((w) => (
            <button
              key={w.days}
              type="button"
              role="radio"
              aria-checked={days === w.days}
              className={days === w.days ? "on" : ""}
              onClick={() => setDays(w.days)}
            >
              {w.label}
            </button>
          ))}
        </div>
      </div>
      <p className="muted" style={{ margin: "0 0 12px", fontSize: 12 }}>
        Calls made with the saved OpenRouter key, from InsightX&apos;s own call log ·{" "}
        {activity?.time_zone ?? timeZone}
      </p>

      {activityError && (
        <div className="muted" style={{ fontSize: 12.5, marginBottom: 12 }}>
          Could not load usage.{" "}
          {activityError instanceof Error ? activityError.message : ""}
        </div>
      )}

      {/* Five tiles, each against the previous window of the same length.
          auto-fit so they reflow to 2-up / 1-up as the modal narrows. */}
      <div
        className="grid"
        style={{
          gap: 10,
          gridTemplateColumns: "repeat(auto-fit, minmax(min(112px, 100%), 1fr))",
          marginBottom: 14,
        }}
      >
        <StatTile
          label="Total spend"
          value={totals ? formatUsd(totals.spend_usd) : "—"}
          change={change(totals?.spend_usd, previous?.spend_usd)}
        />
        <StatTile
          label="Requests"
          value={totals ? formatCompactNumber(totals.requests) : "—"}
          change={change(totals?.requests, previous?.requests)}
        />
        <StatTile
          label="Token volume"
          value={totals ? formatCompactNumber(totals.tokens) : "—"}
          change={change(totals?.tokens, previous?.tokens)}
        />
        <StatTile
          label="Cache hit rate"
          value={totals?.cache_hit_rate != null ? `${(totals.cache_hit_rate * 100).toFixed(1)}%` : "—"}
          change={change(totals?.cache_hit_rate, previous?.cache_hit_rate)}
        />
        <StatTile
          label="Blended $/1M"
          value={totals?.usd_per_million_tokens != null ? formatUsd(totals.usd_per_million_tokens) : "—"}
          change={change(totals?.usd_per_million_tokens, previous?.usd_per_million_tokens)}
        />
      </div>

      {/* Spend per day by model — always mounted so an empty window still
          reads as "no cloud calls" rather than a missing panel. */}
      <div
        style={{
          height: 230,
          background: "var(--surface)",
          borderRadius: 8,
          padding: "8px 10px 4px",
          marginBottom: 12,
          position: "relative",
        }}
      >
        {activity ? (
          <Bar data={chartData} options={chartOptions} />
        ) : (
          <div
            className="muted"
            style={{
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              gap: 8,
              height: "100%",
              fontSize: 12,
            }}
          >
            <Spinner size={16} style={{ margin: 0 }} />
            Loading usage…
          </div>
        )}
        {activity && !hasSpend && (
          <div
            className="muted"
            style={{
              position: "absolute",
              inset: 0,
              display: "grid",
              placeItems: "center",
              fontSize: 12,
              pointerEvents: "none",
            }}
          >
            No cloud calls in the last {windowLabel === "today" ? "day" : windowLabel}.
          </div>
        )}
      </div>

      {/* Top models in the window. */}
      {activity && activity.models.length > 0 && (
        <div style={{ marginBottom: 12 }}>
          <div className="muted" style={{ fontSize: 10.5, textTransform: "uppercase", letterSpacing: 0.5, marginBottom: 6 }}>
            Top models
          </div>
          <div className="grid" style={{ gap: 4 }}>
            {activity.models.slice(0, 6).map((m) => (
              <div key={m.model} className="between" style={{ fontSize: 12.5, gap: 10 }}>
                <span className="mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {m.model}
                </span>
                <span className="muted" style={{ flexShrink: 0 }}>
                  {formatUsd(m.spend_usd)} · {formatCompactNumber(m.requests)} req ·{" "}
                  {formatCompactNumber(m.tokens)} tok
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {activity && (
        <p className="faint" style={{ fontSize: 11.5, margin: "0 0 14px", lineHeight: 1.5 }}>
          {estimatedPct > 0
            ? `${estimatedPct}% of this spend is estimated from list prices; the rest is the cost OpenRouter reported for each call. `
            : "Spend is the cost OpenRouter reported for each call. "}
          Local Ollama in the same window: {formatCompactNumber(activity.local.requests)} calls,{" "}
          {formatCompactNumber(activity.local.tokens)} tokens (free, not on the key).
        </p>
      )}

      {/* Budget input — admin-only, matches the Ollama-base-URL row's shape. */}
      <div className="field">
        <label>Monthly cloud budget (USD)</label>
        <input
          className="input mono"
          type="number"
          min={0}
          step={1}
          placeholder="0 to disable"
          value={displayBudget}
          onChange={(e) => {
            const raw = e.target.value;
            // Empty string → 0 → clears the budget on save (backend treats 0
            // as "unset"). Anything else parses as a positive number.
            const parsed = raw === "" ? 0 : Number(raw);
            onBudgetChange(Number.isFinite(parsed) && parsed >= 0 ? parsed : 0);
          }}
          disabled={!isAdmin}
        />
        <p
          className="faint"
          style={{ fontSize: 11.5, margin: "6px 0 0", lineHeight: 1.5 }}
        >
          {view.budget_status
            ? `Spent this calendar month: ${formatUsd(view.budget_status.current_month_spend_usd)}. `
            : ""}
          When usage crosses <b>80%</b> of this value, a warning banner appears
          at the top of this modal; at <b>100%</b> it turns red. Set to <b>0</b>{" "}
          to disable the alert. Only cloud (OpenRouter) calls are billed — local
          Ollama tokens are always free.
        </p>
      </div>
    </div>
  );
}

/** Relative change against the previous window; null when it cannot be stated. */
function change(current: number | null | undefined, prior: number | null | undefined): number | null {
  if (current == null || prior == null || prior === 0) return null;
  return (current - prior) / prior;
}

function StatTile({
  label,
  value,
  change: delta,
}: {
  label: string;
  value: string;
  /** Fraction vs the previous window (0.25 = +25%); null hides the line. */
  change?: number | null;
}) {
  return (
    <div
      className="card"
      style={{
        background: "var(--surface)",
        padding: "10px 12px",
        borderRadius: 8,
      }}
    >
      <div
        className="muted"
        style={{
          fontSize: 10.5,
          textTransform: "uppercase",
          letterSpacing: 0.5,
        }}
      >
        {label}
      </div>
      <div style={{ fontSize: 18, fontWeight: 700, marginTop: 4 }}>{value}</div>
      {delta != null && (
        // Neutral colour on purpose: more spend or fewer cache hits is not
        // "good" or "bad" without context, so no green/red judgement.
        <div className="faint" style={{ fontSize: 11, marginTop: 2 }}>
          {delta >= 0 ? "↑" : "↓"} {Math.abs(delta * 100).toFixed(1)}% vs previous
        </div>
      )}
    </div>
  );
}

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
  chart_spec: "slate",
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
  // The file awaiting delete confirmation.
  const [pendingDelete, setPendingDelete] = useState<ArtifactSummary | null>(
    null,
  );

  // Scope the listing to the currently active chat — the Topbar only opens
  // this drawer once a chat is active (see Topbar.tsx), but this component
  // enforces the same scoping independently rather than trusting the
  // caller: when there is no active conversation, the SWR key is null
  // (skips the fetch entirely) instead of falling back to an unscoped
  // "every artifact this user ever saved, across every chat" listing.
  const activeConversationId = useActiveConversationId();

  // SWR (not a one-shot useEffect fetch) so a fresh chat-turn's artifacts —
  // revalidated via mutate(getArtifacts(50, 0, conversationId)) from
  // web/app/insight/page.tsx right after each save — show up here
  // immediately, even if this drawer was already open when the turn
  // finished. Key includes the conversation so switching chats yields
  // a fresh SWR entry rather than showing stale data during revalidation.
  const {
    data,
    isLoading: loading,
    error,
  } = useSWR<ArtifactListResult>(
    activeConversationId ? getArtifacts(50, 0, activeConversationId) : null,
    get,
  );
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

  async function doDelete(artifact: ArtifactSummary) {
    setPendingDelete(null);
    setBusyId(artifact.id);
    try {
      await triggerDelete(artifact.id);
      // Mutate the SAME SWR key this drawer reads from — conversation-
      // scoped when a chat is active, global otherwise. Using the
      // wrong key here would leave the deleted row visible until the
      // drawer re-mounts.
      mutate<ArtifactListResult>(
        getArtifacts(50, 0, activeConversationId),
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
            <div
              className="faint"
              style={{ padding: 20, fontSize: 13, display: "flex", alignItems: "center" }}
            >
              <Spinner size={13} />
              Loading…
            </div>
          )}
          {!activeConversationId && (
            <div className="faint" style={{ padding: 20, fontSize: 13 }}>
              Start or open a chat to see the files shared in it here.
            </div>
          )}
          {activeConversationId && !loading && items.length === 0 && (
            <div className="faint" style={{ padding: 20, fontSize: 13 }}>
              Files you generate in this chat — result exports and charts —
              will show up here.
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
                  onClick={() => setPendingDelete(a)}
                >
                  <Icon name="trash" size={14} />
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* The delete button sits next to Download in a tight icon pair — a
          mis-click used to destroy the file outright, with no undo and no
          way to regenerate it short of re-running the chat turn. */}
      {pendingDelete && (
        <ConfirmModal
          title="Delete file"
          message={
            <>
              <strong>{pendingDelete.filename}</strong> will be permanently
              deleted from storage. Anyone you have already sent a download
              link for it will no longer be able to open it. This cannot be
              undone.
            </>
          }
          confirmLabel="Delete"
          onConfirm={() => doDelete(pendingDelete)}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  );
}
