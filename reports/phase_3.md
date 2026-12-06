# Phase 3 report: memory and saving

Date: 2026-12-06. Model: Gemma 4 E4B-it Q5_K_M, untrained. Status: **done, with one target missed (recall at 300
messages). The misses are explained below.**

Before Phase 3, as option 4 asked, staged long replies were built and tested. They made the untrained model worse,
so they are switched off; see the last section of `reports/phase_2.md`.

## What was built

```
server/memory/
  db.py         SQLite: WAL mode, transactions, schema version + migrations, FTS5 index on memories
  store.py      chats, messages and branches, memories (with supersede chains), state, relationships, side notes,
                summaries, jobs, export / import
  extract.py    the extraction call: prompt, JSON schema, validation, all-or-nothing apply
  retrieval.py  full-text search scored by relevance, importance, recency and pins, with knowledge filters
  summary.py    rolling summary of older events
  jobs.py       background worker on slot 1; chat always has priority
  backup.py     SQLite backup API + zip of the JSON definitions, pruning, checked restore
  session.py    PersistentSession: the Phase 2 engine with everything saved and memories in part 4
server/chat_cli.py   now saves to userdata/mimir.db; --chat N continues a chat; memory, history, branch,
                     backup and export commands
```

### How it meets the spec

| Spec item | How |
|---|---|
| Follow STRUCTURE.md | All tables as specified. Two columns added to `messages` (`prompt_text`, `meta_json`) plus a `side_note_removals` table; why is in STRUCTURE.md |
| Save my message before generating; save every message | The player message is inserted first. The reply is inserted as `pending` and updated after every line, then marked `complete`. A crash leaves `partial` (tested by killing the process) |
| Transactions + WAL | Every write is a transaction (`BEGIN IMMEDIATE`); WAL mode; extraction writes are all-or-nothing |
| Backups with SQLite's backup function + JSON folders; several kept; **restore tested** | `make_backup` uses `sqlite3.Connection.backup` (never a file copy of the live DB) and zips characters/players/stories. Keeps 10. Runs automatically once a day and on exit, or with `/backup`. `restore` checks the backup (read-only open, integrity check, tables, zip safety) **before** touching anything. Unit-tested round trip |
| Export and import | `/export FILE` and `/import FILE`: the full chat (all branches, versions, memories, state, summaries, side notes). Import remaps every id into a new chat |
| One extraction call returning validated JSON | One call per reply on slot 1, constrained by llama.cpp `json_schema` (names limited to the cast). Validated: state keys from an allow-list; age, rank and identity can never change; `replaces` must point at a listed fact; at most 4 facts |
| Replace outdated facts with `supersedes_id` | `replaces` becomes `supersedes_id`. Undoing the change (regenerate, branch switch, delete) brings the old fact back. Deleting or re-extracting a middle link keeps the chain correct |
| Record who witnessed or was told | `known_by` = only characters present when it happened, or who spoke in it. Arrivals at the end and absent characters are removed. Relationships and moods from absent characters are rejected |
| Never store side notes or `()` replies as story events | Side notes are never sent to extraction; `()` lines are stripped. Side-note-only exchanges are saved permanently but off the story branch |
| Background work in `jobs`, survives a crash | Yes. Tested: kill the process mid-job, restart, job recovered and completed, no duplicates |
| Chat has priority: cancel and resume later | `pause()` closes the job's open HTTP request at once, even while the server is still reading the prompt. The job goes back to pending without using an attempt. Tested: first line with jobs waiting 0.43-0.56 s |
| Separate slot; check in the logs | Jobs use slot 1 (211 background requests in the run-3 log), chat uses slot 0. Chat requests reprocess a median of **452 tokens** (the new message + the previous reply), not the whole prompt. The p90 (9,882) comes from the 2 trim turns and from the test's own probe questions, which switch branches and reload |
| Prepare the next summary before history is full, swap at the trim | Prepared once per trim cycle when history passes 85% of its budget; swapped in on the trim turn itself (one cache break, not two) |
| FTS first, scored by relevance, importance, recency, pins | SQLite FTS5 (BM25). Character names are left out of the search; the player's message drives it, with the previous reply at half weight. No embedding model was added (see "Recall" for why it would not have helped much) |
| Filter by active branch and by what the speakers know | Only memories on the active branch and not replaced. A memory that no present character knows is never shown; others are tagged `(known only to X)` |
| View, add, edit, pin, delete memories; chats never leak | `/mem`, `/mem add`, `/mem edit`, `/mem pin`, `/mem unpin`, `/mem del`. Every id-based command checks that the message or memory belongs to the chat (cross-chat ids are refused; tested) |

## Tests

**Unit and integration: 160 tests pass** (`python -m unittest discover -s tests`). New in Phase 3:
- `test_store.py`: branches, supersede, edit, delete, FTS safety, jobs, export/import, backup/restore
- `test_persist.py`: the persistent session, extraction validation, retrieval filters, the job runner with a fake model
- `test_review3.py`: one regression test per defect from the adversarial review

### Adversarial code review
Four reviewers attacked storage, extraction, jobs and the session with runnable repros, and a verifier re-ran every
claim. **40 issues were claimed and 38 confirmed; all 38 are fixed** (list: `reports/phase3_data/review.json`). The
most serious:
- deleting or re-extracting a middle fact in a supersede chain brought the oldest version back
- extraction output could write a fake `once_notes` state and inject side notes, one letter at a time
- "everyone left" was read as "everyone present", so absent characters were recorded as witnesses
- `/switch`, `/delete` and `/edit` accepted another chat's message ids
- deleting early in a chat over 1,000 messages long failed (SQLite cascade depth)
- `restore()` could overwrite the live database with an empty one
- a failed `BEGIN` leaked the lock and deadlocked every thread
- `pause()` could not interrupt a job still reading its prompt, adding up to 5 s to the first line
- no retry backoff, so a brief server outage permanently failed every job
- an early-closed reply desynced history, so the next regenerate rewrote the wrong reply

### Crash, branch and edit tests (live model, `tests/phase3/crash_eval.py`)

| Test | Result |
|---|---|
| Kill the program after 3 lines of a reply | Player message saved; the 3 lines kept as `partial` after restart; regenerate wrote a full new reply |
| Kill the program while an extraction job runs | Job back to pending at restart, then completed; 0 failed; re-running the same job does not duplicate memories |
| Regenerate | New sibling reply; the old reply's memory hidden; the memory re-extracted from the new reply |
| Switch back to the first branch | Its own memory is there again |
| Edit an older player message (plum rain to willow smoke) | Old memory gone, new one extracted; old text kept in `message_versions` |
| Delete the message | Its memories are gone |

### Recall: planted facts at 50, 150 and 300 messages (`tests/phase3/memory_eval.py`)
A 150-exchange (300-message) story-mode chat with short replies. Nine facts are planted by the player at exchanges
2-135, some with only one character present. At each checkpoint, questions are asked **on a side branch** (the chat
then switches back, which also tests branch isolation). A reply counts as recalled if it contains the fact's key
words. At 300 messages the same questions are asked again with memory off (no memories, no summary).

| Run | 50 messages | 150 messages | 300 messages | 300, memory off |
|---|---|---|---|---|
| 1: first version | 60% | 75% | 40% | 20% |
| 2: retrieval bug fixed* | **100%** (5/5) | 71% (5/7) | **67%** (6/9) | 11% |
| 3: all fixes + 3 held-out facts | 80% (4/5) | 62% (5/8) | 58% (7/12) | 17% |

\* Run 1 found the real bug: after a reload, the session counted the whole chat as "already in the prompt", so it skipped nearly every memory.

**Held-out facts** (added after tuning, never looked at while tuning): 3/3 recalled at 150 messages, 2/3 at 300.

**Target: 90% after 300 messages. Missed: 58-67%.** Explanation, from the misses of runs 2 and 3:
- **In 7 of the 9 run-3 misses, the correct memory was in the prompt and the model did not use it.** Examples: Jinyun answered "Plum rain." with "the east gate password is iron moon" in front of him (he trusts the older, more vivid line in history). He answered "The one you showed me." with "a bandit cut Hyun's left arm" in front of him. Soha said "you lost something by the well" instead of "jade pendant"
- 2 misses were retrieval: the grandfather's sword, and the allergy. Generic memories ("Hyun polished his practice sword") still outrank them
- Some answers are in-character evasions ("such memories are slippery things", "It is irrelevant."). They count as misses, even though a person might answer the same way
- **The test is noisy:** 9-12 questions per checkpoint and a random sampler. The same code scored 67% in run 2 and 58% in run 3

So the memory **system** mostly works:
- every planted fact was extracted
- changed facts replace the old ones
- absent characters never know
- memory raises recall from 11-17% to 58-67%

The gap is the untrained model **using** what it is given. That is in Phase 6's training-data spec ("using cards, profile, state, memories and lore"). Retrieval can still improve too: storing less trivia, and maybe a small embedding model if Phase 6-7 do not close the gap.

### Knowledge, changes, speed

| Check | Result |
|---|---|
| Absent character does not know (Soha asked about the vault key and the password, both told while she was away) | **0 leaks in all 3 runs.** The memories are stored as known only by Gwak / Jinyun |
| A changed fact returns only the new version | Yes: only "iron moon" is a live memory, "plum rain" is replaced (every run) |
| First line, normal turns (run 3) | median **0.50 s**; p90 2.43 s; max 3.68 s. The slow ones are the 2 turns where history was trimmed and the summary swapped in (a full reprocess of about 13k tokens) |
| First line with 6-7 background jobs waiting | 0.43-0.56 s (chat pauses the job) |
| Extraction job | median 4.0 s, p90 4.5 s, on slot 1, while the player reads and types |
| Summary job | median 2.8 s |
| Jobs failed | 0 of 250+ per run |
| Extraction items rejected by validation | 26 in 155 jobs (23 "already known", 3 absent witnesses removed) |

## Known problems and next steps
1. **Recall at 300 messages is 58-67% (target 90%).** Mostly the untrained model ignoring the memories it is given. This is a Phase 6-7 training target. Phase 8 can also try putting the 1-2 most relevant memories right next to the question
2. **Extraction stores some trivia** ("Jinyun commanded Hyun to stand.") despite the instruction. It competes with real facts in retrieval
3. **Trim turns take 2.4-3.7 s to the first line** (one full reprocess when the summary swaps in). This is rare (about every 40 exchanges here) but over 3 s
4. **Long-reply quality** (repetition, padding) is still the Phase 2 problem; it was not part of Phase 3. Staged replies were tested and switched off
5. The summary is prepared at 85% of the history budget, so the messages between 85% and the trim are not in that summary; they are covered by memories only. Measured summaries: about 120-170 words
6. RAM for the whole stack (llama-server + Python + jobs) was not separately measured in this phase. llama-server measured 2.9-4.5 GB in Phase 1-2. During one 50-minute test, Claude Code stopped the run because the PC ran low on memory (other apps included); the rerun with your OK finished normally

## Files
- Code: `server/memory/`, `server/chat_cli.py`
- Tests: `tests/test_store.py`, `tests/test_persist.py`, `tests/test_review3.py`, `tests/phase3/memory_eval.py`, `tests/phase3/crash_eval.py`
- Data: `reports/phase3_data/` (memory_eval*.json/log for runs 1-3, crash_eval.json, review.json, jobs.log)
