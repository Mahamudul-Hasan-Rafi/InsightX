// web/lib/utils/error.utils.ts
//
// PURPOSE:
//   Turn whatever an error arrives as — an Error, an ApiError, a socket/SSE
//   payload string — into ONE readable sentence for the UI.
//
// WHY:
//   OpenRouter errors used to reach the screen as the OpenAI SDK's raw dump:
//     Error code: 403 - {'error': {'message': 'Key limit exceeded (total
//     limit). Manage it using https://openrouter.ai/…/keys/<hash> …', …}}
//   — a Python dict repr with an account URL and key hash that overflowed
//   every box it was put in. The backend now sends a clean sentence
//   (api/app/core/error_messages.py). This file MIRRORS that parser as a
//   safety net for:
//     • chat errors persisted before the backend fix (they reload from the DB),
//     • REST paths that still interpolate `{exc}` into an HTTPException detail.
//   Keep the status leads below in step with the Python module.
//
//   Anything that is NOT a provider dump is returned unchanged (trimmed) —
//   a database or validation message is already the message.

/** "Error code: 403 - {...}" — the OpenAI SDK's str() of an API error. */
const SDK_ERROR_RE = /Error code:\s*(\d{3})\s*-/;

/** First 'message': '...' value inside a Python dict repr (either quote style). */
const MESSAGE_FIELD_RE = /['"]message['"]\s*:\s*(['"])((?:\\.|(?!\1)[\s\S])*)\1/;

/** Last resort for a dump cut off INSIDE the message string: take what is there. */
const MESSAGE_OPEN_RE = /['"]message['"]\s*:\s*['"]([^'"]+)/;

const URL_RE = /https?:\/\/\S+/gi;
const MAX_CHARS = 400;

const STATUS_LEADS: Record<number, string> = {
  400: "The AI model provider rejected the request.",
  401: "The AI model provider rejected the configured API key.",
  402: "The AI model provider account has run out of credits.",
  403: "The AI model provider refused the request.",
  404: "The configured AI model was not found at the provider.",
  408: "The AI model provider timed out.",
  413: "The request was too large for the AI model.",
  429: "The AI model provider is rate-limiting requests. Please try again shortly.",
};
const SERVER_ERROR_LEAD = "The AI model provider is temporarily unavailable. Please try again shortly.";
const GENERIC_LEAD = "The AI model provider returned an error.";
// Only an admin changing the model configuration fixes these — retrying won't.
const ADMIN_FIXABLE = new Set([401, 402, 403, 404]);
const ADMIN_HINT = "Ask an administrator to check the model configuration in Settings.";

/**
 * Drop every sentence carrying a URL (that's where account links and key
 * hashes live) and collapse whitespace. If every sentence had one, keep the
 * text with the URLs cut out rather than return nothing.
 */
function cleanProviderMessage(msg: string): string {
  // Undo the repr's escaping of quotes (\' and \").
  const text = msg.replace(/\\(['"])/g, "$1").split(/\s+/).join(" ").trim();
  const kept = text
    .split(/(?<=[.!?])\s+/)
    .filter((s) => !new RegExp(URL_RE.source, "i").test(s));
  return kept.join(" ").trim() || text.replace(URL_RE, "").split(/\s+/).join(" ").trim();
}

function truncate(text: string): string {
  return text.length <= MAX_CHARS ? text : `${text.slice(0, MAX_CHARS - 1).trimEnd()}…`;
}

/** Composed sentence when `text` embeds an SDK error dump, else null. */
function fromProviderDump(text: string): string | null {
  const match = SDK_ERROR_RE.exec(text);
  if (!match) return null;
  const status = Number(match[1]);
  // A dump cut short by a column limit may lack its closing brace or even
  // the message's closing quote — search what follows "Error code:" as-is.
  const dump = text.slice(match.index);
  const providerMsg =
    MESSAGE_FIELD_RE.exec(dump)?.[2] ?? MESSAGE_OPEN_RE.exec(dump)?.[1];

  const lead = status >= 500 ? SERVER_ERROR_LEAD : STATUS_LEADS[status] ?? GENERIC_LEAD;
  const parts = [lead];
  const detail = providerMsg ? cleanProviderMessage(providerMsg) : "";
  if (detail) parts.push(/[.!?]$/.test(detail) ? detail : `${detail}.`);
  if (ADMIN_FIXABLE.has(status)) parts.push(ADMIN_HINT);
  return truncate(parts.join(" "));
}

/**
 * One readable message for any error value. Never returns "".
 *
 * Use it wherever an error's text is about to be rendered or toasted.
 */
export function toErrorMessage(error: unknown, fallback = "Something went wrong."): string {
  let text: string;
  if (typeof error === "string") text = error;
  else if (error instanceof Error) text = error.message;
  else if (error && typeof error === "object" && "message" in error) {
    text = String((error as { message: unknown }).message ?? "");
  } else text = "";

  if (!text.trim()) return fallback;
  return fromProviderDump(text) ?? text.trim();
}
