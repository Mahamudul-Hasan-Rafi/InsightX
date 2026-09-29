"use client";

import { Suspense, useEffect, useState } from "react";
import { usePathname } from "next/navigation";

import Sidebar from "./Sidebar";
import Topbar from "./Topbar";
import {
  SettingsModal,
  NotificationsDrawer,
  ProfileDrawer,
  ArtifactsDrawer,
} from "@/app/component/modal/Modals";
import { isPublicPath } from "@/lib/utils/public-paths";
import RouteGuard from "@/app/component/auth/RouteGuard";

type ModalType = "settings" | "notifications" | "profile" | "artifacts" | null;

/**
 * AppShell wraps every route with the authenticated chrome: Sidebar + Topbar
 * plus the four global drawers/modals opened from them.
 *
 * PUBLIC-PATH BYPASS
 * ──────────────────
 * M6 — Export Insight (Feature 107130, Stories 115259 + 115260): the
 * /share/{token} and /embed/{token} routes must render for viewers with no
 * InsightX account, and even a logged-in viewer shouldn't see the platform
 * chrome around what is meant to be an isolated shared view.
 *
 * When `usePathname()` matches a prefix in PUBLIC_PATH_PREFIXES
 * (lib/utils/public-paths.ts), this component skips the Sidebar/Topbar/modal
 * scaffold entirely and just yields the children. AuthProvider applies the
 * same check independently — both files import from that one constant, so
 * there is exactly one place to edit when a new public route is added.
 */
export default function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [modal, setModal] = useState<ModalType>(null);

  // RESPONSIVE NAV
  // ──────────────
  // Below 768px the sidebar is an off-canvas drawer (see the ≤768px block in
  // design.css) rather than a permanent column. This state drives it.
  //
  // It is deliberately NOT gated on a JS width check: the breakpoint lives in
  // CSS alone, so there is one source of truth and no hydration mismatch from
  // measuring the window during SSR. Above 768px `.sidebar` ignores `.open`
  // entirely and `.nav-toggle` is display:none, so this state simply has no
  // effect there.
  const [navOpen, setNavOpen] = useState(false);

  // Close the drawer whenever the route changes — tapping a nav item should
  // navigate AND dismiss, otherwise the drawer stays parked over the page the
  // user just asked for.
  //
  // Done as a render-phase adjustment rather than an effect. This is React's
  // documented "adjusting state when a prop changes" pattern: React re-renders
  // immediately, before painting, so the drawer is never briefly visible over
  // the new route. An effect would run after paint (one visible frame late)
  // and is flagged by react-hooks/set-state-in-effect as a cascading render.
  //
  // Covers programmatic navigation too (e.g. Sidebar's "New" chat button calls
  // router.push), which a click handler on the nav items alone would miss.
  const [lastPath, setLastPath] = useState(pathname);
  if (pathname !== lastPath) {
    setLastPath(pathname);
    setNavOpen(false);
  }

  // Escape closes the drawer, matching how every other overlay in the app
  // behaves and giving keyboard users a way out that isn't the scrim.
  useEffect(() => {
    if (!navOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setNavOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navOpen]);

  // Public pages get NO chrome — no sidebar, no topbar, no drawers to open.
  // Story 115260 is explicit that the embed should render "at any container
  // size" with no chrome; the share page follows the same shape for
  // consistency (and to keep the shared view free of navigation that would
  // just link to routes the viewer can't reach).
  if (isPublicPath(pathname)) {
    return <>{children}</>;
  }

  return (
    <div className="ix">
      {/* Sidebar reads the ?chat= query param (useSearchParams), which Next.js
          requires to be wrapped in Suspense — otherwise every page using this
          root-level shell would be de-opted to fully dynamic rendering. */}
      <Suspense fallback={<aside className="sidebar" />}>
        <Sidebar
          // Opening a modal from inside the drawer must also DISMISS the
          // drawer. The off-canvas sidebar sits at z-index 90 (above its own
          // scrim at 89) while modals/drawers are at 80, so Settings or
          // Notifications launched from the sidebar footer would otherwise
          // render underneath the still-open nav panel on mobile.
          onOpenModal={(m) => {
            setModal(m);
            setNavOpen(false);
          }}
          open={navOpen}
          onClose={() => setNavOpen(false)}
        />
      </Suspense>

      {/* Scrim is only rendered while the drawer is open, and is display:none
          above 768px — so it can never sit invisibly over the desktop layout
          swallowing clicks if the state is left true on a viewport resize. */}
      {navOpen && (
        <div
          className="sidebar-scrim"
          onClick={() => setNavOpen(false)}
          aria-hidden="true"
        />
      )}

      <div className="ix-main">
        {/* Topbar has its own "Shared files" button (topbar-shared-btn) that
            calls onOpenModal — must receive the same setter Sidebar does,
            or clicking it throws "onOpenModal is not a function". */}
        <Topbar
          onOpenModal={setModal}
          onToggleNav={() => setNavOpen((o) => !o)}
          navOpen={navOpen}
        />
        {/* RouteGuard replaces a feature page the user lacks the
            feat:{feature}:view role for with a "no access" panel — so typing
            a URL can't open a page the sidebar hides. */}
        <main className="ix-page">
          <RouteGuard>{children}</RouteGuard>
        </main>
      </div>

      {modal === "settings" && <SettingsModal onClose={() => setModal(null)} />}
      {modal === "notifications" && (
        <NotificationsDrawer onClose={() => setModal(null)} />
      )}
      {modal === "profile" && <ProfileDrawer onClose={() => setModal(null)} />}
      {modal === "artifacts" && (
        <ArtifactsDrawer onClose={() => setModal(null)} />
      )}
    </div>
  );
}
