# Mimir API (version 1)

Written in Phase 5. The phone app (Phase 9) is built only from this document. The temporary `/test` page uses only
these endpoints too.

## Basics

- **Where it runs.** The API server listens on `127.0.0.1:8780` on the PC (`config.toml` `[api] port`), never on
  another address. The phone reaches it through **Tailscale Serve** (private HTTPS inside your tailnet), for example
  `https://<pc-name>.<tailnet>.ts.net/`. Tailscale Funnel is never used and no router port is opened.
- **Start it:** `.venv/Scripts/python -m server.api.run` (or the start script in `scripts/`). It starts llama-server
  too.
- **Paths** start with `/v1/`. A later incompatible change gets `/v2/`.
- **JSON** in and out, UTF-8. Request bodies are JSON objects with `Content-Type: application/json` (at most 1 MB),
  except picture uploads and imports, which send the raw file (see below). Every body needs a `Content-Length`
  header (no chunked uploads).
- **Unknown fields** in a request body are refused (`400 unknown_field`), so a typo never goes unnoticed.
- **Times** are ISO 8601 strings with the PC's UTC offset, for example `"2026-12-07T10:15:00+01:00"`.
- **IDs.** Chats, messages, memories, notes and recent searches have whole-number ids. Titles have string ids:
  `sty_…` (story), `chr_…` (character), `ply_…` (persona), `lor_…` (lore entry). Pictures are named
  `img_<12 hex>.png`.
- **The standard library HTTP server** (`http.server`) is used to keep dependencies down. Python's documentation says
  it is not meant for production; it is safe enough here because it only listens on this PC, every request needs the
  token, and Tailscale provides the encryption.
- **Never in the API:** the 18+ flag (`adult_confirmed`, `adult_confirmed_at`) and the content level. They cannot be
  read, shown or set through any endpoint. Only `innocence` can be changed. The 18+ flag is set only on the PC with
  `python -m server.library.admin adult --confirm`.
- **Logs** (`userdata/logs/api.log`) hold only the time, method, route pattern, status and duration. Never chat text,
  request bodies, query strings (search words) or the token. No telemetry of any kind.

## Auth

- Every request needs `Authorization: Bearer <token>`, except `GET /v1/ping`, `GET /test` and `GET /test/` (and
  picture links, which are signed instead; see below).
- The token is a long random string (43 characters, 256 bits) stored on the PC in the project's `.env` file as
  `MIMIR_API_TOKEN=...`. `.env` is never committed to git.
- Show it on the PC: `.venv/Scripts/python -m server.api.admin token --show`
- Change it on the PC: `.venv/Scripts/python -m server.api.admin token --rotate`. The old token stops working at
  once (no restart needed). Signed picture links made with the old token stop working too.
- The server creates a token the first time it starts if there is none.
- Wrong or missing token: `401 unauthorized`.
- More than 20 wrong tokens within a minute: requests with a wrong or missing token (or a bad picture link) get
  `429 too_many_attempts` (with a `Retry-After` header) until the minute has passed. The right token and a valid
  picture link always get through, so wrong tokens sent by something else cannot lock out the phone. A missing header
  or an expired picture link does not count towards the limit.
- The `Host` header must be `localhost`, an IP address or a `*.ts.net` name (what Tailscale Serve sends); anything
  else gets `421 wrong_host` (protection against DNS rebinding). `[api] allowed_hosts` (a list, optional) adds more
  names, for example a MagicDNS short name.

### Picture links

`<img src>` cannot send a header, so every picture URL the API returns is a **signed link**:
`/v1/pictures/character/chr_x/img_x.png?size=thumb&exp=<unix time>&sig=<hex>`. It works without the header for at
least 24 hours (`[api] picture_url_hours`; at most twice that). `exp` is rounded to whole 24-hour steps, so the same
picture keeps the same URL for at least 24 hours and the phone's image cache can use it. After that, fetch the item
again for fresh links. A picture endpoint also accepts the normal Bearer header.

## Errors

Every error has the same shape and a matching HTTP status:

```json
{"error": {"code": "chat_busy", "message": "A reply is being written in this chat. Wait for it or stop it first.",
           "details": {"chat_id": 3}}}
```

`message` is plain English and safe to show. `details` is an object (often empty). Codes:

| Status | Code | When |
|---|---|---|
| 400 | `bad_request` | a value is wrong (the message says which) |
| 400 | `bad_json` | the body is not a JSON object |
| 400 | `invalid_field` | a field is missing or has a wrong value (`details.field`) |
| 400 | `unknown_field` | a field the endpoint does not take (`details.fields`) |
| 400 | `bad_cursor` | the paging cursor is not valid |
| 400 | `invalid_setting` | a setting value is not allowed |
| 400 | `invalid_definition` | a title field is not allowed |
| 400 | `unknown_command` | a message starts with `/name` that is not one of your slash commands |
| 401 | `unauthorized` | token missing or wrong; picture link expired |
| 403 | `forbidden_setting` | tried to read or set something only the PC may change (the 18+ flag) |
| 403 | `auto_progress_off` | auto progress is off in the account settings |
| 404 | `not_found`, `chat_not_found`, `stream_not_found` | no such item |
| 405 | `method_not_allowed` | wrong method (`details.allow`) |
| 409 | `chat_busy` | a reply is queued or being written in this chat: another send, and every action that changes the chat (delete, restore, branch, switch, swipe, settings, notes, memories, pin, rate, present, delete chat) |
| 409 | `needs_confirmation` | a delete needs `?confirm=true` (`details.message` is the question to ask; message deletes also have `details.message_id` and `details.scope`) |
| 409 | `in_use` | a title is used by chats or stories (`details.chats`, `details.stories`); archive it instead |
| 409 | `not_playable` | a draft, archived title or missing required fields (the message lists them) |
| 409 | `client_message_id_reused` | the same `client_message_id` was used for a different request |
| 410 | `stream_expired` | the stream finished too long ago to replay; load the messages instead |
| 411 | `length_required` | the body has no `Content-Length` |
| 413 | `payload_too_large` | body over the limit (`details.limit_bytes`) |
| 415 | `unsupported_media_type` | wrong `Content-Type` |
| 421 | `wrong_host` | the `Host` header names another server (see Auth) |
| 422 | `missing_fields` | marking a title ready while fields are missing (`details.missing`) |
| 422 | `bad_image` | the picture was refused (type, size, damaged) |
| 422 | `import_rejected` | the import file was refused; nothing was written |
| 429 | `too_many_attempts` | too many wrong tokens in the last minute (`details.retry_after_s`, `Retry-After` header) |
| 500 | `internal_error` | a bug; the server log has the error type (never the text) |
| 503 | `queue_full` | too many replies waiting (`[api] max_queue`) |
| 503 | `no_token` | the PC has no token yet |

A reply that fails after it was queued has no HTTP error (the request was already answered with `202`): the
stream's `done` event has `"status": "failed"` and `"error": {"code", "message"}`. Its codes are
`model_unavailable` (the model could not be started, or Mimir lost contact with it in the middle of a reply; see
`GET /v1/status`), `generation_failed` (the engine wrote
no line, for example "(Nothing to regenerate.)"; a `notice` event comes first), `internal_error`, or one of the codes
above (for example `chat_not_found` when the chat was deleted while the reply waited).

## Paging

Lists take `?limit=` (default 30, at most 100) and `?cursor=`. They answer:

```json
{"items": [...], "next_cursor": "eyJvIjozMH0"}
```

`next_cursor` is `null` on the last page. Pass it back unchanged as `?cursor=` for the next page. Cursors are opaque;
do not build them. Chat history pages go **backwards in time**: the first page is the newest messages (oldest first
inside the page), and `next_cursor` gives the older ones.

## Shared objects

**PictureRef** (or `null` when there is no picture):
```json
{"name": "img_3f9c1a2b7d4e.png", "thumb": "/v1/pictures/...?size=thumb&exp=..&sig=..",
 "medium": "/v1/pictures/...?size=medium&...", "full": "/v1/pictures/...?size=full&..."}
```
`thumb` is at most 256 px on the longest side, `medium` 768 px, `full` the stored picture (at most 2048 px).

**TitleSummary** (lists):
```json
{"kind": "story", "id": "sty_c3d4", "name": "Namgung Training Hall", "short_name": "", "mode": "story",
 "status": "ready", "archived": false, "tags": ["Martial arts"], "short_description": "...", "missing": [],
 "picture": PictureRef, "favorite": false, "created": "...", "updated": "..."}
```
- `kind`: `story`, `character` or `persona`. `mode` (stories only): `story` or `character`. A **character-mode
  story** is what the home screen's Character tab plays: one AI character plus narration.
- `picture`: a story's cover (a character-mode story without a cover uses its character's avatar); a character's or
  persona's avatar.
- `missing`: required fields still empty (a draft can be saved without them, but not played).

**TitleDetail** (one title): every field of the definition file (`STRUCTURE.md`: `character.json`, `profile.json` or
`story.json`, schema 2) plus:
```json
{"kind": "character", "pictures": {"avatar": PictureRef, "expressions": {"neutral": PictureRef, "happy": null, ...},
 "gallery": [PictureRef], "cover": PictureRef}, "missing": [], "childlike_flags": ["..."],
 "in_use": {"chats": [3], "stories": ["sty_c3d4"]}, "favorite": false}
```
Stories also have `"characters": [TitleSummary]` and `"lore_count"`. `childlike_flags` lists the phrases that make a
card count as under 18 (for review; no setting clears it, only editing the card).

**LoreEntry:** `{"id", "story_id", "title", "keywords", "text", "always_on", "known_by", "enabled", "archived"}`.

**Block** (one line of a reply): `{"type": "direction" | "speech" | "note", "text", "name", "character_id"}`; speech
blocks also have `"speaker_kind": "character" | "extra"` and `"expression": "neutral" | "happy" | "angry" | "sad"`.
Show a direction as narration (`**text**`), speech as `name: "text"` with the speaker's portrait, a note as a short
`(text)` line from Mimir.

**Message:**
```json
{"id": 12, "chat_id": 3, "parent_id": 11, "role": "model", "text": "**Rain...**\nJinyun: \"Again.\"",
 "blocks": [Block], "status": "complete", "created": "...",
 "flags": {"opening": false, "stopped": false, "continued": 0, "auto": false, "edited": false},
 "versions": {"index": 0, "count": 2}, "rating": {"score": 1, "note": ""}, "status_line": "Courtyard | Dawn"}
```
- `role`: `user` (my message), `model` (a reply), `note_user` / `note_reply` (a side-note-only exchange: not part of
  the story; shown after the message it followed, never written as a story event).
- `text`: what I typed (with side notes), or the reply's lines. Copying a message uses `text`.
- `blocks`: the reply's lines (`[]` for my messages).
- `status`: `complete`, `pending` (being written now) or `partial` (the program stopped while writing it).
- `versions`: for replies, which version this is among its siblings (swipe); `null` for other messages.
- `rating`: `null` or thumbs up (`1`) / down (`-1`) with a note.
- `status_line`: for replies, the status line shown with it (the scene before the reply, from the story's status
  fields, e.g. `"Courtyard | Dawn | Rain"`; `""` when the story has none); `null` for other messages. It is the same
  as `GET /v1/chats/{id}/panel?message_id=` `status` of the message before the reply.
- A new chat starts with two messages that both have `flags.opening` true: my placeholder message (`*arrives*`) and
  the starting scenario's opening reply. The app may hide the placeholder.
- A message in the trash is not part of the history: `GET` or an action on it answers `400 bad_request` ("is in the
  trash"). A message of another chat, or one that does not exist, is `404`.

**ChatSummary** (history):
```json
{"id": 3, "title": "Namgung Training Hall", "story_id": "sty_c3d4", "mode": "story", "persona_id": "ply_hyun0001",
 "cover": PictureRef, "last_message": {"id": 40, "role": "model", "preview": "Jinyun: \"Again.\" ...", "at": "..."},
 "status_line": "Day 3 | rain | Courtyard", "playable": true, "created": "...", "updated": "...",
 "stream": null}
```
`preview` is at most 120 characters of plain text. `playable` is false when the story, a character or the persona can
no longer be loaded or has missing required fields. `stream` is this chat's queued or running reply
(`{"stream_id", "status", "position"}`) or `null`.

**ChatDetail:** ChatSummary plus
```json
{"settings": ChatSettings,
 "story": {"id", "title", "mode", "cover": PictureRef, "player_role", "starting_scenarios": [{"id", "name"}]},
 "persona": {"id", "name", "avatar": PictureRef},
 "characters": [{"id", "name", "short_name"}],
 "active_message_id": 40, "dangling_user_message_id": null, "auto_progress": false}
```
`dangling_user_message_id`: my last message never got a reply (a crash or a stop before the first line);
`POST /v1/chats/{id}/resume` writes it. `auto_progress` is the account setting (the auto button only works when on).

**ChatSettings:**
```json
{"length": "normal", "depth": "normal", "writing_style": "default", "writing_style_text": "",
 "speaker_images": true, "innocence": null, "persona_id": "ply_hyun0001", "scenario_id": "default",
 "avatars": {"player": "", "chr_jinyun01": "img_....png"},
 "story_innocence": true, "romance_locked": false, "romance_locked_reason": null}
```
- `length`: `short` | `normal`. `depth`: `brief` | `normal` | `rich`. `writing_style`: `default` | `novel` |
  `casual` | `dramatic` | `slow_burn`; `writing_style_text` at most 600 characters.
- `innocence`: `null` (use the story's value, `story_innocence`), `true` (innocence on) or `false` (off).
- `romance_locked`: true when someone in the story is under 18, has no age or is written as a child. Then there is
  no romance at all, whatever `innocence` says. The reason is plain English and names no setting that could change it.
- `persona_id` and `scenario_id` are fixed when the chat starts (read only).
- The content level is never shown.

**Memory:** `{"id", "text", "known_by": "everyone" | ["chr_..."], "importance": 1-5, "pinned": bool,
"source_message_id": int | null, "created"}`. Only memories on the active branch are listed.

**Note:** `{"number": 1, "id": 7, "text": "keep Jinyun strict", "origin": "message" | "settings"}`. `number` is the
number `(remove note 1)` uses in a message.

**Stream:** `{"stream_id": "s_0123456789abcdef", "chat_id": 3, "action": "send", "status": "queued",
"position": 1, "duplicate": false, "events_url": "/v1/streams/s_0123456789abcdef/events"}`

## Status

| Method and path | Auth | Answer |
|---|---|---|
| `GET /v1/ping` | none | `{"ok": true}` and nothing else |
| `GET /v1/status` | token | see below |

```json
{"state": "ready", "api_version": 1, "error": null, "uptime_s": 812.4,
 "model": {"state": "ready", "model": "gemma-4-E4B-it-Q5_K_M.gguf", "since": "...", "restarts": 0,
           "last_load_s": 7.9},
 "queue": {"running": null, "running_chat_id": null, "waiting": 0}}
```
- `state`: `loading` (the model is starting), `ready`, `busy` (a reply is being written; new ones queue) or `error`
  (`error` says why in plain English).
- `model.state`: `starting`, `ready`, `unloading` (being stopped after being idle; a reply that comes now waits and
  then loads it again), `unloaded` (stopped after being idle; the next reply loads it again, which takes about
  `last_load_s` seconds), `error` or `stopped`. The top-level `state` is `ready` for `unloading` and `unloaded`.
- `queue.running` is the `stream_id` of the reply being written (or `null`); `queue.running_chat_id` its chat;
  `queue.waiting` how many replies wait behind it.

## Titles (stories, characters, personas, lore)

`{kinds}` is `stories`, `characters` or `personas`.

| Method and path | Body | Answer |
|---|---|---|
| `GET /v1/titles` | | page of TitleSummary. Query: `kind` (`story`, `character`, `persona`; default all three), `mode` (`story` \| `character`, stories only), `status` (`ready` \| `draft`), `archived` (`false` default \| `true` \| `only`), `tag`, `sort` (`updated` default \| `name`) |
| `POST /v1/{kinds}` | fields | `201 {"item": TitleDetail}`; saved as a draft unless `"status": "ready"` and nothing is missing (asking for `ready` with fields missing still saves a draft, with `missing` listed) |
| `GET /v1/{kinds}/{id}` | | `{"item": TitleDetail}` |
| `PATCH /v1/{kinds}/{id}` | changed fields | `{"item"}`. Checked like the library CLI; nothing changes if any field is wrong |
| `PUT /v1/{kinds}/{id}/status` | `{"status": "ready" \| "draft"}` | `{"item"}`; `422 missing_fields` |
| `POST /v1/{kinds}/{id}/duplicate` | | `201 {"item"}` (`Name (copy)`; a persona becomes `Name copy`) |
| `POST /v1/{kinds}/{id}/archive` | | `{"item"}` |
| `POST /v1/{kinds}/{id}/restore` | | `{"item"}` |
| `DELETE /v1/{kinds}/{id}?confirm=true` | | `204`; without `confirm`: `409 needs_confirmation`; used by chats: `409 in_use` |
| `GET /v1/{kinds}/{id}/export` | | the file. Query: `format` (`zip` default \| `json`), `with_characters` (stories) |
| `POST /v1/import` | the raw `.zip` (`application/zip`) or `.json` (`application/json`), at most 50 MB | `201 {"result": {"kind", "id", "status", "characters", "lore", "warnings"}}`. Query: `kind`, `story_id` (lore) |

Editable fields are the ones in `STRUCTURE.md` (for example `tags`, `starting_scenarios`, `panel_fields`,
`innocence`, `character_ids` on a story). `age` is required to play. A missing or non-number `age` is never guessed.

**Lore** belongs to a story:

| Method and path | Body | Answer |
|---|---|---|
| `GET /v1/stories/{id}/lore` | | `{"items": [LoreEntry]}`. Query: `archived` |
| `POST /v1/stories/{id}/lore` | fields | `201 {"item": LoreEntry}` |
| `GET /v1/stories/{id}/lore/{lore_id}` | | `{"item"}` |
| `PATCH /v1/stories/{id}/lore/{lore_id}` | changed fields | `{"item"}` |
| `POST /v1/stories/{id}/lore/{lore_id}/archive` | | `{"item"}` |
| `POST /v1/stories/{id}/lore/{lore_id}/restore` | | `{"item"}` |
| `POST /v1/stories/{id}/lore/{lore_id}/duplicate` | | `201 {"item"}` |
| `DELETE /v1/stories/{id}/lore/{lore_id}?confirm=true` | | `204` |

## Pictures

| Method and path | Body | Answer |
|---|---|---|
| `POST /v1/{kinds}/{id}/pictures?slot=SLOT` | the raw picture, `Content-Type: image/png`, `image/jpeg` or `image/webp`, at most 10 MB | `201 {"picture": PictureRef, "item": TitleDetail}`. Without `slot`: `avatar` (characters, personas) or `cover` (stories). A slot the kind does not have: `400 invalid_field` |
| `PUT /v1/{kinds}/{id}/pictures/{slot}` | `{"name": "img_....png"}` (a picture the title already has) | `{"item"}` |
| `DELETE /v1/{kinds}/{id}/pictures/{slot}` | query `name` for one gallery picture | `{"item", "removed": [names]}` |
| `GET /v1/pictures/{kind}/{id}/{name}?size=thumb\|medium\|full` | | the picture (signed link or token) |
| `GET /v1/pictures/placeholder?size=...` | | the placeholder portrait (a plain PNG drawn by the server; `full` is 1024 px) |

- Slots: characters `avatar`, `expression:neutral`, `expression:happy`, `expression:angry`, `expression:sad`,
  `gallery`; personas `avatar`; stories `cover`. `{kind}` in the fetch path is singular (`character`, `persona`,
  `story`).
- Every upload is checked: PNG, JPEG or WebP only, at most 10 MB and 4096×4096 px, decoded twice (verify, then a full
  load), rebuilt from its pixels (all metadata removed), scaled down to at most 2048 px on the longest side, and
  saved as PNG under a new random name. The uploaded file name is never used.
- Thumbnails (`thumb`, `medium`) are WebP, made on first request and cached on the PC. `full` is the stored PNG.
  Picture answers can be cached (`Cache-Control: private, max-age=86400`): a picture never changes under the same name.
  They carry an `ETag`; a request with a matching `If-None-Match` gets `304 Not Modified` with no body.
- Imported titles' pictures are scaled down to 2048 px in the same way.
- Pictures are only uploaded, never generated.

## Library

| Method and path | Answer |
|---|---|
| `GET /v1/library/recent` | stories I played most recently: page of TitleSummary plus `"last_played"` and `"last_chat_id"`. Query `mode` |
| `GET /v1/library/search?q=WORDS` | page of TitleSummary plus `"score"`, best first. Searches name, short name, tags and both descriptions (every word must match). `q` is required (`400 invalid_field` when empty). Lore is never returned. Query: `kind`, `record` (`true` default: add to recent searches; only the first page records) |
| `GET /v1/library/recent-searches` | `{"items": [{"id", "query", "at"}]}`, newest first, at most 20 |
| `DELETE /v1/library/recent-searches/{id}` | `204` |
| `DELETE /v1/library/recent-searches` | `204` (all) |
| `GET /v1/library/favorites` | page of TitleSummary plus `"favorited_at"`. Query `kind` |
| `PUT /v1/library/favorites/{kind}/{id}` | `{"favorite": true}` (adding twice is fine) |
| `DELETE /v1/library/favorites/{kind}/{id}` | `204` |
| `GET /v1/library/tags` | `{"items": [{"tag", "count"}]}` for tag chips. Query `kind` |
| `GET /v1/library/review` | cards flagged as childlike, for review: `{"items": [{"kind", "id", "story_id", "name", "phrases", "age"}]}` |

My Titles is `GET /v1/titles`; Drafts is `GET /v1/titles?status=draft`.

## History and chats

| Method and path | Body | Answer |
|---|---|---|
| `GET /v1/chats` | | page of ChatSummary, most recently updated first. Query: `mode`, `story_id` |
| `POST /v1/chats` | `{"story_id", "persona_id"?, "scenario_id"?, "title"?, "client_message_id"?}` | `201 {"chat": ChatDetail}`. `persona_id` defaults to the chat defaults' persona. The opening is the starting scenario's text (no model call). With a `client_message_id` seen before: `200` and the same chat |
| `GET /v1/chats/{id}` | | `{"chat": ChatDetail}` |
| `PATCH /v1/chats/{id}` | `{"title"}` (1 to 200 characters) | `{"chat": ChatDetail}` |
| `DELETE /v1/chats/{id}?confirm=true` | | `204`. Deletes the chat and everything in it for good (there is no chat trash) |
| `GET /v1/chats/{id}/export` | | the chat as a JSON file (the CLI's `/export` format) |
| `POST /v1/chats/import` | the raw JSON file (`application/json`, at most 50 MB; another type: `415`) | `201 {"chat": ChatSummary}` (a new chat). A file that is not a valid chat export: `422 import_rejected`. When someone in the story is under 18, an export with romantic or sexual text anywhere (messages, memories, notes, summaries) is also `422 import_rejected` and nothing is kept |

"Continue session" opens the chat from `GET /v1/chats?story_id=...` (or `last_chat_id`); "New session" is
`POST /v1/chats`.

## Messages

| Method and path | Body | Answer |
|---|---|---|
| `GET /v1/chats/{id}/messages` | | `{"items": [Message], "next_cursor", "active_message_id", "stream"}`: the active branch, newest page first (oldest first inside a page) |
| `GET /v1/chats/{id}/messages/{mid}` | | `{"message": Message}` |
| `GET /v1/chats/{id}/messages/{mid}/versions` | | `{"items": [{"id", "index", "preview", "active"}]}`: this message and its siblings with the same role |
| `GET /v1/chats/{id}/messages/{mid}/edits` | | `{"items": [{"text", "replaced_at"}]}`: older texts of an edited or continued message |

### Actions that write a reply

All of these queue a reply and answer at once with `202 {"stream": Stream}` (or `200` with `"duplicate": true` when
the same `client_message_id` was sent before; nothing runs twice). Read the reply from its `events_url`.

| Method and path | Body |
|---|---|
| `POST /v1/chats/{id}/messages` (send) | `{"text", "client_message_id"}` |
| `POST /v1/chats/{id}/regenerate` | `{"client_message_id"}` |
| `POST /v1/chats/{id}/continue` | `{"client_message_id", "message_id"?}` (only the latest reply) |
| `POST /v1/chats/{id}/resume` | `{"client_message_id"}` (answer my unanswered last message) |
| `POST /v1/chats/{id}/auto` | `{"client_message_id"}` (auto progress; `403 auto_progress_off` when off) |
| `POST /v1/chats/{id}/messages/{mid}/resend` | `{"client_message_id"}` |
| `PATCH /v1/chats/{id}/messages/{mid}` (edit) | `{"text", "client_message_id"}` |

- `client_message_id`: 1 to 64 letters, digits, `-` or `_`, made by the phone (a UUID is fine), unique per chat.
  Re-send the same id after a network error: the server answers with the first request's stream.
- `text` (send, edit): 1 to 6000 characters, in the input format: `*action*`, plain speech, `(side note)`, `\(` for a
  real bracket. A message that is only a side note gets one short `()` line and does not move the story. A message
  starting with one of my slash commands (`/night`) is replaced by its text first (text after the command is added
  after it). Any other `/word` at the start is `400 unknown_command`.
- Only one reply is written at a time on the whole server; others wait in a queue (their `position` is reported). A
  chat can have only one queued or running reply: another one is `409 chat_busy`. While a reply is queued or being
  written, every action that changes that chat is `409 chat_busy` too (so nothing changes what the reply acts on).
- Edit: editing my latest message writes a new version of it and a new reply; editing the latest reply saves the
  new text as a new version of that reply (a sibling, like a swipe); editing an older message or an older reply
  changes it in place and rebuilds what was derived from it. The stream's `done` event has
  `"result": {"message_id", "changed", "new_id", "answered"}`:
  - my latest message, answered: `new_id` is `null`, `answered` is true, and the new version of my message is the
    `user_message_id` of the `done` event (its reply is `reply_message_id`);
  - my latest message, saved without a reply: `new_id` is the new version of my message, `answered` is false;
  - the latest reply: `new_id` is the new version of the reply (a `model` message, now the active one), `answered` is
    true, and `user_message_id`, `reply_message_id` and `lines` are `null`, `null` and `0` (nothing was written);
  - an older message: `new_id` is `null` (changed in place).
  Check the role of the `new_id` message (or the edited message's role) to tell the cases apart.
- The reply is saved line by line. **If the phone disconnects, the reply is still finished and saved.**

### Other message actions

| Method and path | Body | Answer |
|---|---|---|
| `POST /v1/chats/{id}/swipe` | `{"direction": "next" \| "prev"}` or `{"index": n}` (0-based) | `{"message_id", "index", "count", "message": Message}` |
| `POST /v1/chats/{id}/stop` | | stops this chat's queued or running reply: `{"stream": Stream}`; `404 stream_not_found` if none |
| `DELETE /v1/chats/{id}/messages/{mid}?scope=one\|after&confirm=true` | | `{"trash_root", "ids", "active_message_id"}`; without `confirm`: `409 needs_confirmation`. `one` on the latest reply deletes only that reply; on another message the whole exchange. `after` deletes the message and everything after it. Kept in the trash for 30 days |
| `GET /v1/chats/{id}/trash` | | `{"items": [{"trash_root", "kind", "role", "count", "preview", "deleted_at", "expires_at"}]}` |
| `POST /v1/chats/{id}/trash/{trash_root}/restore` | | `{"ids", "active_message_id"}` |
| `POST /v1/chats/{id}/messages/{mid}/branch` | | `{"active_message_id"}`: on a reply, the next message starts a new branch after it; on my message, the next thing I send is another version of it |
| `POST /v1/chats/{id}/switch` | `{"message_id"}` | `{"active_message_id"}`: make the branch through that message active |
| `POST /v1/chats/{id}/messages/{mid}/pin` | `{"text"?}` (default: the start of the reply) | `201 {"memory": Memory}` |
| `PUT /v1/chats/{id}/messages/{mid}/rating` | `{"score": 1 \| -1 \| 0, "note"?}` (0 removes it) | `{"rating": {...} \| null}` |

## Streaming replies

`GET /v1/streams/{stream_id}/events` is a Server-Sent Events stream (`text/event-stream`). Browsers' `EventSource`
cannot send the token header, so read it with `fetch()` and a stream reader (the `/test` page shows how).

Each event has an `id` (1, 2, 3, ... within the stream), a name and JSON data. Every data object has `stream_id`.

| Event | Data | Meaning |
|---|---|---|
| `queued` | `{"position"}` | waiting; 1 = next. Sent again when it changes |
| `loading` | `{"expected_seconds"}` | the model is starting first (number or null) |
| `started` | `{"chat_id", "action"}` | writing has begun |
| `line` | `{"index", "message_id", "block": Block}` | one finished line. `message_id` is the reply being written (null for a side-note answer) |
| `notice` | `{"message"}` | a short message from Mimir that is not a story line, e.g. "(Nothing to regenerate.)" |
| `done` | `{"status", "user_message_id", "reply_message_id", "lines", "error", "result", "status_line"}` | always last. `status`: `done`, `stopped` (lines so far are kept), `cancelled` (stopped while waiting, also while the model was loading), `failed` (`error` is `{"code", "message"}`). `status_line`: the reply's status line (as on the Message), `null` when no reply was written |

- The stream starts with `retry: 3000` (reconnect after 3 seconds).
- Lines arrive whole, as the engine checks each line before showing it.
- `: ping` comment lines keep the connection open every 15 seconds.
- **Resume after a dropped connection:** request the same URL again with the header `Last-Event-ID: <last id seen>`
  (or `?after=<id>`). Events after that id are sent again, then live events follow. A finished stream can be replayed
  for 30 minutes; after that `410 stream_expired` (load the messages instead).
- After a server restart, a reply that was being written is saved as `partial` and its stream is `interrupted`.
- A `stream_id` that is not in the `s_<16 hex>` form is `404 stream_not_found`.

| Method and path | Answer |
|---|---|
| `GET /v1/streams/{stream_id}` | `{"stream": {"stream_id", "chat_id", "action", "status", "position", "user_message_id", "reply_message_id", "error", "last_event_id", "created", "finished"}}`. A stream known only from the database (after a restart, or replay expired) has `last_event_id: null` and a generic `error.message` |
| `GET /v1/streams/{stream_id}/events` | the SSE stream above |
| `POST /v1/streams/{stream_id}/stop` | `{"stream": {...}}`. Waiting: removed (`cancelled`). Writing: stops after the current line, keeping the lines so far (`stopped`) |
| `GET /v1/queue` | `{"running": Stream \| null, "waiting": [Stream]}` |

To regenerate, call `POST /v1/chats/{id}/regenerate` (new version of the latest reply; swipe between versions).

## Scene: status line, info card, speakers, who is present

| Method and path | Body | Answer |
|---|---|---|
| `GET /v1/chats/{id}/panel?message_id=` | | `{"status": "Day 3 \| rain", "card": [sections]}` at that reply (default: the latest). Built only from saved state |
| `GET /v1/chats/{id}/speakers` | | portraits and speaker cards, below |
| `GET /v1/chats/{id}/present` | | `{"present": [{"id", "short_name"}], "away": [...]}` |
| `PUT /v1/chats/{id}/present` | `{"character_ids": [...]}` (at least one of the story's characters) | the same shape (sets who is in the scene, from the next reply) |

Info card sections (in the story's order):
- `{"key", "label", "kind": "text", "value"}`
- `{"key", "label", "kind": "list", "items": [...]}`
- `{"key", "label", "kind": "player", "name", "gender", "age", "avatar": PictureRef}` (the chat's chosen player
  picture if there is one, else the persona's avatar)
- `{"key", "label", "kind": "relationships", "rows": [{"character_id", "name", "score", "label", "mood", "text"}]}`
  where `text` is `Name [score / label]`.

Speakers:
```json
{"enabled": true, "placeholder": PictureRef,
 "player": {"name": "Hyun", "avatar": PictureRef},
 "speakers": {"chr_jinyun01": {"character_id": "chr_jinyun01", "name": "Namgung Jinyun", "short_name": "Jinyun",
   "affiliation": "Namgung Family", "rank": "Peak",
   "pictures": {"neutral": PictureRef, "happy": PictureRef, "angry": PictureRef, "sad": PictureRef}}}}
```
For a speech block, show `speakers[block.character_id].pictures[block.expression]`; each expression already falls
back (its own picture, the chat's chosen avatar, neutral, the card's avatar) and is `null` only when the placeholder
should be shown. Extras (`speaker_kind: "extra"`) always use the placeholder. `enabled` is true only when both the
chat's `speaker_images` setting and the account's `show_speaker_images` ("View Character Scene Image", for every
chat) are on: when false, show no portraits or speaker cards. The speaker card (name, affiliation, rank)
is shown under the first line of each new speaker.

## Settings, notes and memories

| Method and path | Body | Answer |
|---|---|---|
| `GET /v1/chats/{id}/settings` | | `{"settings": ChatSettings}` |
| `PATCH /v1/chats/{id}/settings` | any of `length`, `depth`, `writing_style`, `writing_style_text`, `speaker_images`, `innocence`, `avatars` | `{"settings"}`; applies from the next reply. `avatars` merges key by key (`"player"` or a character id); `""` or `null` goes back to the default. A picture must be one that character or persona already has. A wrong value: `400 invalid_setting` |
| `GET /v1/settings` | | `{"settings": {"slash_commands", "show_speaker_images", "auto_progress", "clean_font", "chat_defaults"}}` |
| `PATCH /v1/settings` | any of those keys (`chat_defaults` merges key by key; `slash_commands` replaces the whole set) | `{"settings"}`. `adult_confirmed`, `adult_confirmed_at` or `schema_version` (also inside `chat_defaults`): `403 forbidden_setting`, and nothing is saved |
| `GET /v1/settings/slash-commands` | | `{"items": [{"name": "/night", "text"}], "builtin": ["/regen", ...]}` |
| `PUT /v1/settings/slash-commands/{name}` | `{"text"}` (name without the `/`) | `{"item": {"name", "text"}}` |
| `DELETE /v1/settings/slash-commands/{name}` | | `204` |
| `GET /v1/chats/{id}/notes` | | `{"items": [Note], "once": ["..."]}` (`once`: one-time notes for the next reply) |
| `POST /v1/chats/{id}/notes` | `{"text"}` (a user note: applies on every branch) | `201 {"note": Note}` |
| `PATCH /v1/chats/{id}/notes/{note_id}` | `{"text"}` | `{"note"}` |
| `DELETE /v1/chats/{id}/notes/{note_id}` | | `204` (a `()` note is removed on this branch; a user note everywhere) |
| `GET /v1/chats/{id}/memories` | | page of Memory |
| `POST /v1/chats/{id}/memories` | `{"text", "known_by"?, "pinned"?, "importance"?}` | `201 {"memory"}` |
| `PATCH /v1/chats/{id}/memories/{memory_id}` | `{"text"?, "pinned"?}` | `{"memory"}` |
| `DELETE /v1/chats/{id}/memories/{memory_id}` | | `204` |

`chat_defaults` keys: `length`, `depth`, `writing_style`, `writing_style_text`, `speaker_images`, `innocence`
(`null` = the story's value), `persona_id`, `avatars` and `user_notes`. They are copied into each new chat.
- `avatars`: `{"player" or a character id: picture name or ""}` (replaced as a whole when saved). A new chat keeps
  only the pictures its persona or its story's characters really have.
- `user_notes`: a list of at most 20 notes (each at most 1000 characters). Each new chat starts with them as user
  notes (they show up in `GET /v1/chats/{id}/notes` and can be changed there). When someone in the story is under 18,
  a romantic note is not added.

Account-wide display switches (the phone applies them; Mimir stores them): `show_speaker_images` ("View Character
Scene Image"; also turns `enabled` off in the speakers answer), `clean_font` ("Switch to Clean Font in Story Chat").

Ratings are on messages (`PUT .../rating`), and every Message carries its rating.

## Temporary test page

`GET /test` (and `GET /test/`) serves a single static HTML page (no auth to load it; every API call it makes sends the
token). It is a test tool only and is marked **TEMPORARY**; Phase 9 replaces it. It asks for the token once and keeps
it in the phone browser's local storage, lists chats, opens or starts one (pick a story and a persona), shows the
history, sends messages, streams the reply with Stop and Regenerate buttons, and never shows or sets the 18+ flag or
the content level. It calls only `/v1/` endpoints, and there are no endpoints made only for it. `[api] test_page =
false` turns it off.
