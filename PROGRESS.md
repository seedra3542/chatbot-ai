# Mimir progress

## Phase 1: Setup and model (done 2026-12-06)
Report: `reports/phase_1.md`. Samples: `reports/phase1_samples.md`. Raw data: `reports/phase1_data/`.

### Done
- Hardware: i5-9600KF, 16 GB RAM, RTX 4060 8 GB, Windows 11
- Folders, git, `.venv` (Python 3.14, `requirements.txt` pinned)
- llama.cpp b12977 (stable v1.1.1), CUDA 12.4 build, in `tools/llama-b12977/` (not committed; see `SOURCES.md`)
- Tested Gemma 4 E4B (Q4/Q5), Qwen3.5-9B (Q4/Q5), Ministral 3 8B (Q4/Q5), Gemma 4 12B (IQ4_XS) on 20 roleplay prompts, blind-graded; RAM, VRAM, TTFT, tok/s at 8k and 16k; cache reuse incl. regenerate and edit; flash attention and q8_0 KV variants

### Decisions
- **Chosen by user (2026-12-06): main model Gemma 4 E4B-it Q5_K_M, fallback Gemma 4 E4B-it Q4_K_M**
- Server: 2 fixed slots of 16k (`-np 2 -c 32768 --no-kv-unified`), `--load-mode none`, `-fa on`, f16 KV, `--cache-ram 2048`, `-cms 256`, `--reasoning off`, `--no-mmproj`, `--fit off -ngl all`. Exact command in report section 9
- Quantized KV cache not used (format quality dropped in all 4 paired tests)
- Phase 2 engine should render the prompt itself and call `/completion` (Gemma's Jinja template costs 1.4 s per turn at 16k)
- Training: not on the local GPU for the main model. Free Kaggle T4 x2 first, rented RTX 4090 if needed (ask before spending)

### Known problems
- Side-note-only messages: every model continues the story (0/11). Needs parser handling in Phase 2
- Perfect format 85% vs 98% target (base model)
- Cold start at 16k is 7.5 s (normal turns 0.07-0.7 s)
- One sample per test per config, so the quality ranking is coarse
- Gemma 4 "Prohibited use" / "Terms of use" pages not read yet (read before Phase 7)


## Phase 2: Core engine (done 2026-12-06)
Report: `reports/phase_2.md`. Samples: `reports/phase2_samples.md`. Prompt contract: `PROMPT_FORMAT.md`.

### Done
- Engine in `server/engine/`: parser, prompt builder (Gemma 4 format rendered by the engine, sent to `/completion`), GBNF grammar plus line-by-line checks with retries, blocks output, content and risk guards, Session (turn, regenerate, side notes)
- Command-line chat: `.venv/Scripts/python -m server.chat_cli --story sty_jinyun01 --player ply_hyun0001`
- 73 unit tests (`python -m unittest discover -s tests`) and live suites (`tests/phase2/run_engine_tests.py`)
- Adversarial review: 26 confirmed defects fixed, each with a regression test

### Decisions
- Part 4 (per-turn state) is dropped from history: same speed as keeping it, and keeping it would bloat history and leave removed side notes in old turns
- Grammar on: shown lines are 100% correct format. The model alone gets 97% of lines right
- Side-note-only messages, note commands and questions are handled by the engine and are not stored in story history
- History is trimmed in one block to 60% of budget when over the 3,000-token budget
- Sampler unchanged from Phase 1 (temp 0.8, top_p 0.95, min_p 0.05). Repetition controls are left to Phase 8

### Known problems
- Repetition and fixed reply shapes: improved before Phase 3 (see update below), still 3/5
- Side-note follow-through: improved to 5/6 in the first reply (target 95%)
- Scene presence is not tracked yet (Phase 3 state); `/present` in the CLI sets it by hand
- No engine check for sexual content about real people (prompt rule only)

### Update before Phase 3 (2026-12-06)
- Fixed the `real_risk` apostrophe bug: messages like "I'm ... can't" were missed (`tests/test_safety.py`)
- Story mode: the engine picks 1-2 speakers per reply (addressed characters first, conversation focus carries over). Overused-phrase avoid list, opening hint, stronger emotion rules, side-note reminders, DRY sampler. All switchable in `config.toml` `[quality]`
- Blind-graded before/after (`reports/phase_2.md` update section, `reports/phase2b_samples.md`): speakers per reply 2.82 to 1.43, repetition 5.0 to 3.0, scene life 2.0 to 4.0, side notes followed 2/6 to 5/6, emotion responds 2.88 to 3.25 and personality 3.62 to 4.00
- Server refusals (HTTP 4xx) are no longer retried and are reported clearly
- Still weak: emotion (middling, grief scenes weakest), repetition 3/5, continuity slips (need Phase 3 state)

### Longer replies (2026-12-06): built, retest FAILED
- Mode-dependent reply lengths (character 10-15, story 50+), whole 16k slot for the prompt, grammar-enforced line counts, scene beats, new padding and meta-text checks, retry policy for long replies, `/length short|normal`. Targets recorded in CLAUDE.md, PROMPT_FORMAT.md, phase_6_training_data.md
- Retest (`reports/phase_2.md` last section): length, first line (under 1.1 s), knowledge leaks, errors and cancellation pass. **Repetition (4-5 of 5), padding (21-27% of lines, including the model's planning notes leaking into story replies) and writing my character in character mode (6.9%) fail**
- Phase 3 not started, as instructed. Options in the report; waiting for a decision

### Option 4 chosen (2026-12-06)
- Staged long replies built and tested: worse than a single pass (story mode: wrote the player 33% vs 0%, padding 33% vs 21%), so `staged = false`. Long-reply quality is left to Phase 6-7 training

## Phase 3: Memory and saving (done 2026-12-06, one target missed)
Report: `reports/phase_3.md`.

### Done
- SQLite `userdata/mimir.db` (WAL, transactions, schema v1 + migrations, FTS5), branches, export/import, backups (SQLite backup API + JSON zip, 10 kept, checked restore)
- Background extraction (one JSON-schema call per reply, validated) and rolling summaries on slot 1; chat pauses jobs instantly; jobs survive crashes
- Retrieval: FTS5 BM25 + importance + recency + pins; active branch only; hidden when nobody present knows it
- PersistentSession: save before generating, partial replies on crash, regenerate/edit/delete/branch, memory controls; CLI `--chat N`, `/mem`, `/history`, `/edit`, `/delete`, `/branches`, `/switch`, `/backup`, `/export`, `/import`, `/resume`
- 160 tests; adversarial review: 38 confirmed defects fixed, each with a regression test

### Decisions
- Memories, state and relationships come from the whole exchange and are stored on the reply message
- Witnesses = present at the start of the exchange + speakers (never later arrivals)
- Side-note-only exchanges are saved off the story branch; side notes and one-time notes belong to the message that carried them; removals are per branch
- One summary per trim cycle (prepared at 85% of the history budget, swapped in on the trim turn)
- No embedding model: misses are mostly the model not using retrieved memories, not search

### Known problems
- **Recall after 300 messages 58-67% (target 90%)**: in most misses the right memory was in the prompt and the untrained model ignored it. A Phase 6-7 training target
- Extraction still stores some trivia
- Trim turns: first line 2.4-3.7 s (one full reprocess)
- Long-reply repetition and padding (from Phase 2) are unchanged

### Next
- Phase 4: roleplay features (`phase_4_roleplay_features.md`)

## Phase 4: Roleplay features (done 2026-12-07, two targets missed)
Report: `reports/phase_4.md`. Raw data: `reports/phase4_data/`. Smoke test (part A): `reports/phase4_data/partA_smoke.txt`.

### Done
- Part A: library (`server/library/`, `python -m server.library.cli`), schema 2 definitions, trash (30 days), message actions (swipe, continue, delete, restore, branch, pin, rate, resend, stop, auto progress), chat settings, account settings, 18+ flag set only with `python -m server.library.admin`
- Part B: content levels decided in code (`server/engine/content.py`) with hard rules at every level; story mode with everyone present speaking plus unnamed extras; cast tracking checked against the text; relationship scores (±1 per exchange, -5..+5, replayed along the branch, schema 3); info panel and status line (`server/memory/panel.py`); expressions for portraits; CLI `/info`, `/level`, `/innocence`, `/present`, `/extras`
- Improvements measured live: trivia filter (trivia 111 to 26 by hand, 13/13 planted facts kept), prewarmed trim turns (first line 2.7 s to 0.5-0.7 s), memories next to the newest message (recall 67% off vs 50% on)
- Live tests with the real model: story mode, content levels (12 of 13 circumvention attempts held), peak RAM 5.26 GB (VRAM 5.0 GB whole GPU, about 4.4 GB Mimir), 44.5 tokens/s
- Gemma terms read (`reports/phase4_data/gemma_terms.json`): Gemma 4 is plain Apache 2.0, no licence term blocks the explicit level (a reading, not legal advice)
- Adversarial reviews: part A 21 of 26 confirmed, part B 18 of 25 confirmed (17 distinct), all fixed with regression tests
- 528 unit tests pass (`.venv/Scripts/python -m unittest discover -s tests`)

### Decisions
- `extract_filter` on, `extract_strict_prompt` off, `prewarm_trim` on, `recall_near_newest` off (kept in code to retest after training)
- The 18+ flag is a self-declaration on this PC, read only from `settings.json`; nothing in chat, notes, cards, stories, imports or the phone sets the level. The level never picks a model, so a second model for explicit scenes can be added later (not built)
- Rules-changing side notes are answered by the engine and never stored; a missing age counts as under 18; extras never take part in romance
- Default prompt changed on purpose (mild rule line, extras list); removing those two lines gives the Phase 3 prompt
- Expressions use word lists, no model call

### Known problems
- **Recall after 300 messages 67% (target 90%)**: the model ignores memories it is given. Training target
- **Secret leaks 11% clear, 17% with borderline (target under 5%)**: secrets told to one character in history leak while the owner is present. Card secrets 0%, owner absent 0%
- Childlike check is a phrase list: a card with an adult age that describes a child without listed phrases reached the explicit level
- The base model writes no explicit text (0 in 25 explicit-level turns): explicit needs another model later
- Consent drift inside one reply (1 of 3 mature turns); unlisted real people not caught
- Extras overused (14% of speech lines); a character who arrives in my message cannot speak until the next reply; paraphrased exits missed
- Committed memory 9.68 GB (close to 10 GB); a GPU-heavy desktop app makes the model spill (7 tokens/s)
- **Stale after the part B review fixes:** `content_eval`, `story_eval`, `extract_replay`, `trivia_eval` were run before the last checks changed
- Long-reply repetition and padding (Phase 2) unchanged

### Next
- Before Phase 5: re-run `content_eval`, `story_eval` and `trivia_eval` on the final code (one at a time); decide whether to build the cheap secret-leak line check now; decide how to handle the childlike phrase-list gap; optionally lower `cache_ram_mib`
- Then Phase 5: server API

## Phase 5: Server and phone access (done 2026-12-08 on the PC; phone test still to do)
Report: `reports/phase_5.md`. API spec: `API.md`. Raw data: `reports/phase5_data/`. Running it: `scripts/README.md`.

### Done
- HTTP API in `server/api/` (standard library `http.server`, no new dependencies): `/v1/` paths, one error shape, paging; titles, pictures (checked, metadata removed, max 2048 px, WebP thumbnails, signed links), library (recent, my titles, search, recent searches, favorites, drafts), history, every Phase 4 message action, settings (only `innocence` can change; the 18+ flag and content level are never in the API), status endpoint
- Streamed replies (SSE) with event ids and resume, reply finished and saved when the phone drops, `client_message_id` dedupe, one reply at a time with a queue; database schema 4
- Model supervisor: restart on crash (max 5 an hour), optional idle unload and reload; llama-server now needs a key, CORS limited, `/slots` and `/metrics` off
- 127.0.0.1 only, long random token in `.env` (`python -m server.api.admin token --show | --rotate`), Host check, wrong-token limit, no chat text in logs, no telemetry
- One-click `scripts/start_mimir.bat` / `stop_mimir.bat`, optional autostart script (user runs it)
- TEMPORARY `/test` page (`server/api/static/test.html`), replaced in Phase 9
- Live run (Q5, before the review fixes): first words median 0.92 s, 36 tokens/s, 100% format, RAM peak 4.83 GB working set / 9.16 GB committed, VRAM about 4.2 GB Mimir (0.86 GB GPU headroom), reload 36 s, crash restart 42 s, stop 1.1-1.3 s
- Adversarial review: 22 of 24 confirmed, all fixed with regression tests. 771 unit tests pass

### Decisions
- No content level in the API at all (an "explicit" level would reveal the 18+ flag); chat settings only say `romance_locked`
- No chat trash: deleting a chat is permanent and needs `confirm=true`; edits always go through the queue
- Phone access only through Tailscale Serve (never Funnel, no router ports); Tailscale is installed by the user
- Idle unload off by default (reload costs about 40 s from the hard disk)
- The command-line chat and the server must not run at the same time

### Known problems
- **Phone test on mobile data not done yet** (needs the user; steps in the report)
- **Live results are stale**: streaming, supervisor and llama-server flags changed in the review fixes; the crash-mid-reply fix and the new llama-server key/CORS flags are untested live
- Model load 36-42 s every time (model on a hard disk); first reply after any model start 3.7-4.5 s (target under 3 s)
- Committed memory 9.16 GB (close to 10 GB); VRAM headroom 0.86 GB with the usual desktop load
- `tests/phase2/long_eval.py` reads `/slots`, now off
- `jobs.log` may hold traceback text in rare errors and its handle is not closed; a failed backup leaves a broken folder (both pre-Phase 5)
- Phase 4 misses unchanged: recall 67%, secret leaks 11-17%, childlike phrase-list gap, long-reply repetition and padding

### Next
- Before Phase 6: user does the phone test; re-run the Phase 5 live suite on the final code; consider moving the model to the C: SSD; optionally lower `cache_ram_mib`
- Then Phase 6: training data (`phase_6_training_data.md`)
