'use client';

// Landing route "/".
//
// Sends the user to the first page (in sidebar order) their roles allow —
// /insight for anyone with feat:insight:view, otherwise e.g. /datasource.
// This used to be an unconditional server-side redirect('/insight'), which
// dropped users WITHOUT the insight role onto a page they had no access to.
//
// It has to be a Client Component now: the roles come from AuthProvider's
// /api/auth/me call in the browser (the session cookie is HttpOnly and the
// Next server never sees the user's identity). AuthProvider only renders its
// children once the user is loaded, so `user` is always populated here.
//
// router.replace (not push) so Back doesn't return to "/" and bounce again.

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';

import { useAuth } from '@/app/component/auth/AuthProvider';
import { NoAccess } from '@/app/component/auth/RouteGuard';
import { landingPath } from '@/lib/utils/route-access.utils';

export default function Home() {
  const { user } = useAuth();
  const router = useRouter();
  const target = landingPath(user.roles);

  useEffect(() => {
    if (target) router.replace(target);
  }, [router, target]);

  // No feature role at all — nowhere to send them, so say so instead of
  // redirecting into a page that would only show "no access".
  if (!target) return <NoAccess />;

  return null;
}
