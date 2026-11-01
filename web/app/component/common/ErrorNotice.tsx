import React from "react";
import { toErrorMessage } from "@/lib/utils/error.utils";

/**
 * App-wide inline error block.
 *
 * Two jobs, both of which used to be re-solved (or missed) per page:
 *  1. Show ONLY the readable message — `toErrorMessage` strips raw provider
 *     dumps ("Error code: 403 - {...}") down to one sentence, so the URL and
 *     key hash an LLM provider puts in its error never reach the screen.
 *  2. Never overflow — `.error-notice` wraps long tokens (`overflow-wrap:
 *     anywhere`), fills the width it is given and shrinks inside flex rows,
 *     so it reads the same on a phone as on a desktop.
 *
 * `action` renders on the right (e.g. a Retry button) and drops below the
 * message on narrow screens via the class's flex-wrap.
 */
export default function ErrorNotice({
  error,
  fallback,
  action,
  className = "",
  style,
}: {
  /** An Error, an ApiError, a socket/SSE message string — anything. */
  error: unknown;
  /** Shown when `error` carries no text. */
  fallback?: string;
  action?: React.ReactNode;
  className?: string;
  style?: React.CSSProperties;
}) {
  return (
    <div className={`error-notice ${className}`.trim()} style={style} role="alert">
      <span className="error-notice-icon" aria-hidden="true">⚠</span>
      <span className="error-notice-text">{toErrorMessage(error, fallback)}</span>
      {action && <span className="error-notice-action">{action}</span>}
    </div>
  );
}
