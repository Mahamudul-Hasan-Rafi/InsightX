// M7 — Notifications & Alerts (Feature 107131).
//
// Shared polling cadence for the notification bell badge and the drawer's
// feed, so the two can never drift apart.
//
// WHY POLLING RATHER THAN A SOCKET PUSH
// ─────────────────────────────────────
// Story 116898's acceptance criteria specify the drawer is "wired to
// GET /api/v1/notifications/ via SWR", and this is the first polling code in
// the app — nothing else in web/ sets refreshInterval.
//
// A Socket.IO push was the obvious alternative (the chat already has a live
// socket), but it doesn't fit: that socket is established by the insight
// chat page, is keyed per-sid with no per-user or per-tenant rooms, and the
// notification bell lives in the global AppShell on every page. Delivering a
// broadcast security_alert to "every admin's browser" would mean adding room
// management and a way for arbitrary services to reach the server instance —
// which today only app/main.py holds, and which nothing can import without a
// circular dependency. That is a much larger change than this feature needs.
//
// 45s keeps the badge comfortably inside M7's feature-level "alerts trigger
// within 2 minutes of threshold breach" criterion while staying cheap: the
// badge endpoint is a single indexed COUNT (see the unread-count route's
// docstring for why it is separate from the list endpoint).
//
// SWR dedupes by key, so the badge and an open drawer sharing this interval
// is one request per cycle, not two.
export const NOTIFICATION_POLL_MS = 45_000;
