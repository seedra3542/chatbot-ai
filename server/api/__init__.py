"""Mimir HTTP API (Phase 5, API.md). Standard library http.server, 127.0.0.1 only, reached from the phone through
Tailscale Serve.

  app.py            Api object, dispatcher, build_app(), make_server()                       (CORE)
  http.py           errors, Request/Response, Router, SSE writer, paging, times              (CORE)
  auth.py           token in .env, Bearer check, signed picture URLs                         (CORE)
  admin.py          python -m server.api.admin token --show|--rotate                         (CORE)
  routes_core.py    /v1/ping, /v1/status, /test                                              (CORE)
  sessions.py       one PersistentSession per chat, behind a per-chat lock                   (STREAM)
  stream.py         reply queue, worker, SSE events, resume, client_message_id, stop         (STREAM)
  routes_library.py titles, pictures, library lists, search, favorites                       (LIBRARY)
  routes_chats.py   history, chats, messages and actions, panel, settings, notes, memories   (CHATS)
  run.py            entry point: llama-server supervisor, crash restart, idle unload         (OPS)
  static/test.html  TEMPORARY test chat page (Phase 9 replaces it)                           (OPS)
"""
