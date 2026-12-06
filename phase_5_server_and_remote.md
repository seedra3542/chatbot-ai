# Phase 5: Server and phone access

Build the server only, **not the app**.

## API (document in `API.md`)
Read `reference/OOC_REFERENCE.md`. The phone app (Phase 9) is built only from this API.
- Versioned paths (`/v1/`), consistent errors, paged lists and chat history
- **Titles:** characters, stories, personas and lorebooks: create, read, edit, duplicate, archive, restore, delete, import and export, with tags, drafts and starting scenarios
- **Pictures:** upload and fetch avatars, covers and expressions, with thumbnails
- **Library:** recently played, my titles, search by name, description and tags, recent searches, favorites, drafts
- **History:** chats with title, cover, last message preview and time, and continue or start a new chat from a title
- **Chats:** messages, streaming replies, every message action from Phase 4, status line and info card data, speaker images
- **Settings:** per chat and defaults for new chats, my slash commands, user notes, memories, side notes, ratings, and the `innocence` toggle (never the 18+ flag, which only the PC can set)
- Status endpoint: loading, ready, busy, error
- Streaming replies with event IDs, so a dropped phone can resume
- If the phone disconnects, finish and save the reply
- Use `client_message_id` so a message sent twice is only handled once
- Queue requests: one reply generates at a time

## Security
- The Mimir server and llama-server listen on localhost only
- Reach the server through **Tailscale Serve** (private, HTTPS). **Never use Tailscale Funnel or open router ports**
- Require a long random token, and let me change it
- Images: PNG, JPG or WebP only, size limit, checked, re-encoded with metadata removed, resized with thumbnails
- Do not write chat text to logs
- No telemetry

## Running it
- One-click start and stop, optional start with my OS
- Restart llama-server if it crashes
- Optionally unload the model when idle. Say how long reloading takes
- My PC can't answer while asleep: explain the power settings, and ask before changing them

## Done when
From my phone on mobile data, a test request streams a reply. Give me step-by-step setup instructions.
