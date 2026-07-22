"use client";

import { useEffect, useState } from "react";
import useSWR, { mutate } from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import { MODELS, NOTIFICATIONS } from "@/lib/dummy-data";
import { useAuth } from "@/app/component/auth/AuthProvider";
import { get, del } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import {
  deleteArtifact,
  getArtifactDownloadUrl,
  getArtifacts,
} from "@/config/url.config";
import type {
  ArtifactDownloadResult,
  ArtifactListResult,
  ArtifactSummary,
} from "@/lib/types/interface/features/artifact.interface";

function initials(name?: string, email?: string): string {
  const source = (name ?? email ?? "?").trim();
  const parts = source.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return source.slice(0, 2).toUpperCase();
}

/* ─── Settings Modal ─── */
export function SettingsModal({ onClose }: { onClose: () => void }) {
  const [model, setModel] = useState("ix-analyst-3");
  const [cloud, setCloud] = useState(false);
  const selected = MODELS.find((m) => m.id === model);
  const isCloud = selected?.hosted === "Cloud";

  return (
    <div className="overlay" onClick={onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 600 }}
      >
        <div className="modal-head">
          <Icon
            name="settings"
            size={19}
            style={{ color: "var(--accent-text)" }}
          />
          <h2>Settings</h2>
          <button className="icon-btn x" onClick={onClose}>
            <Icon name="x" />
          </button>
        </div>
        <div className="modal-body">
          <div className="eyebrow" style={{ marginBottom: 12 }}>
            Model for chat
          </div>
          <div className="grid" style={{ gap: 10 }}>
            {MODELS.map((m) => (
              <div
                key={m.id}
                className={"model-row" + (model === m.id ? " sel" : "")}
                onClick={() => setModel(m.id)}
              >
                <div className="model-radio" />
                <div className="model-info">
                  <b>{m.name}</b>
                  <small>{m.desc}</small>
                </div>
                <span
                  className={
                    "pill " +
                    (m.tag === "Recommended"
                      ? "pill-green"
                      : m.tag === "Cloud"
                        ? "pill-purple"
                        : "pill-blue")
                  }
                >
                  {m.tag}
                </span>
              </div>
            ))}
          </div>

          {isCloud && (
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
                  style={{ color: "var(--purple)" }}
                />
                <b style={{ fontSize: 13.5 }}>Cloud model credentials</b>
                <span
                  className="pill pill-purple"
                  style={{ marginLeft: "auto" }}
                >
                  Required
                </span>
              </div>
              <div className="grid" style={{ gap: 12 }}>
                <div className="field">
                  <label>Provider API key</label>
                  <input
                    className="input mono"
                    type="password"
                    placeholder="sk-••••••••••••••••••••"
                  />
                </div>
                <div className="row">
                  <div className="field" style={{ flex: 1 }}>
                    <label>Endpoint (optional)</label>
                    <input
                      className="input mono"
                      placeholder="https://api.provider.com/v1"
                    />
                  </div>
                  <div className="field" style={{ flex: 1 }}>
                    <label>Region</label>
                    <select className="select">
                      <option>us-east-1</option>
                      <option>eu-west-1</option>
                      <option>ap-south-1</option>
                    </select>
                  </div>
                </div>
                <p
                  className="faint"
                  style={{ fontSize: 11.5, margin: 0, lineHeight: 1.5 }}
                >
                  Credentials are encrypted at rest. Data sent to a cloud model
                  leaves your on-prem environment — confirm this complies with
                  your data policy.
                </p>
              </div>
            </div>
          )}

          <div
            className="between"
            style={{
              marginTop: 20,
              paddingTop: 18,
              borderTop: "1px solid var(--border-soft)",
            }}
          >
            <div>
              <b style={{ fontSize: 13.5 }}>Use cloud-hosted model</b>
              <p
                className="muted"
                style={{ margin: "2px 0 0", fontSize: 12.5 }}
              >
                Allow selecting cloud providers above
              </p>
            </div>
            <button
              className={"toggle" + (cloud ? " on" : "")}
              onClick={() => setCloud((c) => !c)}
              aria-label="toggle cloud"
            >
              <span className="toggle-knob" />
            </button>
          </div>
        </div>
        <div className="modal-foot">
          <button className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={onClose}>
            Save settings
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
