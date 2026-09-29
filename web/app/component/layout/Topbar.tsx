'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import Icon from '@/app/component/common/Icon';
import { useAuth } from '@/app/component/auth/AuthProvider';
import { useActiveConversationId } from '@/lib/utils/use-active-conversation';
import { accessiblePage } from '@/lib/utils/route-access.utils';

const PAGE_META: Record<string, { title: string; crumb: string }> = {
  insight:    { title: 'Insight',     crumb: 'Ask your data' },
  dashboard:  { title: 'Dashboard',   crumb: 'Overview' },
  datasource: { title: 'Data Source', crumb: 'Connections' },
  users:      { title: 'Users',       crumb: 'Access management' },
  glossary:   { title: 'Glossary',    crumb: 'Shared vocabulary' },
  developers: { title: 'Developers',  crumb: 'API & integration' },
};

interface TopbarProps {
  onOpenModal: (modal: 'artifacts') => void;
  /** Opens/closes the off-canvas sidebar. Only reachable below 768px, where
   *  `.nav-toggle` stops being display:none — see design.css. */
  onToggleNav: () => void;
  navOpen: boolean;
}

export default function Topbar({ onOpenModal, onToggleNav, navOpen }: TopbarProps) {
  const pathname = usePathname();
  const { user } = useAuth();
  // "" for a page the user can't view — the page-specific actions below
  // (New chat, Shared files, Export) then don't render next to RouteGuard's
  // "no access" panel, and the title falls back to "InsightX".
  const page = accessiblePage(pathname, user.roles);
  const meta = PAGE_META[page] ?? { title: 'InsightX', crumb: '' };
  // Shared files only makes sense once a chat exists to scope it to — before
  // that there is nothing to be "shared files of" yet (see ArtifactsDrawer's
  // matching conversation-scoping in Modals.tsx).
  const activeConversationId = useActiveConversationId();

  return (
    <header className="topbar">
      {/* Rendered at every width but only VISIBLE below 768px (CSS-driven, so
          the breakpoint has one home). aria-expanded/aria-controls keep the
          disclosure relationship legible to assistive tech. */}
      <button
        className="nav-toggle"
        onClick={onToggleNav}
        aria-label={navOpen ? 'Close navigation menu' : 'Open navigation menu'}
        aria-expanded={navOpen}
        aria-controls="ix-sidebar"
      >
        <Icon name="menu" size={20} />
      </button>
      <h1>{meta.title}</h1>
      {meta.crumb && <span className="crumb">/ {meta.crumb}</span>}
      {/* Shared files is chat-specific (every artifact — CSV/chart/PDF report —
          comes out of the /insight chat), so it only makes sense to show the
          shortcut there, not on every page in the app — and only once a chat
          is actually active, otherwise there's nothing to scope it to (before
          this check, the button appeared on the bare "Pick a Datasource"
          screen and opened an unscoped, all-chats artifact listing). */}
      {page === 'insight' && activeConversationId && (
        <button
          className="topbar-shared-btn"
          title="Shared files"
          onClick={() => onOpenModal('artifacts')}
        >
          {/* Label is wrapped so the ≤768px rule can hide the text and leave
              an icon-only button, instead of letting it crowd out the title. */}
          <Icon name="doc" size={14} /> <span>Shared files</span>
        </button>
      )}
      <div className="topbar-actions">
        {page === 'dashboard' && (
          <button className="btn btn-ghost btn-sm">
            <Icon name="download" size={14} /> Export
          </button>
        )}
        {page === 'insight' && (
          <Link href="/insight" className="btn btn-subtle btn-sm">
            <Icon name="plus" size={14} /> New chat
          </Link>
        )}
      </div>
    </header>
  );
}
