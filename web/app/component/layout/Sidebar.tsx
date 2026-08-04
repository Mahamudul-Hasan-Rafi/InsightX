"use client";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import useSWR, { mutate } from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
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

export default function Sidebar({ onOpenModal }: SidebarProps) {
  const pathname = usePathname();
  const router = useRouter();
  const searchParams = useSearchParams();
  const { user } = useAuth();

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

  const handleDeleteConversation = async (e: React.MouseEvent, id: string) => {
    e.preventDefault(); // the delete button sits inside the row, not the Link —
    e.stopPropagation(); // but stop it from bubbling to any future wrapper click handler
    if (!window.confirm("Delete this conversation? This cannot be undone."))
      return;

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

  const handleDeleteInsight = async (e: React.MouseEvent, id: string) => {
    e.preventDefault();
    e.stopPropagation();
    if (!window.confirm("Delete this saved insight? This cannot be undone."))
      return;

    try {
      await triggerDeleteInsight(id);
      mutate(matchesInsightsList);
      if (activeInsightId === id) router.push("/insight");
    } catch (err) {
      console.error("[InsightX] Failed to delete insight:", err);
    }
  };

  const allowed = getAllowedFeatures(user.roles ?? []);
  const visibleNav = NAV.filter(
    (n) => !n.feature || allowed === "all" || allowed.has(n.feature),
  );

  const displayName = user.name ?? user.username ?? user.email ?? "User";
  const avatarText = initials(user.name, user.email);

  return (
    <aside className="sidebar">
      <div className="sb-brand">
        <div className="brand-mark">
          <Icon name="insight" size={17} stroke={2} />
        </div>
        <div>
          <div className="brand-name">
            Insight<span>X</span>
          </div>
          <div className="brand-sub">Bank Intelligence</div>
        </div>
      </div>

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
            {n.id === "datasource" && <span className="nav-badge">3</span>}
            {n.id === "users" && <span className="nav-badge">7</span>}
          </Link>
        ))}
      </nav>

      {isInsight ? (
        <div className="sb-context">
          <div className="sb-context-head">
            <h4>Chat history</h4>
            <button
              className="sb-newchat"
              onClick={() => router.push("/insight")}
            >
              <Icon name="plus" /> New
            </button>
          </div>
          <div className="sb-history">
            {historyGroups.length === 0 ? (
              <div
                style={{
                  fontSize: 12,
                  color: "var(--text-faint)",
                  padding: "4px 4px",
                }}
              >
                No conversations yet.
              </div>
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
                      >
                        {item.title}
                      </Link>
                      <button
                        className="history-delete"
                        title="Delete conversation"
                        onClick={(e) => handleDeleteConversation(e, item.id)}
                      >
                        <Icon name="x" size={13} stroke={2.2} />
                      </button>
                    </div>
                  ))}
                </div>
              ))
            )}
          </div>
        </div>
      ) : (
        <div className="sb-context">
          <div className="sb-context-empty">
            <Icon name="history" />
            <p>
              Chat history appears here while you&apos;re on the Insight page.
            </p>
          </div>
        </div>
      )}

      {isInsight && (
        <div
          className="sb-context"
          style={{ borderTop: "1px solid var(--border-soft)" }}
        >
          <div className="sb-context-head">
            <h4>Saved</h4>
          </div>
          <div className="sb-history">
            {!savedInsights || savedInsights.items.length === 0 ? (
              <div
                style={{
                  fontSize: 12,
                  color: "var(--text-faint)",
                  padding: "4px 4px",
                }}
              >
                No saved insights yet.
              </div>
            ) : (
              savedInsights.items.map((ins) => (
                <div className="history-row" key={ins.id}>
                  <Link
                    href={`/insight?insight=${ins.id}`}
                    className={
                      "history-item" +
                      (activeInsightId === ins.id ? " active" : "")
                    }
                    title={ins.title}
                  >
                    <Icon
                      name="star"
                      size={12}
                      style={{ marginRight: 4, flexShrink: 0 }}
                    />
                    {ins.title}
                  </Link>
                  <button
                    className="history-delete"
                    title="Delete insight"
                    onClick={(e) => handleDeleteInsight(e, ins.id)}
                  >
                    <Icon name="x" size={13} stroke={2.2} />
                  </button>
                </div>
              ))
            )}
          </div>
        </div>
      )}

      <div className="sb-footer">
        <button className="sb-profile" onClick={() => onOpenModal("profile")}>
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
    </aside>
  );
}
