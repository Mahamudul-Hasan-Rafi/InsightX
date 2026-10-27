"use client";

/**
 * component/modal/Modal.tsx
 * ─────────────────────────
 * The shared modal shell: portal, scroll lock, Escape, focus handling and a
 * safe backdrop. Every NEW modal should be built on <Modal>; existing modals
 * with their own markup can get the same guarantees from <ModalPortal>.
 *
 * WHY THIS EXISTS — three bugs it makes impossible
 *
 *   1. "The modal only appears in one part of the page." `.page-inner` carries
 *      the `fade-up` entrance animation with fill-mode `both`, so it KEEPS
 *      `transform: translateY(0)` after the animation ends. A transformed
 *      element is the containing block for `position: fixed` descendants, so
 *      an `.overlay` rendered inside the page was positioned against the page
 *      box, not the viewport — scroll down and the modal sat somewhere above,
 *      half visible. Portalling to document.body takes the overlay out of every
 *      transformed ancestor.
 *
 *   2. "The modal gets stuck." `.modal` caps its height and hides overflow; a
 *      tall form pushed the footer (Save / Cancel) out of reach. The body here
 *      is the only scroll region and the header/footer never scroll (see the
 *      `.modal-body` flex fix in design.css), so the buttons stay reachable at
 *      any window height.
 *
 *   3. Losing work by accident. Dragging a text selection out of a textarea
 *      and releasing over the scrim used to count as a backdrop click and
 *      closed the dialog. Here a backdrop close needs BOTH the press and the
 *      release on the scrim, and a `dirty` form asks before discarding.
 *
 * USAGE
 *     <Modal title="New rule" icon="doc" size="lg" onClose={close}
 *            busy={saving} dirty={changed}
 *            footer={<><button …>Cancel</button><button …>Save</button></>}>
 *       …fields…
 *     </Modal>
 */

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

import Icon from "@/app/component/common/Icon";
import ConfirmModal from "@/app/component/modal/ConfirmModal";

/** Everything focusable inside the dialog, in DOM order. */
const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

// ── Body scroll lock (reference-counted) ────────────────────────────────────
// Counted rather than boolean so a modal opened on top of another (a nested
// editor, or a ConfirmModal-backed flow) cannot unlock the page when the
// inner one closes while the outer one is still open.
let lockCount = 0;
let savedOverflow = "";
let savedPaddingRight = "";

function lockScroll() {
  if (lockCount === 0) {
    const body = document.body;
    savedOverflow = body.style.overflow;
    savedPaddingRight = body.style.paddingRight;
    // Compensate for the scrollbar disappearing, so the page behind does not
    // jump sideways when the modal opens.
    const scrollbar = window.innerWidth - document.documentElement.clientWidth;
    if (scrollbar > 0) body.style.paddingRight = `${scrollbar}px`;
    body.style.overflow = "hidden";
  }
  lockCount += 1;
}

function unlockScroll() {
  lockCount = Math.max(0, lockCount - 1);
  if (lockCount === 0) {
    document.body.style.overflow = savedOverflow;
    document.body.style.paddingRight = savedPaddingRight;
  }
}

/** True while a ConfirmModal is on screen — it owns Escape and focus then. */
function confirmOpen(): boolean {
  return !!document.querySelector(".confirm-overlay");
}

/**
 * Portal + scroll lock + Escape, with no markup of its own. For existing
 * modals (ConnectionModal, ShareModal) that already render `.overlay` /
 * `.modal` themselves: wrapping them is the smallest change that fixes the
 * containing-block bug without rewriting their forms.
 */
export function ModalPortal({ children, onEscape }: { children: ReactNode; onEscape?: () => void }) {
  useEffect(() => {
    lockScroll();
    return unlockScroll;
  }, []);

  useEffect(() => {
    if (!onEscape) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !confirmOpen()) onEscape();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onEscape]);

  // Only ever rendered after a user action, so never part of hydrated markup.
  if (typeof document === "undefined") return null;
  return createPortal(children, document.body);
}

export interface ModalProps {
  title: ReactNode;
  /** Icon name from component/common/Icon, shown before the title. */
  icon?: string;
  /** One muted line under the title — context such as the schema or row. */
  subtitle?: ReactNode;
  /** md 560px · lg 780px · xl 960px (all shrink to the viewport). */
  size?: "md" | "lg" | "xl";
  /** Always-visible footer, typically Cancel + the primary action. */
  footer?: ReactNode;
  children: ReactNode;
  onClose: () => void;
  /** While true (e.g. saving), Escape, the backdrop and ✕ do nothing. */
  busy?: boolean;
  /** When true, closing asks "Discard changes?" first. */
  dirty?: boolean;
}

export default function Modal({
  title,
  icon,
  subtitle,
  size = "md",
  footer,
  children,
  onClose,
  busy = false,
  dirty = false,
}: ModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  // Where the current pointer press started — see bug 3 in the header.
  const pressedOnScrim = useRef(false);
  const [askDiscard, setAskDiscard] = useState(false);

  // Latest values for the window-level Escape listener, which is installed
  // once; reading refs avoids re-binding it on every keystroke in the form.
  const stateRef = useRef({ busy, dirty, onClose });
  useEffect(() => {
    stateRef.current = { busy, dirty, onClose };
  }, [busy, dirty, onClose]);

  /** Close, unless saving; ask first when there are unsaved changes. */
  function requestClose() {
    const { busy: b, dirty: d, onClose: close } = stateRef.current;
    if (b) return;
    if (d) {
      setAskDiscard(true);
      return;
    }
    close();
  }

  useEffect(() => {
    lockScroll();
    return unlockScroll;
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // A ConfirmModal on top handles its own Escape; closing this one too
      // would discard the very form the confirmation is about.
      if (e.key === "Escape" && !confirmOpen()) requestClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // requestClose reads stateRef, so this once-installed listener never goes stale.
  }, []);

  // Focus the first field on open (or the dialog itself) and hand focus back
  // to whatever opened the modal when it closes.
  useEffect(() => {
    const previouslyFocused = document.activeElement as HTMLElement | null;
    const dialog = dialogRef.current;
    const first =
      dialog?.querySelector<HTMLElement>("[data-autofocus]") ??
      dialog?.querySelector<HTMLElement>(".modal-body " + FOCUSABLE);
    (first ?? dialog)?.focus();
    return () => previouslyFocused?.focus?.();
  }, []);

  // Focus trap: Tab wraps inside the dialog so focus cannot wander behind it.
  function handleKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    const dialog = dialogRef.current;
    // Events from a portalled child (a ConfirmModal) bubble through the React
    // tree into here — they are not ours to trap.
    if (!dialog || !dialog.contains(e.target as Node)) return;
    if (e.key !== "Tab") return;
    const items = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
      (el) => el.offsetParent !== null,
    );
    if (items.length === 0) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  if (typeof document === "undefined") return null;

  return createPortal(
    <div
      className="overlay"
      // target === currentTarget: only presses that start AND end on the scrim
      // itself count. Events bubbling up from the dialog or from a nested
      // portal (ConfirmModal) have a different target and are ignored.
      onMouseDown={(e) => {
        pressedOnScrim.current = e.target === e.currentTarget;
      }}
      onMouseUp={(e) => {
        if (pressedOnScrim.current && e.target === e.currentTarget) requestClose();
        pressedOnScrim.current = false;
      }}
    >
      <div
        ref={dialogRef}
        className={`modal modal-${size}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        onKeyDown={handleKeyDown}
      >
        <div className="modal-head">
          {icon && (
            <span className="modal-icon" aria-hidden>
              <Icon name={icon} size={17} />
            </span>
          )}
          <div style={{ minWidth: 0 }}>
            <h2 id={titleId}>{title}</h2>
            {subtitle && <div className="modal-sub">{subtitle}</div>}
          </div>
          <button
            type="button"
            className="icon-btn x"
            onClick={requestClose}
            disabled={busy}
            aria-label="Close"
          >
            <Icon name="x" />
          </button>
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-foot">{footer}</div>}
      </div>

      {askDiscard && (
        <ConfirmModal
          title="Discard changes?"
          message="Your edits in this dialog have not been saved."
          confirmLabel="Discard"
          cancelLabel="Keep editing"
          onConfirm={() => {
            setAskDiscard(false);
            stateRef.current.onClose();
          }}
          onCancel={() => setAskDiscard(false)}
        />
      )}
    </div>,
    document.body,
  );
}
