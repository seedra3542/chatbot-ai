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
