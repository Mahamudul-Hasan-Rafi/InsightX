'use client';

// Page-level access guard for feature routes (/insight, /datasource, ...).
//
// Wraps every authenticated page inside AppShell. If the current URL belongs
// to a feature the user lacks the `feat:{feature}:view` role for, the page is
// REPLACED by a "no access" panel — not overlaid. That distinction matters:
// the page component never mounts, so none of its data fetching, socket
// connection (the insight chat) or side effects ever run for a user who
// shouldn't be there.
//
// Before this existed the Sidebar merely hid the nav item, so typing /insight
// into the address bar opened the page anyway. The route → role mapping is
// lib/utils/route-access.utils.ts (derived from the sidebar's NAV config), so
// the nav and this guard always agree on who may open what.
//
// UX layer only — the backend authorises every API call independently.

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import type { ReactNode } from 'react';

import Icon from '@/app/component/common/Icon';
import { useAuth } from '@/app/component/auth/AuthProvider';
import { canViewFeature } from '@/lib/utils/roles.utils';
import { allowedNavItems, navItemForPath } from '@/lib/utils/route-access.utils';

export default function RouteGuard({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const { user } = useAuth();
  const item = navItemForPath(pathname);

  // Routes that aren't feature pages (landing "/", /activity-log with its own
  // in-page admin check, /viz-demo) pass straight through.
  if (!item || canViewFeature(user.roles, item.feature)) {
    return <>{children}</>;
  }

  return <NoAccess pageLabel={item.label} feature={item.feature} />;
}

/**
 * Full-page "no access" state, in the same empty-state style the admin-only
 * pages (activity log, API keys) already use.
 *
 * With `pageLabel`: the user opened a specific page they can't view.
 * Without it: the user can't view ANY page (landing with zero feature roles).
 *
 * Always offers a way forward — the first page they CAN open, or, if there is
 * none, Sign out (so they can switch to an account that has access).
 */
export function NoAccess({ pageLabel, feature }: { pageLabel?: string; feature?: string }) {
  const { user, logout } = useAuth();
  const destination = allowedNavItems(user.roles)[0];

  return (
    <div className="page-inner fade-up">
      <div className="empty-state">
        <div className="es-ic">
          <Icon name="lock" size={22} />
        </div>
        {pageLabel ? (
          <>
            <h3>You don&apos;t have access to {pageLabel}</h3>
            <p>
              This page requires the <b>feat:{feature}:view</b> role. Contact
              your administrator if you need access.
            </p>
          </>
        ) : (
          <>
            <h3>No pages available</h3>
            <p>
              Your account doesn&apos;t have access to any InsightX pages yet.
              Contact your administrator to be granted access.
            </p>
          </>
        )}
        <div style={{ marginTop: 16 }}>
          {destination ? (
            <Link href={`/${destination.id}`} className="btn btn-primary">
              Go to {destination.label}
            </Link>
          ) : (
            <button type="button" className="btn btn-ghost" onClick={logout}>
              Sign out
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
