# Phase 5: Server and phone access

Build the server only, **not the app**.

## API (document in `API.md`)
- Versioned paths (`/v1/`), consistent errors, paged chat history
- Characters, players, stories, lorebooks, images, chats, memories, side notes, ratings and all controls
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
