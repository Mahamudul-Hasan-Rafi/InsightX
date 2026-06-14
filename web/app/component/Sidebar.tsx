'use client';

import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import Icon from './Icon';
import { NAV, HISTORY } from '@/lib/dummy-data';

interface SidebarProps {
  onOpenModal: (modal: 'settings' | 'notifications' | 'profile') => void;
}

export default function Sidebar({ onOpenModal }: SidebarProps) {
  const pathname = usePathname();
  const router = useRouter();

  const page = pathname.replace('/', '').split('?')[0] || 'insight';
  const isInsight = page === 'insight';

  return (
    <aside className="sidebar">
      <div className="sb-brand">
        <div className="brand-mark">
          <Icon name="insight" size={17} stroke={2} />
        </div>
        <div>
          <div className="brand-name">Insight<span>X</span></div>
          <div className="brand-sub">Bank Intelligence</div>
        </div>
      </div>

      <div className="sb-section-label">Workspace</div>
      <nav className="sb-nav">
        {NAV.map(n => (
          <Link
            key={n.id}
            href={`/${n.id}`}
            className={'nav-item' + (page === n.id ? ' active' : '')}
          >
            <Icon name={n.icon} />
            {n.label}
            {n.id === 'datasource' && <span className="nav-badge">3</span>}
            {n.id === 'users' && <span className="nav-badge">7</span>}
          </Link>
        ))}
      </nav>

      {isInsight ? (
        <div className="sb-context">
          <div className="sb-context-head">
            <h4>Chat history</h4>
            <button className="sb-newchat" onClick={() => router.push('/insight')}>
              <Icon name="plus" /> New
            </button>
          </div>
          <div className="sb-history">
            {HISTORY.map((grp, gi) => (
              <div key={gi}>
                <div className="history-day">{grp.day}</div>
                {grp.items.map(item => (
                  <Link
                    key={item.id}
                    href={`/insight?chat=${item.id}`}
                    className={'history-item' + (pathname.includes(`chat=${item.id}`) ? ' active' : '')}
                  >
                    {item.title}
                  </Link>
                ))}
              </div>
            ))}
          </div>
        </div>
      ) : (
        <div className="sb-context">
          <div className="sb-context-empty">
            <Icon name="history" />
            <p>Chat history appears here while you&apos;re on the Insight page.</p>
          </div>
        </div>
      )}

      <div className="sb-footer">
        <button className="sb-profile" onClick={() => onOpenModal('profile')}>
          <div className="avatar">FR</div>
          <div className="who">
            <b>Farhana R.</b>
            <small>Administrator</small>
          </div>
        </button>
        <div className="sb-foot-actions">
          <button
            className="sb-foot-btn has-dot"
            title="Notifications"
            onClick={() => onOpenModal('notifications')}
          >
            <Icon name="bell" />
          </button>
          <button
            className="sb-foot-btn"
            title="Settings"
            onClick={() => onOpenModal('settings')}
          >
            <Icon name="dots" />
          </button>
        </div>
      </div>
    </aside>
  );
}
