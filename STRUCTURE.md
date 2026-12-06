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
  .env                     # login token
  server/
    api/                   # endpoints
    engine/                # parser, prompt builder, output checks
    memory/                # storage, search, summaries, state, jobs
  training/
  tests/
  reports/
  models/                  # versioned .gguf files
  datasets/                # raw/ cleaned/ splits/
  userdata/                # everything of mine
    characters/<id>/       # character.json, images/
    players/<id>/          # profile.json, images/
    stories/<id>/          # story.json, lorebook.json, images/
    mimir.db
    backups/
```

## Rules
- **Definitions** (characters, players, stories, lorebooks) live in JSON files. **Play data** lives in `mimir.db`. Each fact has one master copy
- IDs are generated and never change. Never build paths from names or uploaded filenames
- Every JSON file and the database have a schema version, with migrations
- Write JSON atomically (temporary file, then rename)
- A definition used by a chat is archived, not deleted
- Portraits: `neutral`, `happy`, `angry`, `sad`; only `neutral` is needed

## character.json
```json
{
  "schema_version": 1,
  "id": "chr_a1b2",
  "name": "Namgung Jinyun",
  "short_name": "Jinyun",
  "age": 27,
  "gender": "male",
  "affiliation": "Namgung Family",
  "rank": "Peak",
  "summary": "one line, used when the character is not in the scene",
  "appearance": "",
  "personality": "",
  "speaking_style": "",
  "backstory": "",
  "goals": "",
  "secrets": "",
  "example_lines": [],
  "greeting": ""
}
```

## profile.json (my character)
`schema_version`, `id`, `name`, `age`, `gender`, `appearance`, `abilities`, `skills`, `background`

## story.json
```json
{
  "schema_version": 1,
  "id": "sty_c3d4",
  "mode": "story",
  "title": "",
  "setting": "",
  "rules": "",
  "tone": "",
  "opening_scene": "",
  "character_ids": ["chr_a1b2"],
  "player_roles": {"chr_a1b2": "Elder Brother"},
  "panel_fields": [
    {"key": "date", "label": "Date", "start": ""},
    {"key": "martial_arts", "label": "Martial Arts", "start": "-"}
  ]
}
```
Character mode uses `"mode": "character"` with exactly one ID.

## lorebook.json
Entries: `id`, `keywords`, `text`, `always_on`, `known_by` (character IDs or "everyone")

## Database
| Table | Columns |
|---|---|
| `chats` | id, story_id, player_id, title, active_message_id, created, updated |
| `messages` | id, chat_id, parent_id, client_message_id, role, raw_text, blocks_json, model_version, status, created |
| `message_versions` | message_id, old_text, replaced_at |
| `memories` | id, chat_id, source_message_id, text, known_by, importance, pinned, supersedes_id |
| `state_changes` | id, chat_id, source_message_id, key, value |
| `relationships` | id, chat_id, source_message_id, from_id, to_id, mood, label, reason |
| `summaries` | id, chat_id, up_to_message_id, text |
| `side_notes` | id, chat_id, source_message_id, text, active |
| `jobs` | id, chat_id, message_id, type, status, attempts, error |
| `ratings` | message_id, score, note |

- `present` (which characters are in the scene) is a state key. Knowledge tracking depends on it
- `parent_id` gives branching. Derived data counts only if its source message is on the active branch. A null source means I made it by hand
- A changed fact adds a new memory with `supersedes_id`, so undoing it restores the old one
- Regenerate: new sibling message
- Edit the latest message: new sibling
- Edit an older message: change it in place, keep the old text in `message_versions`, recompute data derived from it and rebuild affected summaries
