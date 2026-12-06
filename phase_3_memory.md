# Phase 3: Memory and saving

This is the most important phase. Memory lives outside the model.

## Saving
- Follow `STRUCTURE.md`
- Save my message before generating. Save every message permanently
- Use transactions and SQLite WAL mode
- Back up automatically with SQLite's backup function (don't copy a live database file) plus the JSON folders. Keep several backups and **test a restore**
- Export and import

## Memory updates
After a reply, **one** extraction call returns validated JSON: new or changed facts, state, who is present, relationship changes.

- Constrain it with a JSON grammar and reject impossible changes (age or rank changing for no reason)
- Replace outdated facts using `supersedes_id`
- Record who witnessed or was told each fact
- Never store side notes or `()` replies as story events

## Never slow down chatting
- Background work goes in the `jobs` table, so it survives a crash
- Chat always has priority: cancel background work when I send a message and resume later
- Use a separate slot so it doesn't wipe the chat's cache. Check this in the logs
- Prepare the next summary before history is full, then swap it in at the trim

## Retrieval
- SQLite full-text search first, scored by relevance, importance, recency and pins
- Add a tiny embedding model only if tests show search misses things and RAM allows
- Filter by active branch and by what the speakers know

## Controls
I can view, add, edit, pin and delete memories. Chats never leak into each other.

## Tests
- Scripted chats with planted facts, recalled at 50, 150 and 300 messages
- A fact that changed returns only the new version
- Regenerate, edit, delete and branch leave no stale memory
- Kill the program mid-reply and mid-job: nothing lost
- A character who was absent does not know what happened

## Done when
Tests pass or misses are explained, and `reports/phase_3.md` shows recall scores and timings.
