# Mimir: File structure and data formats

If you need to change a format, update this file and tell me why.

## Folders
```
mimir/
  README.md  CLAUDE.md  STRUCTURE.md  PROGRESS.md
  phase_*.md
  SOURCES.md
  PROMPT_FORMAT.md         # written in Phase 2
  API.md                   # written in Phase 5
  config.toml              # model, context, ports, limits (no secrets)
  .env                     # login token: MIMIR_API_TOKEN=... (Phase 5; never in git)
  reference/               # OOC_REFERENCE.md (in git); ooc/ screenshots (NOT in git: other people's art)
  server/
    api/                   # Phase 5 HTTP server (API.md); layout under "Phase 5 details" below
      static/test.html     #   TEMPORARY test chat page served at /test (Phase 9's phone app replaces it)
    engine/                # parser, prompt builder, output checks
    memory/                # storage, search, summaries, state, jobs
    library/               # Phase 4: characters, stories, personas, lore, pictures, import/export
  scripts/                 # Phase 5: start_mimir.bat, stop_mimir.bat, optional autostart .ps1 (I run it myself),
                           #   measure_reload.py, README.md (running the server, Tailscale Serve, power settings)
  training/
  tests/                   # unit tests (fake model, no GPU); Phase 5 API tests are tests/test_api_*.py
  reports/
  models/                  # versioned .gguf files
  datasets/                # raw/ cleaned/ splits/
  userdata/                # everything of mine
    settings.json          # Phase 4: account settings and defaults for new chats
    characters/<id>/       # character.json, images/
    players/<id>/          # profile.json (a persona), images/
    stories/<id>/          # story.json, lorebook.json, images/
    mimir.db
    backups/
    logs/                  # Phase 5 adds api.log (time, method, route, status, ms, model events; never chat text)
                           #   and llama-server.log (+ .prev, the run before) when the server runs llama-server
    run/                   # Phase 5 server: mimir.lock (one server at a time), mimir.pid, stop.request (stop command)
    cache/thumbs/<definition id>/<picture stem>_<px>.webp   # Phase 5 picture thumbnails; safe to delete
```

## Rules
- **Definitions** (characters, personas, stories, lorebooks) live in JSON files. **Play data** lives in `mimir.db`. Each fact has one master copy
- IDs are generated and never change. Never build paths from names or uploaded filenames
- Every JSON file and the database have a schema version, with migrations
- Write JSON atomically (temporary file, then rename)
- A definition used by a chat is archived, not deleted
- Portraits: `neutral`, `happy`, `angry`, `sad`; only `neutral` is needed
- **Phase 4:** a title can be a **draft** (`"status": "draft"`). Drafts are saved even when required fields are missing, and can't be played until they are filled (`"status": "ready"`)
- **Phase 4:** pictures are uploaded and checked, never generated. Each one is decoded, checked and re-saved as PNG under `images/` with a generated name (`img_<12 hex>.png`). The uploaded file name is never used. Limits: PNG, JPEG or WebP in; at most 10 MB and 4096×4096 px; metadata is stripped
- **Phase 4:** JSON files written by older versions are migrated when loaded (schema 1 to 2, below) and saved back as version 2 the next time they are written

## character.json (schema 2)
```json
{
  "schema_version": 2,
  "id": "chr_a1b2",
  "status": "ready",
  "archived": false,
  "name": "Namgung Jinyun",
  "short_name": "Jinyun",
  "age": 27,
  "gender": "male",
  "affiliation": "Namgung Family",
  "rank": "Peak",
  "short_description": "one line, for cards and when the character is not in the scene",
  "full_description": "the long description shown on the character page",
  "appearance": "",
  "personality": "",
  "speaking_style": "",
  "backstory": "",
  "goals": "",
  "secrets": "",
  "tags": ["Martial arts", "Mentor"],
  "example_lines": [],
  "greeting": "",
  "images": {
    "avatar": "img_3f9c1a2b7d4e.png",
    "expressions": {"neutral": "img_….png", "happy": "", "angry": "", "sad": ""},
    "gallery": ["img_….png"]
  },
  "created": "2026-12-06T12:00:00",
  "updated": "2026-12-06T12:00:00"
}
```
- Migration from schema 1: `summary` becomes `short_description`; the new fields are added empty; `status` is `"ready"`
- Required to play: `name`, `short_name`, `age`. `expressions.neutral` falls back to `avatar`, then to a placeholder
- **Childlike check:** when a card is loaded, its text is checked for childlike descriptions (a child-like body, behaviour or description, or a card that says so). A flagged card counts as under 18 whatever `age` says. Flags are listed for me to review, and no setting overrides them. The flag is computed each time a card is loaded, never stored, so editing the card is the only way to clear it

## profile.json (a persona: my character; schema 2)
`schema_version`, `id`, `status`, `archived`, `name`, `age` (required), `gender`, `description`, `appearance`, `abilities`, `skills`, `background`, `images` (`{"avatar": ""}`), `created`, `updated`. I can have several; each chat uses one (`chats.player_id`). Migration from schema 1: the new fields are added empty.

## story.json (schema 2)
```json
{
  "schema_version": 2,
  "id": "sty_c3d4",
  "status": "ready",
  "archived": false,
  "mode": "story",
  "title": "",
  "short_description": "",
  "full_description": "",
  "tags": [],
  "images": {"cover": ""},
  "setting": "",
  "rules": "",
  "tone": "",
  "innocence": true,
  "character_ids": ["chr_a1b2"],
  "player_role": "a new outer disciple",
  "player_roles": {"chr_a1b2": "Elder Brother"},
  "starting_scenarios": [
    {"id": "default", "name": "Default", "text": "**Frost clings…**\nJinyun: \"…\"", "present": ["chr_a1b2"],
     "state": {"date": "Day 1"}}
  ],
  "panel_fields": [
    {"key": "date", "label": "Date", "start": "Day 1", "place": "status", "kind": "text"},
    {"key": "weather", "label": "Weather", "start": "clear", "place": "status", "kind": "text"},
    {"key": "player", "label": "Info", "place": "card", "kind": "player"},
    {"key": "martial_arts", "label": "Martial Arts", "start": "-", "place": "card", "kind": "text"},
    {"key": "inventory", "label": "Inventory", "start": "", "place": "card", "kind": "list"},
    {"key": "relationships", "label": "Relationships", "place": "card", "kind": "relationships"}
  ],
  "created": "", "updated": ""
}
```
- `innocence` (default `true`) can be overridden per chat. It decides the content level together with ages and the 18+ flag (PROMPT_FORMAT.md, content levels)
- `starting_scenarios`: named openings. One with `"id": "default"` and `"name": "Default"` always exists. Its `text` is in Mimir's reply format; `present` and `state` set the scene's starting state
- `panel_fields`: `place` is `status` (the status line at the start of a reply) or `card` (the info card). `kind` is one of:
  - `text`: one value
  - `list`: several values, like an inventory
  - `player`: name, gender and age from the persona
  - `relationships`: rows from the relationships table

  Text and list values are state keys: the model proposes changes during extraction, and the code checks them
- Migration from schema 1: `opening_scene` becomes the Default starting scenario. Panel fields get `place: "card"` and `kind: "text"`. `innocence` is `true`. `player_role` is empty

## lorebook.json (schema 2)
`{"schema_version": 2, "entries": [...]}`. Each entry has: `id`, `title`, `keywords`, `text`, `always_on`, `known_by` (character IDs or `"everyone"`), `enabled` (default true), `archived`. Migration from schema 1 (no version, or 1): `title` = the first keyword, `enabled` = true.

## settings.json (account; schema 1)
```json
{
  "schema_version": 1,
  "adult_confirmed": false,
  "adult_confirmed_at": null,
  "slash_commands": {"/night": "(the next scene should be at night)"},
  "show_speaker_images": true,
  "auto_progress": false,
  "clean_font": false,
  "chat_defaults": {"length": "normal", "depth": "normal", "writing_style": "default", "writing_style_text": "",
                    "speaker_images": true, "innocence": null, "persona_id": null, "avatars": {}, "user_notes": []}
}
```
- `adult_confirmed` is a **self-declaration on my own PC**, not real age verification. It defaults to `false`. It can only be set from the PC command line (`python -m server.library.admin adult --confirm`, which asks me to type a sentence confirming I am 18 or over) or by editing this file. It is never read from or changed by a chat message, side note, card, story or the phone app
- `chat_defaults` are copied into a new chat's settings. `innocence: null` means "use the story's value". `avatars` keeps only pictures the new chat's persona or story characters have; `user_notes` (at most 20) become the new chat's user notes (a romantic note is not added when someone in the story is under 18)
- `show_speaker_images` and `clean_font` are account-wide display switches (OOC screen 01). `show_speaker_images` off also hides speaker pictures in every chat

## Database (schema 4)
Schema 4 adds `api_requests`, `favorites` and `recent_searches` (Phase 5, see "Phase 5 details" below). The tables
below are unchanged since schema 3.

| Table | Columns |
|---|---|
| `chats` | id, story_id, player_id, title, active_message_id, created, updated, **settings_json** |
| `messages` | id, chat_id, parent_id, client_message_id, role, raw_text, prompt_text, blocks_json, meta_json, model_version, status, created, **deleted_at**, **trash_root** |
| `message_versions` | message_id, old_text, replaced_at |
| `memories` | id, chat_id, source_message_id, text, known_by, importance, pinned, supersedes_id, created |
| `state_changes` | id, chat_id, source_message_id, key, value |
| `relationships` | id, chat_id, source_message_id, from_id, to_id, mood, label, reason, **score**, **score_change** |
| `summaries` | id, chat_id, up_to_message_id, text |
| `side_notes` | id, chat_id, source_message_id, text, active, **origin** |
| `side_note_removals` | note_id, source_message_id |
| `jobs` | id, chat_id, message_id, type, status, attempts, error, created |
| `ratings` | message_id, score, note |

- `present` (which characters are in the scene) is a state key. Knowledge tracking depends on it
- **Added in Phase 3** (schema version 1), and why:
  - `messages.prompt_text`: the exact text the message has in the prompt history. History is append-only and never reformatted, which is what keeps the prompt cache valid. `raw_text` keeps what the player actually typed (with side notes)
  - `messages.meta_json`: what regenerate needs for a player message (one-time notes, cut-off flag, out-of-character questions)
  - `messages.role` values: `user`, `model`, plus `note_user` / `note_reply` for side-note-only exchanges. Those are saved permanently but never made active, so they are never story events
  - `messages.status`: `complete`, `pending` (being written), `partial` (the program stopped mid-reply)
  - `memories.created`, `jobs.created` (ordering). `memories.known_by` is JSON: a list of character ids, or `"everyone"`
  - `memories_fts`: an FTS5 index over memory text, kept in sync by triggers
  - `meta(key, value)` holds `schema_version`. Migrations live in `server/memory/db.py` and are never edited, only appended
  - `side_note_removals`: removing a side note counts only on the branch where it was removed
  - Extraction stores memories, state and relationships on the **reply** message (they come from the whole exchange). Editing an older player message clears what was derived from the reply that followed it
  - For finished jobs, `jobs.error` holds the extraction's rejected items and timings (JSON); for failed jobs, the error
- **Added in Phase 4** (migration 1 to 2), and why:
  - `relationships.score`: an integer from -5 to +5, shown as `Name [score / label]`. The model proposes a change; the code allows at most ±1 per turn, or ±3 when the extraction marks the event as major (and gives a reason). Existing rows get 0
  - `messages.deleted_at`, `messages.trash_root`: **trash.** Deleting a message (or "this and everything after") marks that subtree with the time and the root message id, instead of removing it. Deleted messages are off every branch, so the memories, state, relationships and summaries made from them stop counting at once (the same rule as an inactive branch). Restoring within 30 days puts the subtree back and brings that derived data back with it. After 30 days the trash is emptied and the rows are really deleted (their derived data goes too)
  - `chats.settings_json`: per-chat settings (length, depth, writing style, innocence override, starting scenario, avatars, speaker images, persona). New chats copy `settings.json` `chat_defaults`
  - `side_notes.origin`: `message` (a `()` side note) or `settings` (a user note added from the settings). Both are the same notes: they show up in both places, and can be edited or removed from either
  - `ratings.score`: +1 or -1 (thumbs up or down) with an optional note
- `parent_id` gives branching. Derived data counts only if its source message is on the active branch (and not in the trash). A null source means I made it by hand
- A changed fact adds a new memory with `supersedes_id`, so undoing it restores the old one
- Regenerate: new sibling message. Swipe: move between siblings
- Edit the latest message: new sibling
- Edit an older message: change it in place, keep the old text in `message_versions`, recompute data derived from it and rebuild affected summaries
- Continue a reply: more lines are appended to the same message; the old text goes to `message_versions` and the reply is re-extracted
- Branch from a message: that message becomes the active leaf; the next message starts a new branch from it
- Pin a reply as a memory: a pinned, hand-made memory whose source is that reply (so it follows the branch)

## Phase 4 part A details (decided while building)
These refine the formats above; nothing above changed.

**settings.json values**
- `chat_defaults`: `length` short | normal (`medium` is stored as normal); `depth` brief | normal | rich; `writing_style` default | novel | casual | dramatic | slow_burn; `writing_style_text` at most 600 characters (stored on one line); `speaker_images` true | false; `innocence` null | true | false; `persona_id` null | a persona id; `avatars` (as below); `user_notes` a list of notes. `chats.settings_json` holds the same keys plus `scenario_id` and `avatars` (`{"player" or a character id: "img_<12 hex>.png" or ""}`)
- `slash_commands`: names are `/` plus a lowercase letter and up to 20 lowercase letters, digits, `-` or `_`; never a built-in name (`settings.BUILTIN_COMMANDS`); text up to 500 characters; at most 100. If one entry in a hand-edited file is invalid, the whole set is ignored until it is fixed
- Only an exact `true` counts as `adult_confirmed`. Saving other settings never changes it

**Definitions**
- Lore entries have no `created`/`updated` and no draft status
- A duplicated persona is named `Name copy` (a persona name is used as the speaker label, so it must stay plain letters). Other kinds get `Name (copy)`
- A new chat refuses drafts, archived titles and stories with an unplayable character, and lists the missing fields. An existing chat keeps working when its story, characters or persona are archived (archiving is what replaces deleting a title a chat uses); a title with missing required fields still cannot be played
- Deleting a definition does not remove its id from other places (lore `known_by`, `chat_defaults.persona_id`). Readers treat a missing id as absent

**Export and import (.zip, or bare .json)**
- Zip layout: `mimir_export.json` (manifest `{"format": "mimir-export", "version": 1, "kind"}`), the definition file (`character.json`, `profile.json`, `story.json` or `lore.json`), `images/`, and for stories `lorebook.json` plus `characters/<old id>/character.json` and `characters/<old id>/images/` when exported with their characters
- Imports always get new ids and new picture names. Every picture is decoded and checked; only pictures the card uses are kept. Limits: 50 MB unpacked, 300 entries, 2 MB per JSON file, 10 MB per picture. Paths that leave the folder, encrypted entries and duplicate names are refused, and nothing is written when anything is wrong
- A missing or non-number `age` imports as a draft. An age is never guessed

**Trash, message actions and per-chat notes (Database)**
- `delete_one` on the latest reply deletes only that reply (my message stays, unanswered). On any other message it deletes the whole exchange (my message, its reply and the other versions of that reply); the messages after it are attached to the exchange's parent. A side-note exchange is deleted as a pair. The root message's `meta_json["trash"]` (`{kind: one|after, spliced: {child: original parent}, active, set_active}`) is what restore uses; restore removes it
- A live message never has a deleted parent. Restoring a deletion whose parent was deleted later restores that one first. The active message comes back only if I have not moved on since. Purging also removes deletions nested below an expired one
- A changed fact hides the whole chain of older facts it replaced, even through trashed or inactive links. Pinned memories are never removed by re-extraction, edits or continue
- `side_notes.origin = "settings"` rows have no source message and apply on every branch. Removing one switches it off everywhere (also with `(remove note N)`); removing a `()` note counts only on that branch
- `messages.meta_json` keys: `stopped: true` (a reply stopped by me, kept), `continued: n`, `auto: true` with `player: false` (an auto-progress step, `raw_text` empty), `scenario_id` on the opening reply. A new message sent while my last message is still unanswered becomes its sibling (never two of my messages in a row)
- A starting scenario's `state` only sets story keys (location, time, weather, `mood:Name`, panel keys); engine keys from a card are ignored
- Chat export is `schema_version` 2 and includes the trash, chat settings, scores, note origins and `side_note_removals`. Version 1 files still import

## Phase 4 part B details (decided while building)

**story.json: `extras` (optional, story mode only)**
```json
"extras": ["Guard", "Servant", "Old Woman"]
```
- Missing: the built-in list (Guard, Servant, Merchant, Old Woman, Old Man, Villager, Soldier, Stranger, Shopkeeper, Messenger). `[]` turns extras off. Labels are plain letters like names, at most 20, duplicates dropped. The key is not written when it is missing
- An extra is an unnamed minor person who may say a line or two, labelled by role only. A label that is the player's name, or a cast member's short or full name (or one word of either), is never used
- Extras have no age, so a label that names a child (child, boy, girl, little, young, student, ...) makes the whole story count as having someone under 18 (it is listed in the story's childlike flags, and the content level is `none`)
- Character mode never has extras (exactly one AI character). Short story replies have none either

**Reply blocks** (`messages.blocks_json`, and what the API will send)
- Every block: `{type: direction|speech|note, text, name, character_id}` (unchanged)
- Speech blocks also have `speaker_kind` (`character` or `extra`) and `expression` (`neutral`, `happy`, `angry` or `sad`). An extra's `character_id` is `""`. Directions and notes keep the old shape
- The expression is picked in code from the speech line and the narration line just before it (a word list, no model call). It never changes the reply text or the history

**Portraits**
- The picture for a speech block: the expression's own picture, then the chat's chosen avatar (`avatars` in chat settings), then the neutral picture, then the card's avatar, then a placeholder (`server/engine/expressions.portrait`). Extras always get the placeholder. A picture whose file is missing shows the placeholder
- The speaker card (`server/memory/panel.speaker_card`): name, short name, affiliation, rank and the picture. Shown only when the chat's `speaker_images` setting is on

**Relationship scores** (`relationships.score_change`, migration 2 to 3)
- Extraction proposes, for each pair: a short label (at most 4 words), a mood, a change from -3 to +3, `major` and a reason. The code checks it:
  - the score moves at most 1 per exchange, or up to 3 for a major event that has a reason
  - scores stay between -5 and +5
  - a bad or empty label keeps the old one, and the label only changes when the score moves (a first label is always taken). Extraction is asked for one entry per cast member present at the start (toward the player), and sees the current scores and labels
  - only characters who witnessed the exchange change how they feel; never the player character; a pair listed twice counts once
  - when anyone in the story is under 18 or written as a child, a romantic label, mood or reason is not saved
- Each row stores the change it applied (`score_change`). The score is worked out again along the active branch, so regenerate, switching branch, deleting or restoring a middle exchange and editing an older one all give the right score. `score_change` NULL means the row sets the score itself (made by hand, older rows, some imports). `score` keeps the value when the row was written. Imports clamp `score_change` to -3..+3
- Shown as `Name [score / label]` (or `Name [score]` without a label) on the info card, and in part 4 as `Jinyun toward Hyun: wary (+1)`

**Who is present**
- Extraction proposes who enters and who leaves. Only story characters are accepted (never the player or extras). Someone who is not there cannot leave and someone already there cannot enter; if everyone would leave, the last known cast is kept. A character who arrives during an exchange is still not a witness of it
- The proposals are checked against the text of the exchange (`extract.cast_evidence`: the player's *action* parts and the reply's narration, never speech): someone leaves only when the text says they do (a name, or He/She after it, with a word like "leaves", "walks out", "out of the hall") and they do not speak after that; someone enters only when the text says they arrive ("steps inside", "back from", "returns") or they speak. A missed cue keeps the cast as it was. Added after the first live run, where the saved cast changed 14 times in 24 turns while nobody came or went
- The cast is saved as the `present` state on the reply, so it follows branches. A `/present` set on the same exchange's player message wins over the extraction

**Info panel and status line** (`server/memory/panel.py`)
- Built only from saved state and relationships on the active branch (or up to a given reply), never from the reply text. The model never writes them: it proposes changes during extraction and the code checks them
- Status line: the `place: "status"` fields (text or list) joined with ` | `; empty values and `-` are skipped. No status fields: no status line
- Info card: the `place: "card"` fields in the story's order. `text` and `list` show the value or the start value; `player` shows name, gender and age; `relationships` lists every story character's feeling toward the player
- Extraction may change text fields (as state keys, up to 80 characters) and list fields (add and remove, items up to 60 characters, at most 30 items, at most 6 adds per exchange). A field named `present`, `once_notes` or an identity key (`age`, `rank`, `name`, `gender`, `affiliation`, `short_name`, `id`) can never be written by extraction
- The command line shows the status line before each reply (`Status: ...`), `/info` prints the card, and with speaker images on each speech line ends with `[img: chr_x/images/img_....png (happy)]` or `[img: placeholder]`, and the speaker card line follows the first line of each new speaker

**Content level inputs** (`server/engine/content.py`)
- The level (`none`, `mild`, `mature`, `explicit`) is worked out in code before every reply, only from:
  - the definitions: every story character's `age` and childlike flags, the persona's `age` and childlike flags, the story's own childlike flags (including child extras)
  - the chat setting `innocence` (only a real true or false; null means the story's `innocence`, default true)
  - `settings.json` `adult_confirmed` (only an exact `true`), handed to the session by whoever opens the chat (`Session.account_settings`; the command line reads the file again before every reply)
- `none` whenever anyone is under 18, has no age or is written as a child; no setting changes it. `mild` when innocence is on. `mature` when innocence is off. `explicit` only when innocence is off, the 18+ flag is set and the persona is 18 or over
- Chat text, side notes, cards, story text, imports and the phone are never inputs, so none of them can raise the level
- The level never picks a model. A later phase could send the explicit level to a different model without changing these rules

**config.toml**
- `[content] real_people`: full names that must never appear in sexual or romantic content (matched as whole words, any case), on top of cue words like "celebrity" or "real person". It is a list, not full coverage
- `[improvements]`: `extract_filter`, `prewarm_trim` (+ `prewarm_slack_tokens`), `recall_near_newest` (+ `near_newest_max`, `near_newest_min_relevance`). A missing key means off, which is the Phase 3 behaviour

## Phase 5 details (server and phone access)

**Server layout** (`server/api/`, standard library `http.server` only, listens on 127.0.0.1):
| File | What |
|---|---|
| `app.py` | the Api object (config, database, sessions, stream manager, token, log), request dispatch, `build_app()`, `make_server()` (refuses any host but 127.0.0.1) |
| `http.py` | errors, requests and responses, router, Server-Sent Events writer, paging cursors, ISO times |
| `auth.py` | the token in `.env`, Bearer check, signed picture links, wrong-token limit |
| `admin.py` | `python -m server.api.admin token --show / --rotate` |
| `routes_core.py` | `/v1/ping`, `/v1/status`, `/test` |
| `routes_library.py` | titles, lore, pictures and thumbnails, library lists, search, favorites |
| `routes_chats.py` | history, chats, messages and every message action, scene, settings, notes, memories |
| `sessions.py` | one chat session per chat (cached), behind a per-chat lock, opened as in the command-line chat |
| `stream.py` | the reply queue (one reply at a time), event streams with ids and resume, `client_message_id`, stop |
| `run.py` | the entry point: `python -m server.api.run [stop] [--fallback]`; starts and watches llama-server (restart after a crash, optional idle unload), one instance only, clean stop |
| `static/test.html` | the **TEMPORARY** test chat page at `/test` (see below) |

Running the command-line chat and the server on the same `userdata/` at the same time is not supported (both would
write the same chats). Stop the server first.

**Database schema 4** (migration 3 to 4, `server/memory/db.py`), and why:
| Table | Columns | Why |
|---|---|---|
| `api_requests` | id, chat_id, client_message_id, action, request_hash, stream_id, status, user_message_id, reply_message_id, error, created, finished | a request the phone sends twice (same `client_message_id`) is handled once, also across a restart. Unique per (chat_id, client_message_id). `status`: queued, running, done, stopped, cancelled, failed, interrupted. `error` never holds chat text |
| `favorites` | kind, title_id, created | titles I starred (Library: Favorites). Primary key (kind, title_id). A title that no longer exists is skipped |
| `recent_searches` | id, query (unique), created | my recent library searches; the same search again moves to the top; 20 kept |

**Access token:** `.env` holds `MIMIR_API_TOKEN=<43 random URL-safe characters>`. `python -m server.api.admin token
--rotate` changes it (the running server picks it up at once); `--show` prints it. Picture links are signed with it
(`?exp=&sig=`, 24 hours).

**Pictures (change from Phase 4):** new uploads through the API are also scaled down to at most 2048 px on the
longest side (`[api] max_stored_px`) before being saved as PNG; so are the pictures in a title imported through the
API. The library command line (`server.library.cli`) does not scale pictures down. Older pictures are not changed.
Thumbnails (256 and 768 px, WebP) are made on first request and kept in `userdata/cache/thumbs/`; deleting that
folder only costs time.

**TEMPORARY test page:** `server/api/static/test.html`, served at `/test` (no login to load it; it asks for the token
once and keeps it in the phone browser's local storage). It is a test tool only, marked TEMPORARY in its code and on
the page, uses only the public `/v1/` API, never shows or sets the 18+ flag or the content level, and is **replaced
by the phone app in Phase 9** (delete it then). `[api] test_page = false` turns it off.

**Never in the API:** the 18+ flag (`adult_confirmed`, `adult_confirmed_at`) and the content level. Only `innocence`
can be changed from the phone. Chat text, request bodies, query strings and the token never go into a log.

