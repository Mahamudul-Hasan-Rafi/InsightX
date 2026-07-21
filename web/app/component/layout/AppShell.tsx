"use client";

import { Suspense, useState } from "react";
import Sidebar from "./Sidebar";
import Topbar from "./Topbar";
import {
  SettingsModal,
  NotificationsDrawer,
  ProfileDrawer,
  ArtifactsDrawer,
} from "@/app/component/modal/Modals";

type ModalType = "settings" | "notifications" | "profile" | "artifacts" | null;

export default function AppShell({ children }: { children: React.ReactNode }) {
  const [modal, setModal] = useState<ModalType>(null);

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
