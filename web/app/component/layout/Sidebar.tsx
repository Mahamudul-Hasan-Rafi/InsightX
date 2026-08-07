"use client";
import { useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import useSWR, { mutate } from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import { useAuth } from "@/app/component/auth/AuthProvider";
import { NAV } from "@/lib/dummy-data";
import { del, get } from "@/lib/utils/fetch.utils";
import {
  deleteConversation,
  deleteInsight,
  getConversations,
  getInsights,
  matchesInsightsList,
} from "@/config/url.config";
import type { ConversationSummary } from "@/lib/types/interface/features/chat.interface";
import type { InsightListResult } from "@/lib/types/interface/features/insight.interface";

interface HistoryDayGroup {
  day: string;
  items: { id: string; title: string }[];
}

/** The row awaiting delete confirmation — from either sidebar list. */
type PendingDelete = {
  kind: "conversation" | "insight";
  id: string;
  title: string;
} | null;

/* ── Collapsible section state ────────────────────────────────────────────
   The two contextual sections (Chat history / Saved) can each be collapsed
   to just their header — the user's own control over the sidebar's vertical
   budget, which matters most in a short window where both lists would
   otherwise be a couple of rows tall.

   The state is persisted (nobody wants to re-collapse on every page load)
   and lives in a module-level store read through useSyncExternalStore rather
   than in component state. That is the hydration-safe shape for a value that
   only exists on the client: the server snapshot is the default, the client
   snapshot comes from localStorage, and React reconciles the two itself.
   Reading storage in a useState initializer would mismatch hydration; doing
   it in a mount effect costs an extra render pass every mount.
   ---------------------------------------------------------------------- */
type SectionKey = "history" | "saved";
type CollapsedState = Record<SectionKey, boolean>;

const SECTIONS_STORAGE_KEY = "insightx.sidebar.collapsed";
const DEFAULT_COLLAPSED: CollapsedState = { history: false, saved: false };

let collapsedCache: CollapsedState | null = null;
const collapsedListeners = new Set<() => void>();

function subscribeCollapsed(onChange: () => void): () => void {
  collapsedListeners.add(onChange);
  return () => {
    collapsedListeners.delete(onChange);
  };
}

/** Must return a referentially STABLE object between changes — returning a
 *  fresh one each call makes useSyncExternalStore loop forever. Hence the
 *  cache, which is only replaced when a section is actually toggled. */
function getCollapsedSnapshot(): CollapsedState {
  if (collapsedCache) return collapsedCache;
  try {
    const raw = window.localStorage.getItem(SECTIONS_STORAGE_KEY);
    const parsed = raw ? (JSON.parse(raw) as Partial<CollapsedState>) : null;
    collapsedCache = parsed
      ? { history: !!parsed.history, saved: !!parsed.saved }
      : DEFAULT_COLLAPSED;
  } catch {
    collapsedCache = DEFAULT_COLLAPSED; // private mode / corrupt JSON
  }
  return collapsedCache;
}

function getCollapsedServerSnapshot(): CollapsedState {
  return DEFAULT_COLLAPSED; // no localStorage during SSR
}

function toggleCollapsedSection(key: SectionKey): void {
  const current = getCollapsedSnapshot();
  collapsedCache = { ...current, [key]: !current[key] };
  try {
    window.localStorage.setItem(
      SECTIONS_STORAGE_KEY,
      JSON.stringify(collapsedCache),
    );
  } catch {
    // Non-fatal: the section still toggles, it just won't be remembered.
  }
  for (const listener of collapsedListeners) listener();
}

/** Buckets conversations into Today / Yesterday / Previous 7 days / Older, by updated_at. */
function groupConversationsByDay(
  conversations: ConversationSummary[],
): HistoryDayGroup[] {
  const now = new Date();
  const startOfToday = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate(),
  );
  const startOfYesterday = new Date(startOfToday.getTime() - 86_400_000);
  const startOfWeek = new Date(startOfToday.getTime() - 7 * 86_400_000);

  const order = ["Today", "Yesterday", "Previous 7 days", "Older"];
  const buckets: Record<string, { id: string; title: string }[]> = {
    Today: [],
    Yesterday: [],
    "Previous 7 days": [],
    Older: [],
  };

  for (const c of conversations) {
    const updated = new Date(c.updated_at);
    const bucket =
      updated >= startOfToday
        ? "Today"
        : updated >= startOfYesterday
          ? "Yesterday"
          : updated >= startOfWeek
            ? "Previous 7 days"
            : "Older";
    buckets[bucket].push({ id: c.id, title: c.title });
  }

  return order
    .map((day) => ({ day, items: buckets[day] }))
    .filter((grp) => grp.items.length > 0);
}

interface SidebarProps {
  onOpenModal: (
    modal: "settings" | "notifications" | "profile" | "artifacts",
  ) => void;
  /** Off-canvas drawer state. Meaningful only below the 768px breakpoint —
   *  above it the sidebar is a static column and `.open` has no styles
   *  attached, so these props are inert rather than conditional. */
  open?: boolean;
  onClose?: () => void;
}
function parseRole(
  role: string,
): { prefix: string; feature: string; permission: string } | null {
  const parts = role.split(":");
  if (parts.length !== 3) return null;
  return { prefix: parts[0], feature: parts[1], permission: parts[2] };
}
function getAllowedFeatures(roles: string[]): Set<string> | "all" {
  if (roles.includes("insightx-admin")) return "all";

  const features = new Set<string>();
  for (const role of roles) {
    const parsed = parseRole(role);
    if (parsed?.prefix === "feat" && parsed.permission === "view") {
      features.add(parsed.feature);
    }
  }
  return features;
}

function initials(name?: string, email?: string): string {
  const source = (name ?? email ?? "?").trim();
  const parts = source.split(/\s+/).filter(Boolean);
  if (parts.length >= 2)
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  return source.slice(0, 2).toUpperCase();
}

export default function Sidebar({
  onOpenModal,
  open = false,
  onClose,
}: SidebarProps) {
  const pathname = usePathname();
  const router = useRouter();
  const searchParams = useSearchParams();
  const { user } = useAuth();
  const [pendingDelete, setPendingDelete] = useState<PendingDelete>(null);

  const page = pathname.replace("/", "").split("?")[0] || "insight";
  const isInsight = page === "insight";
  const activeChatId = searchParams.get("chat");
  const activeInsightId = searchParams.get("insight");

  const { data: conversations } = useSWR<ConversationSummary[]>(
    isInsight ? getConversations : null,
    get,
  );
  const historyGroups = groupConversationsByDay(conversations ?? []);

  // "Saved" section (US 111863/111864) — the 10 most recently saved
  // insights. Refetched (via mutate(getInsights(10, 0))) whenever
  // SaveInsightModal successfully saves a new one — see web/app/insight/
  // page.tsx's onSaved handler.
  const { data: savedInsights } = useSWR<InsightListResult>(
    isInsight ? getInsights(10, 0) : null,
    get,
  );

  // Keyed on a constant string, not the target URL — the conversation/
  // insight being deleted varies per row (same convention as the Shared-files
  // drawer's per-artifact triggers in component/modal/Modals.tsx).
  const { trigger: triggerDeleteConversation } = useSWRMutation(
    "conversation-delete",
    (_key: string, { arg }: { arg: string }) => del(deleteConversation(arg)),
  );
  const { trigger: triggerDeleteInsight } = useSWRMutation(
    "insight-delete",
    (_key: string, { arg }: { arg: string }) => del(deleteInsight(arg)),
  );

  // Row clicks only ARM the delete — one piece of state for both lists, tagged
  // with which kind it is, so the sidebar renders a single ConfirmModal
  // instead of two near-identical blocks.
  const askDeleteConversation = (
    e: React.MouseEvent,
    id: string,
    title: string,
  ) => {
    e.preventDefault(); // the delete button sits inside the row, not the Link —
    e.stopPropagation(); // but stop it from bubbling to any future wrapper click handler
    setPendingDelete({ kind: "conversation", id, title });
  };

  const askDeleteInsight = (e: React.MouseEvent, id: string, title: string) => {
    e.preventDefault();
    e.stopPropagation();
    setPendingDelete({ kind: "insight", id, title });
  };

  const doDeleteConversation = async (id: string) => {
    setPendingDelete(null);
    try {
      await triggerDeleteConversation(id);
      mutate(getConversations);
      // If the conversation being deleted is the one currently open, navigate
      // away — otherwise the page would keep showing a now-deleted chat.
      if (activeChatId === id) router.push("/insight");
    } catch (err) {
      console.error("[InsightX] Failed to delete conversation:", err);
    }
  };

  const doDeleteInsight = async (id: string) => {
    setPendingDelete(null);
    try {
      await triggerDeleteInsight(id);
      mutate(matchesInsightsList);
      if (activeInsightId === id) router.push("/insight");
    } catch (err) {
      console.error("[InsightX] Failed to delete insight:", err);
    }
  };

  const collapsed = useSyncExternalStore(
    subscribeCollapsed,
    getCollapsedSnapshot,
    getCollapsedServerSnapshot,
  );

  const allowed = getAllowedFeatures(user.roles ?? []);
  const visibleNav = NAV.filter(
    (n) => !n.feature || allowed === "all" || allowed.has(n.feature),
  );

  const displayName = user.name ?? user.username ?? user.email ?? "User";
  const avatarText = initials(user.name, user.email);

  // NO count badge on the section headers. Both of these lists are PAGES,
  // not complete sets — the conversations endpoint defaults to limit=20 and
  // returns a bare array with no total, and the insights call asks for 10 —
  // so `.length` here saturates at the page size and silently under-reports
  // the moment a user passes it. A number that is right until it quietly
  // isn't is worse than no number.
  const savedItems = savedInsights?.items ?? [];

  return (
    <aside
      id="ix-sidebar"
      className={"sidebar" + (open ? " open" : "")}
      // The drawer holds the app's only navigation on mobile, so name it for
      // screen readers. When closed it is visibility:hidden (see design.css),
      // which already removes it from the a11y tree and the tab order.
      aria-label="Main navigation"
    >
      {/* Close affordance for the off-canvas state. Hidden above 768px, where
          the sidebar is permanent and there is nothing to close. */}
      <button
        className="sb-close"
        onClick={onClose}
        aria-label="Close navigation menu"
      >
        <Icon name="x" size={18} stroke={2.2} />
      </button>

      <div className="sb-brand">
        <div className="brand-mark">
          <Icon name="insight" size={17} stroke={2} />
        </div>
        <div>
          <div className="brand-name">
            Insight<span>X</span>
          </div>
        </div>
      </div>

      {/* Everything between the brand and the footer, and the sidebar's ONE
          scroll container — same behaviour at every viewport size (see the
          "contextual bottom zone" block in design.css). Sections keep their
          natural height inside it and this band scrolls when it must, so
          nothing is ever divided into unusable slivers or overlapped. */}
      <div className="sb-mid">
        <div className="sb-section-label">Workspace</div>
        <nav className="sb-nav">
          {visibleNav.map((n) => (
            <Link
              key={n.id}
              href={`/${n.id}`}
              className={"nav-item" + (page === n.id ? " active" : "")}
            >
              <Icon name={n.icon} />
              {n.label}
            </Link>
          ))}
        </nav>

        {/* Order is deliberate: "Saved" — the BOUNDED list (10 items max) —
            is pinned above "Chat history", the unbounded one. With history
            first, a user with 60 conversations pushed Saved arbitrarily far
            down the scroller; this way whatever sits above Chat history is
            at most 10 rows, and the only list you ever scroll for is the one
            that can grow without limit. Same pinned-above-recents shape
            Slack and ChatGPT use. */}
        <div className="sb-zone">
          {isInsight ? (
            <>
              <section
                className={
                  "sb-context sb-context--saved" +
                  (collapsed.saved ? " is-collapsed" : "")
                }
              >
                <div className="sb-context-head">
                  {/* The heading itself is the collapse control — a bigger,
                      more obvious target than a lone chevron, and the way to
                      reclaim vertical space in a short window. */}
                  <button
                    type="button"
                    className="sb-sec-toggle"
                    aria-expanded={!collapsed.saved}
                    aria-controls="sb-sec-saved"
                    onClick={() => toggleCollapsedSection("saved")}
                    title={
                      collapsed.saved
                        ? "Expand saved insights"
                        : "Collapse saved insights"
                    }
                  >
                    <Icon
                      name="chevronD"
                      size={13}
                      stroke={2.4}
                      className="sb-sec-chevron"
                    />
                    <h4>Saved</h4>
                  </button>
                </div>
                <div className="sb-history" id="sb-sec-saved">
                  {savedItems.length === 0 ? (
                    <p className="sb-list-empty">No saved insights yet.</p>
                  ) : (
                    savedItems.map((ins) => (
                      <div className="history-row" key={ins.id}>
                        <Link
                          href={`/insight?insight=${ins.id}`}
                          className={
                            "history-item" +
                            (activeInsightId === ins.id ? " active" : "")
                          }
                          title={ins.title}
                        >
                          {ins.title}
                        </Link>
                        <button
                          className="history-delete"
                          title="Delete insight"
                          onClick={(e) =>
                            askDeleteInsight(e, ins.id, ins.title)
                          }
                        >
                          <Icon name="x" size={13} stroke={2.2} />
                        </button>
                      </div>
                    ))
                  )}
                </div>
              </section>

              <section
                className={
                  "sb-context sb-context--history" +
                  (collapsed.history ? " is-collapsed" : "")
                }
              >
                <div className="sb-context-head">
                  <button
                    type="button"
                    className="sb-sec-toggle"
                    aria-expanded={!collapsed.history}
                    aria-controls="sb-sec-history"
                    onClick={() => toggleCollapsedSection("history")}
                    title={
                      collapsed.history
                        ? "Expand chat history"
                        : "Collapse chat history"
                    }
                  >
                    <Icon
                      name="chevronD"
                      size={13}
                      stroke={2.4}
                      className="sb-sec-chevron"
                    />
                    <h4>Chat history</h4>
                  </button>
                  <button
                    className="sb-newchat"
                    onClick={() => router.push("/insight")}
                  >
                    <Icon name="plus" /> New
                  </button>
                </div>
                <div className="sb-history" id="sb-sec-history">
                  {historyGroups.length === 0 ? (
                    <p className="sb-list-empty">No conversations yet.</p>
                  ) : (
                    historyGroups.map((grp, gi) => (
                      <div key={gi}>
                        <div className="history-day">{grp.day}</div>
                        {grp.items.map((item) => (
                          <div className="history-row" key={item.id}>
                            <Link
                              href={`/insight?chat=${item.id}`}
                              className={
                                "history-item" +
                                (activeChatId === item.id ? " active" : "")
                              }
                              title={item.title}
                            >
                              {item.title}
                            </Link>
                            <button
                              className="history-delete"
                              title="Delete conversation"
                              onClick={(e) =>
                                askDeleteConversation(e, item.id, item.title)
                              }
                            >
                              <Icon name="x" size={13} stroke={2.2} />
                            </button>
                          </div>
                        ))}
                      </div>
                    ))
                  )}
                </div>
              </section>
            </>
          ) : (
            <div className="sb-context">
              <div className="sb-context-empty">
                <Icon name="history" />
                <p>
                  Chat history appears here while you&apos;re on the Insight
                  page.
                </p>
              </div>
            </div>
          )}
        </div>
      </div>

      <div className="sb-footer">
        {/* The name/email truncate with an ellipsis on narrow sidebars (see
            .sb-profile .who in design.css) — the title attribute keeps the
            full values reachable on hover. */}
        <button
          className="sb-profile"
          onClick={() => onOpenModal("profile")}
          title={user.email ? `${displayName} · ${user.email}` : displayName}
        >
          <div className="avatar">{avatarText}</div>
          <div className="who">
            <b>{displayName}</b>
            <small>{user.email ?? ""}</small>
          </div>
        </button>
        <div className="sb-foot-actions">
          {/* Shared files lives in Topbar now (visible only on /insight,
              where every artifact actually comes from) — removed the
              duplicate that used to sit here too. */}
          <button
            className="sb-foot-btn has-dot"
            title="Notifications"
            onClick={() => onOpenModal("notifications")}
          >
            <Icon name="bell" />
          </button>
          <button
            className="sb-foot-btn"
            title="Settings"
            onClick={() => onOpenModal("settings")}
          >
            <Icon name="dots" />
          </button>
        </div>
      </div>

      {/* Rendered inside the <aside>, but it portals to document.body — so it
          is unaffected by the sidebar's own visibility:hidden in the closed
          mobile drawer state. */}
      {pendingDelete && (
        <ConfirmModal
          title={
            pendingDelete.kind === "conversation"
              ? "Delete conversation"
              : "Delete saved insight"
          }
          message={
            pendingDelete.kind === "conversation" ? (
              <>
                <strong>{pendingDelete.title}</strong> and every message in it
                will be permanently deleted. This cannot be undone.
              </>
            ) : (
              <>
                <strong>{pendingDelete.title}</strong> and every version of its
                PDF will be permanently deleted. This cannot be undone.
              </>
            )
          }
          confirmLabel="Delete"
          onConfirm={() =>
            pendingDelete.kind === "conversation"
              ? doDeleteConversation(pendingDelete.id)
              : doDeleteInsight(pendingDelete.id)
          }
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </aside>
  );
}
