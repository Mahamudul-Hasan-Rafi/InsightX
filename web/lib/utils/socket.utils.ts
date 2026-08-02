// web/lib/utils/socket.utils.ts
//
// PURPOSE:
//   Singleton Socket.IO client connection, used for realtime chat messaging
//   (see api/app/modules/chat/socket_handlers.py). Everything else in this
//   app (conversation CRUD, datasources, annotations, NL-to-SQL) stays plain
//   REST via web/lib/utils/fetch.utils.ts — only live message streaming uses
//   this socket.
//
// TRANSPORT ORDER:
//   `transports: ['websocket', 'polling']` tries a WebSocket connection FIRST
//   (skipping the initial HTTP handshake socket.io-client otherwise defaults
//   to) and only falls back to HTTP long-polling if the WebSocket can't be
//   established at all — e.g. a proxy/firewall blocking the upgrade. This is
//   the reverse of socket.io-client's own default order
//   (['polling', 'websocket']), which always does polling first and upgrades
//   afterward. No other code needs to change: the fallback is still
//   automatic, just with the two transports tried in the opposite order.
//
// AUTH:
//   Tokens live exclusively in HttpOnly cookies (BFF flow) — there is no
//   token accessible to JavaScript to pass in the handshake payload.
//   `withCredentials: true` makes the underlying XHR/WebSocket handshake
//   carry those cookies, mirroring `credentials: 'include'` in authFetch.

import { io, type Socket } from 'socket.io-client';
import { socketURL } from '@/config/url.config';

let socket: Socket | null = null;

/** Returns the shared Socket.IO client, connecting lazily on first use. */
export function getSocket(): Socket {
  if (!socket) {
    socket = io(socketURL, {
      withCredentials: true,
      autoConnect: true,
      transports: ['websocket', 'polling'], // try WebSocket first, fall back to polling
    });
  }
  return socket;
}

/** Disconnects and clears the shared socket — call on logout. */
export function closeSocket(): void {
  socket?.disconnect();
  socket = null;
}
