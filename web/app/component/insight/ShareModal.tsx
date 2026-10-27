"use client";

/**
 * component/insight/ShareModal.tsx
 *
 * M6 — Export Insight (Feature 107130), Stories 115259 + 115260.
 *
 * Story 115259's AC: "Frontend 'Share' modal: toggle public/private, email
 * input chips for private, expiry date picker, copy-link button."
 * Story 115260's AC: "'Embed' tab in the Share modal generates a
 * copy-pasteable <iframe src=".../embed/{share_token}" ...> snippet" plus a
 * toggleable watermark.
 *
 * Both live here because they are two views of ONE share record — 115260 says
 * explicitly that embedding "requires a share token to exist". So the Embed tab
 * is not a separate creation flow; it renders the snippet for whichever link is
 * currently selected, and there is nothing to embed until a link exists.
 *
 * Markup follows the modal skeleton used throughout Modals.tsx (overlay →
 * modal → modal-head / modal-body / modal-foot), and the SWR wiring follows the
 * M9 SettingsModal: useSWR for the read, an explicitly-typed useSWRMutation for
 * the write, then toast + revalidate.
 */

import { useMemo, useState } from "react";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import {
  deleteInsightShare,
  getInsightShares,
  postInsightShare,
} from "@/config/url.config";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import { ModalPortal } from "@/app/component/modal/Modal";
import { del, get, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import type {
  CreateSharePayload,
  InsightShare,
  ShareListResult,
  ShareVisibility,
} from "@/lib/types/interface/features/insightShare.interface";

interface ShareModalProps {
  insightId: string;
  insightTitle: string;
  onClose: () => void;
}

type Tab = "link" | "embed";

/** Rough email shape check — the backend is the real validator; this is UX polish. */
function looksLikeEmail(value: string): boolean {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value);
}

export default function ShareModal({ insightId, insightTitle, onClose }: ShareModalProps) {
  const [tab, setTab] = useState<Tab>("link");
  // The link awaiting revoke confirmation.
  const [pendingRevoke, setPendingRevoke] = useState<InsightShare | null>(null);

  // ── Create-form state ──────────────────────────────────────────────────
  const [visibility, setVisibility] = useState<ShareVisibility>("private");
  const [emails, setEmails] = useState<string[]>([]);
  const [emailDraft, setEmailDraft] = useState("");
  const [expiresAt, setExpiresAt] = useState("");
  const [watermark, setWatermark] = useState(true);
  // No refresh_interval_seconds — a report is a static PDF, so the embed
  // doesn't poll (see app/db/models/insight_share.py for why). A new
  // version becomes visible the next time the host page loads the iframe.

  /** Which existing share the Embed tab builds a snippet for. */
  const [selectedToken, setSelectedToken] = useState<string | null>(null);

  const listKey = getInsightShares(insightId);
  const { data, isLoading, mutate: refreshShares } =
    useSWR<ShareListResult>(listKey, get);

  const shares = useMemo(() => data?.items ?? [], [data]);
  const activeShares = useMemo(() => shares.filter((s) => s.is_active), [shares]);

  // Default the Embed tab to the newest still-usable link, so the common case
  // (create a link, switch to Embed, copy) needs no extra click.
  const embedShare: InsightShare | null = useMemo(() => {
    if (selectedToken) {
      return shares.find((s) => s.share_token === selectedToken) ?? null;
    }
    return activeShares[0] ?? null;
  }, [selectedToken, shares, activeShares]);

  const { trigger: triggerCreate, isMutating: creating } = useSWRMutation<
    InsightShare, Error, string, CreateSharePayload
  >(postInsightShare(insightId), (url, { arg }) =>
    post<InsightShare, CreateSharePayload>(url, arg),
  );

  // Keyed on a constant: the revoke URL embeds the token, so it varies per call.
  const { trigger: triggerRevoke, isMutating: revoking } = useSWRMutation(
    "insight-share-revoke",
    (_key: string, { arg }: { arg: string }) => del(deleteInsightShare(insightId, arg)),
  );

  function commitEmailDraft(): boolean {
    const candidate = emailDraft.trim().toLowerCase();
    if (!candidate) return true;
    if (!looksLikeEmail(candidate)) {
      toast.error(`"${candidate}" doesn't look like an email address.`);
      return false;
    }
    if (!emails.includes(candidate)) setEmails((prev) => [...prev, candidate]);
    setEmailDraft("");
    return true;
  }

  function handleEmailKey(e: React.KeyboardEvent<HTMLInputElement>) {
    // Enter or comma commits a chip; Backspace on an empty field removes the last.
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      commitEmailDraft();
    } else if (e.key === "Backspace" && !emailDraft && emails.length) {
      setEmails((prev) => prev.slice(0, -1));
    }
  }

  async function handleCreate() {
    // A half-typed address left in the input is almost always meant to be
    // included — commit it before validating rather than silently dropping it.
    if (!commitEmailDraft()) return;
    const recipients = emailDraft.trim() && looksLikeEmail(emailDraft.trim().toLowerCase())
      ? [...emails, emailDraft.trim().toLowerCase()]
      : emails;

    if (visibility === "private" && recipients.length === 0) {
      toast.error("Add at least one recipient, or switch the link to Public.");
      return;
    }

    const payload: CreateSharePayload = {
      visibility,
      allowed_emails: visibility === "private" ? recipients : undefined,
      // datetime-local gives "YYYY-MM-DDTHH:mm" with no zone; the backend reads
      // a naive value as UTC (see share_service._parse_expiry).
      expires_at: expiresAt ? expiresAt : undefined,
      watermark,
    };

    try {
      const created = await triggerCreate(payload);
      await refreshShares();
      setSelectedToken(created.share_token);
      await copy(created.share_url, "Link created and copied to your clipboard.");
      // Reset only the recipient list — visibility/expiry/watermark are likely
      // to be reused for a second link.
      setEmails([]);
      setEmailDraft("");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not create the share link.");
    }
  }

  async function doRevoke(share: InsightShare) {
    setPendingRevoke(null);
    try {
      await triggerRevoke(share.share_token);
      toast.success("Link revoked.");
      if (selectedToken === share.share_token) setSelectedToken(null);
      await refreshShares();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not revoke the link.");
    }
  }

  async function copy(text: string, successMessage: string) {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(successMessage);
    } catch {
      // Clipboard API needs a secure context; plain HTTP dev hosts don't have
      // one. Telling the user to copy manually beats a silent no-op.
      toast.error("Couldn't access the clipboard — select the text and copy it manually.");
    }
  }

  const embedSnippet = embedShare
    ? `<iframe src="${embedShare.embed_url}" width="100%" height="420" frameborder="0" ` +
      `title="${insightTitle.replace(/"/g, "&quot;")}" style="border:0"></iframe>`
    : "";

  return (
    // ModalPortal: renders on document.body (the viewer page is inside a
    // transformed .fade-up container, which would otherwise make this fixed
    // overlay position against the page box), locks background scroll and
    // closes on Escape. See component/modal/Modal.tsx.
    <ModalPortal onEscape={onClose}>
    <div className="overlay" onClick={onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 660 }}
      >
        <div className="modal-head">
          <Icon name="link" size={18} style={{ color: "var(--accent-text)" }} />
          <h2>Share “{insightTitle}”</h2>
          <button className="icon-btn x" onClick={onClose} aria-label="Close">
            <Icon name="x" />
          </button>
        </div>

        {/* Tabs */}
        <div
          className="row"
          style={{
            gap: 4,
            padding: "0 18px",
            borderBottom: "1px solid var(--border-soft)",
          }}
        >
          {(["link", "embed"] as Tab[]).map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              style={{
                background: "transparent",
                border: "none",
                borderBottom:
                  tab === t ? "2px solid var(--accent)" : "2px solid transparent",
                padding: "10px 12px",
                fontSize: 13,
                fontWeight: tab === t ? 700 : 500,
                color: tab === t ? "var(--text)" : "var(--text-muted)",
                cursor: "pointer",
              }}
            >
              {t === "link" ? "Share link" : "Embed"}
            </button>
          ))}
        </div>

        <div className="modal-body">
          {tab === "link" ? (
            <>
              {/* ── Visibility ──────────────────────────────────────────── */}
              <div style={{ marginBottom: 16 }}>
                <label style={labelStyle}>Who can view this</label>
                <div className="row" style={{ gap: 8 }}>
                  {(["private", "public"] as ShareVisibility[]).map((v) => (
                    <button
                      key={v}
                      onClick={() => setVisibility(v)}
                      className={visibility === v ? "btn btn-primary btn-sm" : "btn btn-subtle btn-sm"}
                    >
                      <Icon name={v === "private" ? "lock" : "link"} size={13} />
                      {v === "private" ? "Specific people" : "Anyone with the link"}
                    </button>
                  ))}
                </div>
                <p style={hintStyle}>
                  {visibility === "private"
                    ? "Recipients must sign in with a listed email address."
                    : "Anyone holding the URL can view this — no sign-in required."}
                </p>
              </div>

              {/* ── Recipient chips (private only) ──────────────────────── */}
              {visibility === "private" && (
                <div style={{ marginBottom: 16 }}>
                  <label style={labelStyle}>Recipients</label>
                  <div
                    style={{
                      display: "flex",
                      flexWrap: "wrap",
                      gap: 6,
                      padding: 8,
                      border: "1px solid var(--border-soft)",
                      borderRadius: 8,
                      background: "var(--surface)",
                    }}
                  >
                    {emails.map((email) => (
                      <span
                        key={email}
                        className="pill pill-blue"
                        style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                      >
                        {email}
                        <button
                          onClick={() => setEmails((prev) => prev.filter((e) => e !== email))}
                          aria-label={`Remove ${email}`}
                          style={{
                            background: "none", border: "none", cursor: "pointer",
                            padding: 0, display: "inline-flex", color: "inherit",
                          }}
                        >
                          <Icon name="x" size={11} />
                        </button>
                      </span>
                    ))}
                    <input
                      value={emailDraft}
                      onChange={(e) => setEmailDraft(e.target.value)}
                      onKeyDown={handleEmailKey}
                      onBlur={() => commitEmailDraft()}
                      placeholder={emails.length ? "Add another…" : "name@example.com"}
                      style={{
                        flex: 1, minWidth: 160, border: "none", outline: "none",
                        background: "transparent", fontSize: 12.5, color: "var(--text)",
                      }}
                    />
                  </div>
                  <p style={hintStyle}>Press Enter or comma after each address.</p>
                </div>
              )}

              {/* ── Expiry ──────────────────────────────────────────────── */}
              <div style={{ marginBottom: 16 }}>
                <label style={labelStyle}>Expires (optional)</label>
                <input
                  type="datetime-local"
                  value={expiresAt}
                  onChange={(e) => setExpiresAt(e.target.value)}
                  style={inputStyle}
                />
                <p style={hintStyle}>Leave empty for a link that never expires.</p>
              </div>

              {/* ── Embed-facing option ─────────────────────────────────── */}
              <div className="row" style={{ gap: 20, marginBottom: 4, flexWrap: "wrap" }}>
                <label style={{ ...labelStyle, display: "flex", alignItems: "center", gap: 8, marginBottom: 0 }}>
                  <input
                    type="checkbox"
                    checked={watermark}
                    onChange={(e) => setWatermark(e.target.checked)}
                  />
                  Show “Powered by InsightX” badge
                </label>
              </div>

              <button
                className="btn btn-primary btn-sm"
                onClick={handleCreate}
                disabled={creating}
                style={{ marginTop: 14 }}
              >
                <Icon name="plus" size={13} /> {creating ? "Creating…" : "Create link"}
              </button>

              {/* ── Existing links ──────────────────────────────────────── */}
              <div style={{ marginTop: 24 }}>
                <label style={labelStyle}>Existing links</label>
                {isLoading ? (
                  <span className="pill pill-blue">
                    <Spinner size={11} style={{ margin: 0 }} />
                    Loading…
                  </span>
                ) : shares.length === 0 ? (
                  <p style={{ ...hintStyle, marginTop: 0 }}>No links yet.</p>
                ) : (
                  <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
                    {shares.map((share) => (
                      <li
                        key={share.id}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          padding: "8px 0",
                          borderTop: "1px solid var(--border-soft)",
                          flexWrap: "wrap",
                        }}
                      >
                        <span className={share.is_active ? "pill pill-green" : "pill"}>
                          {share.revoked_at
                            ? "Revoked"
                            : share.is_active
                              ? share.visibility === "public" ? "Public" : "Private"
                              : "Expired"}
                        </span>
                        <span
                          style={{
                            flex: 1, minWidth: 180, fontSize: 11.5,
                            color: "var(--text-faint)", overflow: "hidden",
                            textOverflow: "ellipsis", whiteSpace: "nowrap",
                          }}
                          title={share.share_url}
                        >
                          {share.share_url}
                        </span>
                        {share.expires_at && (
                          <span style={{ fontSize: 11, color: "var(--text-faint)" }}>
                            until {new Date(share.expires_at).toLocaleDateString()}
                          </span>
                        )}
                        {share.is_active && (
                          <>
                            <button
                              className="btn btn-subtle btn-sm"
                              onClick={() => copy(share.share_url, "Link copied.")}
                            >
                              <Icon name="copy" size={12} /> Copy
                            </button>
                            <button
                              className="btn btn-subtle btn-sm"
                              disabled={revoking}
                              onClick={() => setPendingRevoke(share)}
                            >
                              <Icon name="trash" size={12} /> Revoke
                            </button>
                          </>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </>
          ) : (
            /* ── Embed tab ─────────────────────────────────────────────── */
            <>
              {!embedShare ? (
                <p style={{ fontSize: 13, color: "var(--text-muted)", margin: 0 }}>
                  Create a share link first — an embed needs a token to point at.
                  Switch to the <strong>Share link</strong> tab to make one.
                </p>
              ) : (
                <>
                  {activeShares.length > 1 && (
                    <div style={{ marginBottom: 14 }}>
                      <label style={labelStyle}>Which link to embed</label>
                      <select
                        value={embedShare.share_token}
                        onChange={(e) => setSelectedToken(e.target.value)}
                        style={inputStyle}
                      >
                        {activeShares.map((s) => (
                          <option key={s.id} value={s.share_token}>
                            {s.visibility === "public" ? "Public" : "Private"} ·{" "}
                            {new Date(s.created_at).toLocaleDateString()}
                          </option>
                        ))}
                      </select>
                    </div>
                  )}

                  <label style={labelStyle}>Paste this into your page</label>
                  <textarea
                    readOnly
                    value={embedSnippet}
                    onFocus={(e) => e.currentTarget.select()}
                    rows={4}
                    style={{
                      ...inputStyle,
                      fontFamily: "var(--font-mono, ui-monospace, Menlo, monospace)",
                      fontSize: 11.5,
                      resize: "vertical",
                    }}
                  />
                  <button
                    className="btn btn-primary btn-sm"
                    onClick={() => copy(embedSnippet, "Embed code copied.")}
                    style={{ marginTop: 10 }}
                  >
                    <Icon name="copy" size={13} /> Copy embed code
                  </button>

                  <p style={{ ...hintStyle, marginTop: 14 }}>
                    Renders the current version of the report. Saving a new
                    version replaces what an embed shows the next time its host
                    page loads.{" "}
                    {embedShare.watermark
                      ? "The “Powered by InsightX” badge is shown."
                      : "The badge is hidden."}
                    {" "}
                    {embedShare.visibility === "private"
                      ? "Because this link is private, only signed-in recipients will see it render."
                      : "Anyone who can load the hosting page will see it."}
                  </p>
                </>
              )}
            </>
          )}
        </div>

        <div className="modal-foot">
          <button className="btn btn-ghost" onClick={onClose}>
            Done
          </button>
        </div>
      </div>

      {/* Portals to document.body at z-index 95, so it lands ON TOP of this
          modal rather than inside its scroll area. */}
      {pendingRevoke && (
        <ConfirmModal
          title="Revoke share link"
          message="Anyone holding this link loses access immediately, including people who already have the page open. The link cannot be re-enabled — you would need to create a new one."
          confirmLabel="Revoke link"
          onConfirm={() => doRevoke(pendingRevoke)}
          onCancel={() => setPendingRevoke(null)}
        />
      )}
    </div>
    </ModalPortal>
  );
}

const labelStyle: React.CSSProperties = {
  display: "block",
  fontSize: 12,
  fontWeight: 700,
  color: "var(--text-muted)",
  marginBottom: 6,
};

const hintStyle: React.CSSProperties = {
  fontSize: 11.5,
  color: "var(--text-faint)",
  margin: "6px 0 0",
  lineHeight: 1.5,
};

const inputStyle: React.CSSProperties = {
  width: "100%",
  padding: "7px 10px",
  border: "1px solid var(--border-soft)",
  borderRadius: 8,
  background: "var(--surface)",
  color: "var(--text)",
  fontSize: 12.5,
  outline: "none",
};
