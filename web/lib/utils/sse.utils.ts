// web/lib/utils/sse.utils.ts
//
// PURPOSE:
//   Consume a POST endpoint that streams Server-Sent Events. Native
//   EventSource can't be used here because it only supports GET with no
//   request body — these endpoints need a JSON body (e.g. which table to
//   generate annotations for), so we read the stream manually via
//   fetch() + ReadableStream instead.
//
// Goes through authFetch so the same HttpOnly-cookie auth used by every
// other request applies here too.

import { authFetch } from "@/lib/utils/auth-fetch.utils";
import { toErrorMessage } from "@/lib/utils/error.utils";

/** Parses one "event: X\ndata: Y" SSE block into its two parts. */
function parseEventBlock(block: string): { event: string; data: string } | null {
  let event = "message";
  const dataLines: string[] = [];

  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  }
  if (dataLines.length === 0) return null;
  return { event, data: dataLines.join("\n") };
}

/**
 * POSTs `body` to `url` and invokes `onEvent(eventName, parsedData)` for each
 * SSE event received. Resolves once the stream ends (whether via a "done"/
 * "error" event or the connection simply closing).
 */
export async function postEventStream<TBody>(
  url: string,
  body: TBody,
  onEvent: (event: string, data: any) => void, // eslint-disable-line @typescript-eslint/no-explicit-any
): Promise<void> {
  const res = await authFetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
  });

  if (!res.ok || !res.body) {
    let detail = `Request failed (HTTP ${res.status})`;
    try {
      const parsed = await res.json();
      detail = parsed?.detail ?? detail;
    } catch {
      /* body wasn't JSON — keep the generic message */
    }
    throw new Error(toErrorMessage(detail));
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? ""; // last chunk may be incomplete — keep it for next read

    for (const block of blocks) {
      const parsed = parseEventBlock(block);
      if (!parsed) continue;
      try {
        onEvent(parsed.event, JSON.parse(parsed.data));
      } catch {
        onEvent(parsed.event, parsed.data);
      }
    }
  }
}
