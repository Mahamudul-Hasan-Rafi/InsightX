"use client";

import { useEffect, useId, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import Icon from "@/app/component/common/Icon";

export interface ConfirmModalProps {
  /** Short imperative phrase — "Delete conversation", not "Are you sure?" */
  title: string;
  /** What actually happens, and whether it can be undone. */
  message: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  /** `danger` for anything destructive or irreversible. Drives the accent
   *  colour, the icon, AND which button gets initial focus. */
  variant?: "danger" | "primary";
  onConfirm: () => void;
  onCancel: () => void;
}

/** Everything focusable inside the dialog, in DOM order. */
const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])';

/**
 * The app's one confirmation dialog. Replaces `window.confirm`, which blocks
 * the main thread, can't be styled or themed, is suppressible by the browser,
 * and reads as a browser error rather than as part of the product.
 *
 * Rendered declaratively, like every other modal in this app: hold the thing
 * awaiting confirmation in state, render this while that state is set, and do
 * the work in onConfirm.
 *
 *     const [pendingDelete, setPendingDelete] = useState<Term | null>(null);
 *     …
 *     {pendingDelete && (
 *       <ConfirmModal
 *         title="Delete glossary term"
 *         message={<>…</>}
 *         confirmLabel="Delete"
 *         onConfirm={() => doDelete(pendingDelete)}
 *         onCancel={() => setPendingDelete(null)}
 *       />
 *     )}
 *
 * It portals to document.body, so where it sits in the tree doesn't affect
 * where it paints — safe to render inside another modal, a drawer, or the
 * sidebar (which is `visibility: hidden` when the mobile drawer is closed).
 */
export default function ConfirmModal({
  title,
  message,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  variant = "danger",
  onConfirm,
  onCancel,
}: ConfirmModalProps) {
  const titleId = useId();
  const messageId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);

  // Escape cancels — the same exit every other overlay in this app offers
  // (AppShell's nav drawer, DownloadOrSharePopup, GlossaryMentionPicker).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onCancel();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);

  // Move focus INTO the dialog on open and hand it back on close — without
  // this, a keyboard user's focus stays on the row button behind the overlay.
  //
  // A destructive dialog focuses Cancel, not Confirm: the whole point of the
  // prompt is that the action is hard to undo, and a stray Enter keypress
  // (very likely — the user just pressed Enter or Space to get here) must not
  // be what deletes their data. Non-destructive dialogs focus Confirm, where
  // Enter-to-proceed is the helpful default.
  useEffect(() => {
    const previouslyFocused = document.activeElement as HTMLElement | null;
    const initial = variant === "danger" ? cancelRef.current : confirmRef.current;
    initial?.focus();
    return () => previouslyFocused?.focus?.();
  }, [variant]);

  // Focus trap. Tab out of the last control wraps to the first and vice
  // versa, so focus can't wander onto the page behind an active modal.
  function handleKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    if (e.key !== "Tab" || !dialogRef.current) return;
    const items = Array.from(
      dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE),
    );
    if (items.length === 0) return;

    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;

    if (e.shiftKey && active === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && active === last) {
      e.preventDefault();
      first.focus();
    }
  }

  // No portal target during SSR. The dialog is only ever rendered in response
  // to a user action, so it is never part of the hydrated markup and this
  // can't produce a mismatch.
  if (typeof document === "undefined") return null;

  return createPortal(
    <div
      className="overlay confirm-overlay"
      // stopPropagation matters even though this is a portal: React bubbles
      // events through the REACT tree, not the DOM one. This dialog is often
      // rendered inside another modal whose own .overlay has
      // `onClick={onClose}` (ShareModal, SettingsModal) — without this, a
      // backdrop click that cancels the confirmation would also dismiss the
      // modal underneath it.
      onClick={(e) => {
        e.stopPropagation();
        onCancel();
      }}
    >
      <div
        ref={dialogRef}
        className="modal confirm-modal"
        // alertdialog, not dialog: this interrupts the user to ask for a
        // decision, which is exactly what the role is for.
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={messageId}
        onClick={(e) => e.stopPropagation()}
        onKeyDown={handleKeyDown}
      >
        <div className="modal-body confirm-body">
          <div className={"confirm-icon confirm-icon-" + variant} aria-hidden>
            <Icon name={variant === "danger" ? "alert" : "info"} size={20} />
          </div>
          <div className="confirm-copy">
            <h2 id={titleId}>{title}</h2>
            <div id={messageId} className="confirm-message">
              {message}
            </div>
          </div>
        </div>
        <div className="modal-foot">
          <button
            ref={cancelRef}
            type="button"
            className="btn btn-ghost"
            onClick={onCancel}
          >
            {cancelLabel}
          </button>
          <button
            ref={confirmRef}
            type="button"
            className={"btn btn-" + variant}
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
