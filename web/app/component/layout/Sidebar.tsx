"use client";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import useSWR, { mutate } from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import { useAuth } from "@/app/component/auth/AuthProvider";
import { NAV } from "@/lib/dummy-data";
import { del, get, patch } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import {
  deleteConversation,
  deleteInsight,
  getConversations,
  getInsights,
  matchesConversationsList,
  getNotificationsUnreadCount,
  matchesInsightsList,
  patchConversation,
} from "@/config/url.config";
import { NOTIFICATION_POLL_MS } from "@/lib/utils/notification-poll";
import type {
  ConversationRenamePayload,
  ConversationSummary,
} from "@/lib/types/interface/features/chat.interface";
import type { InsightListResult } from "@/lib/types/interface/features/insight.interface";
import type { UnreadCountResult } from "@/lib/types/interface/features/notification.interface";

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

/*
 * "Show more" page sizes for the two contextual lists.
 *
 * These are the INITIAL sizes and also the step each "Show more" click adds.
 * They match what each list previously fetched as its one-and-only page, so
 * first paint is unchanged — the only difference is that the list can now
 * grow past it instead of silently truncating.
 *
 * Both lists grow a LIMIT rather than walking an offset. For chat history
 * that is required for correctness (see getConversations' comment in
 * config/url.config.ts — `updated_at DESC` reorders under you, so offset
 * paging duplicates and skips rows). For saved insights, `created_at DESC`
 * is stable and offset paging would be safe, but keeping both lists on one
 * mechanism means one mental model and one shape of bug, and re-fetching a
 * few dozen summary rows costs nothing.
 */
const HISTORY_PAGE_SIZE = 20;
const SAVED_PAGE_SIZE = 10;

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
  // Inline rename — which conversation row is in edit mode, and its draft.
  // Same shape as InsightViewer's title rename, scoped to one row at a time.
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const renameInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (renamingId) renameInputRef.current?.select();
  }, [renamingId]);

  const page = pathname.replace("/", "").split("?")[0] || "insight";
  const isInsight = page === "insight";
  const activeChatId = searchParams.get("chat");
  const activeInsightId = searchParams.get("insight");

  // How many rows each list is currently willing to show. Grown by the
  // "Show more" controls at the bottom of each section. This state lives in
  // the Sidebar, which AppShell keeps mounted across route changes, so an
  // expanded list stays expanded while the user navigates.
  const [historyLimit, setHistoryLimit] = useState(HISTORY_PAGE_SIZE);
  const [savedLimit, setSavedLimit] = useState(SAVED_PAGE_SIZE);

  // Ask for one MORE than we intend to render. The conversations endpoint
  // returns a bare array with no total, so the presence of that extra row is
  // the only way to know whether another page exists without a second
  // request — and it avoids the alternative heuristic (`length === limit`),
  // which offers a "Show more" that turns out to load nothing whenever the
  // count lands exactly on a page boundary.
  const { data: conversationsPage } = useSWR<ConversationSummary[]>(
    isInsight ? getConversations(historyLimit + 1) : null,
    get,
    // Growing the limit changes the SWR KEY, and SWR resets `data` to
    // undefined on a key change. Without this the whole list would blank out
    // and the section would flash its "No conversations yet." empty state on
    // every "Show more" click, until the larger page arrived.
    { keepPreviousData: true },
  );
  const conversations = conversationsPage ?? [];
  const hasMoreConversations = conversations.length > historyLimit;
  // Slice BEFORE grouping — the probe row must not reach the day buckets, or
  // it would render as a real entry and the list would show one row more
  // than the user asked for.
  const historyGroups = groupConversationsByDay(
    conversations.slice(0, historyLimit),
  );

  // "Saved" section (US 111863/111864) — the most recently saved insights.
  // Refetched (via mutate(matchesInsightsList)) whenever SaveInsightModal
  // successfully saves a new one — see web/app/insight/page.tsx's onSaved
  // handler. Unlike conversations this endpoint DOES return a total, so
  // "is there more" is exact rather than probed.
  const { data: savedInsights } = useSWR<InsightListResult>(
    isInsight ? getInsights(savedLimit, 0) : null,
    get,
    { keepPreviousData: true }, // same key-change blanking as above
  );

  // M7 — the bell's unread badge. Polls on every page (unlike the two hooks
  // above, which are gated on isInsight) because a notification raised while
  // the user sits on /datasource still has to surface. Deliberately hits the
  // dedicated count endpoint rather than the list: one indexed COUNT instead
  // of 30 rows and their JSONB payloads, every 45s. Shares its SWR key with
  // the open drawer, so the two dedupe into a single request.
  const { data: unreadData } = useSWR<UnreadCountResult>(
    getNotificationsUnreadCount,
    get,
    { refreshInterval: NOTIFICATION_POLL_MS },
  );
  const unreadCount = unreadData?.unread ?? 0;

  // Keyed on a constant string, not the target URL — the conversation/
  // insight being deleted varies per row (same convention as the Shared-files
  // drawer's per-artifact triggers in component/modal/Modals.tsx).
  const { trigger: triggerDeleteConversation } = useSWRMutation(
    "conversation-delete",
    (_key: string, { arg }: { arg: string }) => del(deleteConversation(arg)),
  );
  const { trigger: triggerRenameConversation, isMutating: renaming } =
    useSWRMutation<
      ConversationSummary,
      Error,
      string,
      { id: string; payload: ConversationRenamePayload }
    >("conversation-rename", (_key, { arg }) =>
      patch<ConversationSummary, ConversationRenamePayload>(
        patchConversation(arg.id),
        arg.payload,
      ),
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
      mutate(matchesConversationsList);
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

  // ── Inline rename ───────────────────────────────────────────────────────
  // Same shape as InsightViewer's title rename: click the pencil to swap the
  // row's Link for an input, Enter/blur commits, Escape cancels.
  const askRenameConversation = (
    e: React.MouseEvent,
    id: string,
    title: string,
  ) => {
    e.preventDefault(); // the button sits inside the row alongside the Link
    e.stopPropagation();
    setRenameDraft(title);
    setRenamingId(id);
  };

  const cancelRename = () => {
    setRenamingId(null);
    setRenameDraft("");
  };

  const commitRename = async (id: string, previousTitle: string) => {
    const title = renameDraft.trim();
    // Empty or unchanged: collapse without a network call, exactly like the
    // insights rename. Avoids bumping updated_at (which re-sorts this list).
    if (!title || title === previousTitle) {
      cancelRename();
      return;
    }
    try {
      await triggerRenameConversation({ id, payload: { title } });
      cancelRename();
      mutate(matchesConversationsList);
    } catch (err) {
      // Stay in edit mode so the typed title isn't lost to a transient failure.
      toast.error(
        err instanceof Error ? err.message : "Failed to rename conversation",
      );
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
  // not complete sets, so `.length` here saturates at the current limit and
  // silently under-reports. A number that is right until it quietly isn't is
  // worse than no number. (`savedInsights.total` IS a true count, but showing
  // it on one section and not the other would read as an inconsistency.)
  const savedItems = savedInsights?.items ?? [];
  // Exact, not probed: this endpoint returns the full total alongside the page.
  const hasMoreSaved = (savedInsights?.total ?? 0) > savedItems.length;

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
                  {hasMoreSaved && (
                    <button
                      type="button"
                      className="sb-show-more"
                      onClick={() =>
                        setSavedLimit((n) => n + SAVED_PAGE_SIZE)
                      }
                    >
                      Show more
                    </button>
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
                    /* A bare push("/insight") is a NO-OP whenever the user is
                       already on /insight without a ?chat= param — the URL does
                       not change, so the page's effect (which keys on the chat
                       param) never re-fires and the open conversation stays on
                       screen. The timestamp guarantees a URL change every time,
                       which is the only signal this layout component can send:
                       the page owns the conversation state and lives in a
                       different tree, so its reset function is unreachable from
                       here. The page strips the param immediately after
                       handling it, so it never lingers in the address bar. */
                    onClick={() => router.push(`/insight?new=${Date.now()}`)}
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
                        {grp.items.map((item) =>
                          renamingId === item.id ? (
                            // Edit mode swaps the Link for an input in place,
                            // so the row keeps its position while renaming.
                            <div className="history-row" key={item.id}>
                              <input
                                ref={renameInputRef}
                                className="history-rename-input"
                                value={renameDraft}
                                maxLength={255}
                                disabled={renaming}
                                autoFocus
                                onChange={(e) => setRenameDraft(e.target.value)}
                                onBlur={() => commitRename(item.id, item.title)}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") {
                                    e.preventDefault();
                                    commitRename(item.id, item.title);
                                  } else if (e.key === "Escape") {
                                    e.preventDefault();
                                    cancelRename();
                                  }
                                }}
                              />
                            </div>
                          ) : (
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
                                className="history-rename"
                                title="Rename conversation"
                                onClick={(e) =>
                                  askRenameConversation(e, item.id, item.title)
                                }
                              >
                                <Icon name="edit" size={12} stroke={2.2} />
                              </button>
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
                          ),
                        )}
                      </div>
                    ))
                  )}
                  {hasMoreConversations && (
                    <button
                      type="button"
                      className="sb-show-more"
                      onClick={() =>
                        setHistoryLimit((n) => n + HISTORY_PAGE_SIZE)
                      }
                    >
                      Show more
                    </button>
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
          {/* M7: the dot used to be hardcoded (className included has-dot
              unconditionally), so it showed even with nothing to read. It is
              now driven by the real unread count, and shows the number. */}
          <button
            className="sb-foot-btn"
            title={
              unreadCount > 0
                ? `Notifications — ${unreadCount} unread`
                : "Notifications"
            }
            onClick={() => onOpenModal("notifications")}
          >
            <Icon name="bell" />
            {unreadCount > 0 && (
              <span className="sb-badge">
                {unreadCount > 99 ? "99+" : unreadCount}
              </span>
            )}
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
