"use client";

import { Suspense, useState } from "react";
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
        <Sidebar onOpenModal={setModal} />
      </Suspense>
      <div className="ix-main">
        {/* Topbar has its own "Shared files" button (topbar-shared-btn) that
            calls onOpenModal — must receive the same setter Sidebar does,
            or clicking it throws "onOpenModal is not a function". */}
        <Topbar onOpenModal={setModal} />
        <main className="ix-page">{children}</main>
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
