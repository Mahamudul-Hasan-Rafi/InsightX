"use client";

import { useEffect, useState } from "react";

/**
 * Tracks the currently-active chat conversation id, published to
 * sessionStorage by web/app/insight/page.tsx (key
 * "insightx.activeConversationId") on every conversation change. Chrome
 * components that live outside the /insight component tree — the Topbar's
 * "Shared files" button, the ArtifactsDrawer it opens — read it through this
 * hook rather than duplicating the sessionStorage + custom-event plumbing.
 *
 * sessionStorage writes don't fire the 'storage' event on the same tab, so
 * insight/page.tsx also dispatches a custom "insightx:activeConversationChange"
 * event on every write; this hook listens for that to pick up a chat
 * switch even while already mounted.
 *
 * Returns null before any chat has ever been selected, or once the user
 * navigates away from /insight (insight/page.tsx clears the key on unmount).
 */
export function useActiveConversationId(): string | null {
  const [conversationId, setConversationId] = useState<string | null>(() => {
    if (typeof window === "undefined") return null;
    try {
      return window.sessionStorage.getItem("insightx.activeConversationId");
    } catch {
      return null;
    }
  });

  useEffect(() => {
    if (typeof window === "undefined") return;
    const handler = () => {
      try {
        setConversationId(
          window.sessionStorage.getItem("insightx.activeConversationId"),
        );
      } catch {
        setConversationId(null);
      }
    };
    window.addEventListener("insightx:activeConversationChange", handler);
    return () =>
      window.removeEventListener("insightx:activeConversationChange", handler);
  }, []);

  return conversationId;
}
