'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import Icon from '@/app/component/common/Icon';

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
}

export default function Topbar({ onOpenModal }: TopbarProps) {
  const pathname = usePathname();
  const page = pathname.replace('/', '').split('/')[0] || 'insight';
  const meta = PAGE_META[page] ?? { title: 'InsightX', crumb: '' };

  return (
    <header className="topbar">
      <h1>{meta.title}</h1>
      {meta.crumb && <span className="crumb">/ {meta.crumb}</span>}
      {/* Shared files is chat-specific (every artifact — CSV/chart/PDF report —
          comes out of the /insight chat), so it only makes sense to show the
          shortcut there, not on every page in the app. */}
      {page === 'insight' && (
        <button
          className="topbar-shared-btn"
          title="Shared files"
          onClick={() => onOpenModal('artifacts')}
        >
          <Icon name="doc" size={14} /> Shared files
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
