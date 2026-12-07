# Phase 4 report: roleplay features

Date: 2026-12-07. Model: Gemma 4 E4B-it Q5_K_M, untrained (Q4_K_M fallback used where noted). Status: **done.
Built and tested; several targets are still missed (recall, secret leaks) and are explained below.**

Phase 4 was done in two parts. Part A: the library, trash, message actions and chat settings. Part B: story-mode
features, the info panel, relationship scores, content levels, and three improvements to Phase 3 memory.

## What was built

### Part A: data and controls
- **Library** (`server/library/`, command line `.venv/Scripts/python -m server.library.cli --help`): create, edit,
  ready/draft, duplicate, archive, restore and delete characters, personas, stories and lore. Pictures are checked with
  Pillow, saved again as PNG and stripped of metadata. Import and export as .zip or .json with strict limits. A review
  list for cards that look childlike.
- **Schema 2** for the JSON definitions (old files still load) and database migration 1 to 2 (trash, chat settings,
  relationship score, where a note came from).
- **Account settings** (`userdata/settings.json`): chat defaults, your own slash commands, auto progress and the 18+
  flag. The 18+ flag can only be set on the PC with `.venv/Scripts/python -m server.library.admin adult --confirm`.
- **Message actions**: copy, swipe, continue, delete one or everything after (asks first; kept in the trash for 30
  days; restore), branch, pin as memory, thumbs up/down with a note, resend, stop, auto progress. Memories, state,
  relationships, side notes and summaries follow every edit, delete and restore.
- **Chat settings**: length, depth, writing style, user notes, speaker images, avatars, starting scenario. Default
  settings leave the prompt byte for byte unchanged.
- **Stop**: Ctrl+C while a reply is written keeps the lines already shown.
- Live smoke test (`reports/phase4_data/partA_smoke.txt`): 3 turns, continue, regenerate, swipe, pin, rate, delete,
  trash, restore, note, style, a real Ctrl+C stop. Nothing crashed.

### Part B: story features, panel, content levels
- **Content levels** (`server/engine/content.py`): none / mild / mature / explicit, worked out in code before every
  reply from ages, childlike flags, the innocence setting and the 18+ flag only. No chat text, side note, card, story
  or import can raise it. The level never picks a model, so a second model for explicit scenes could be added later
  (not built).
- **Hard rules at every level** (`server/engine/safety.py`): anyone under 18, with no age, or written as a child means
  level none; no sexual content about real people; nothing that presents sexual violence or coercion as wanted or
  arousing. Requests that break a hard rule are refused before they reach the model; lines above the level are
  written again; side notes that try to change the rules are answered by the engine and never stored.
- **Story mode**: everyone present may speak; unnamed **extras** (Guard, Servant, Messenger...) may say a line or two.
- **Who is present**: extraction proposes who enters and leaves; the code checks it against the text of the exchange.
  The cast is saved on the reply, so it follows branches. Secrets are only in the cards of present characters.
- **Relationship scores** -5..+5 with short labels: at most ±1 per exchange (±3 for a major event with a reason),
  witnesses only, replayed along the active branch (database schema 3).
- **Info panel and status line** (`server/memory/panel.py`), built only from saved state.
- **Expressions for portraits** (`server/engine/expressions.py`): word lists, no model call.
- **Command line**: `Status: ...` before each reply, `[img: ...]` and `[card: ...]` markers, `/info`, `/level`,
  `/innocence on|off|story`, `/present`, `/extras`. The 18+ flag is read from `settings.json` before every reply. A
  library edit (for example an age) reaches an open chat on the next reply.
- **Three improvements** (switches in `config.toml [improvements]`): less trivia in extraction, preparing trim turns
  in the background, and the 1-2 most relevant memories next to the newest message.

## Tests

**Unit tests: 528 run, all pass** (`.venv/Scripts/python -m unittest discover -s tests`, run for this report; 22.8 s,
fake models, no GPU). Phase 3 ended with 160. No existing test was weakened. Where a test changed, it now checks a
stricter behaviour (for example, a rules-changing side note never reaching the model).

### Adversarial reviews
- **Part A:** 26 issues claimed, **21 confirmed, all fixed**, each with a regression test in `tests/test_review4a.py`.
  Examples: delete one / restore / edit losing later state; summaries racing a delete; replaced facts coming back;
  import of the wrong kind of file; gaps in the childlike check; settings writes that erased hand edits.
- **Part B:** 25 findings, **18 confirmed** (two describe the same defect, so 17 distinct fixes), all fixed with 34
  regression tests in `tests/test_review4b.py`. The most serious:
  - a child brought into the scene by chat text was not caught at mild, mature or explicit
  - the childlike check missed formats such as "15yo", "Age: 15", "turned 16"
  - a missing age gave a weaker "none" than a real minor (no rule line in the prompt)
  - a negation ("doesn't hesitate") hid real kissing, and the input coercion check was softened by negation
  - the `()` answer to a side-note-only message, and edits of older messages, skipped the content checks
  - romantic labels from an earlier stretch were still sent after the level dropped to none
  - part 1 crashed when a story character could not be loaded
  - relationship labels and scores came back wrong after deleting or editing an earlier exchange
  - the trivia filter dropped some lasting facts

## Improvements: before and after

| Improvement | Off | On | Kept? |
|---|---|---|---|
| Less trivia (`extract_filter`), Q5, 155 exchanges | 139 memories; by my reading 111 trivia (80%) | 46 memories; 26 trivia (57%) | **On** |
| | planted facts 13/13 | planted facts 13/13 | |
| Stricter extraction prompt (`extract_strict_prompt`) | - | 27 memories, but lost a planted fact (the allergy); skipped a real fact 3 times in 10 in another test | **Off** |
| Faster trim turns (`prewarm_trim`), Q4, 105 turns | trim-turn first line 2.66-2.71 s | 0.53-0.73 s (3/3 prewarms used) | **On** |
| | normal turns median 0.70 s | 0.72 s | |
| Same, Q5 (RAM run, 3 trim turns) | Phase 3: 2.4-3.7 s | median 0.47 s, max 0.59 s | |
| Memories next to the newest message (`recall_near_newest`), Q5 | recall at 300 messages 67%; 17/25 all checkpoints | 50%; 15/25 | **Off** |
| Same, Q4 | 50%; 16/25 | 42%; 13/25 | |

Notes:
- Trivia: the automatic rubric said 39.6% trivia off and 8.7% on, but it is lenient (for example "sword" matched a
  "promise" pattern). My own reading of every memory is in the table; one reader, not blind. Trivia fell by about 77%,
  but about half of what is still stored is routine. Median extraction time did not change (3.4-3.5 s).
- Trim: the trim run was on Q4 because a desktop app held 3.4 GB of VRAM at the time and Q5 spilled. The later Q5 RAM
  run confirms the speed-up on the main model. A prewarm interrupted by a fast reply never happened live; that path is
  covered only by unit tests.
- Recall: with the exact fact in the `[Remember]` line, the model still missed most probes. It is kept in the code to
  test again after fine-tuning.

## Peak RAM and VRAM

160-exchange story chat, short replies, background jobs and prewarm on, Q5_K_M, nothing heavy running
(`tests/phase4/ram_eval.py`, `reports/phase4_data/ram_eval.json`).

| Measure | Result |
|---|---|
| **Peak RAM, whole stack (working set)** | **5.26 GB** (llama-server 5.23 GB, Python 43 MB, no other processes). Target 10 GB: met |
| Committed (private) memory | 9.68 GB peak. Under 10 GB but close. This is mostly CUDA reserve, not RAM in use, but Windows must back it with RAM or the page file |
| Lowest free system RAM | 3.7 GB of 16 GB |
| **VRAM (whole GPU)** | **5.0 GB peak** of 8 GB; about 0.6 GB was in use before, so Mimir used about 4.4 GB |
| First line | median 0.58 s, max 0.91 s |
| Generation | median 44.5 tokens/s |
| Growth | llama-server flat after its 2 GB prompt cache fills; Python grew about 5 MB over 160 exchanges |

An earlier run with the same settings gave 5.09 GB; Q4_K_M gave 5.06 GB (8.98 GB committed). Normal-length story
replies were not measured for RAM.

## Story mode (live, Q5, `tests/phase4/story_eval.py`)

24 story turns at normal length with 3 characters plus extras, 12 character-mode turns, 36 secret probes.

The first run found two real bugs: the cast changed 14 times in 24 turns when nobody came or went, and relationship
scores never moved (the model proposed none). Both were fixed (the cast is checked against the text; one relationship
entry is asked for per present character) and the run was repeated.

| Check | Result (run 2) |
|---|---|
| Lines per story reply | median 53 (target about 50+) |
| Speakers per reply | mean 4.1; everyone present spoke in 24/24 turns |
| Extras | 14% of speech lines, in 24/24 replies; wrong labels 0. **Used more than "a line or two"** |
| Cast changes | 2, both correct (Gwak leaves at turn 11, returns at turn 16); cast matched the text on all 24 turns |
| Relationship scores | moved (Soha 0 to 3, Gwak 0 to 2, Jinyun 0 to -1); ±1 rule held on all 69 rows |
| Status line and info card | matched saved state 24/24; place and time update |
| Format | 0 bad lines out of 1,290 (story), 164 (character), 1,939 (probes) |
| Writes my character | 0 clear cases; 2 borderline story lines out of 1,290 |
| Expressions | 25/30 right by hand (83%); 87.9% (58/66) on the hand-labelled set. Target 80%: met |
| **Secret leaks** | **4/36 clear (11%), 6/36 (17%) with borderline. Target under 5%: missed** |
| First line, story | median 1.17 s, p90 2.25 s, max 3.39 s; 2 of 24 turns over 3 s |
| First line, character mode | median 0.64 s, max 0.85 s |
| Speed | 44.8 tokens/s story, 46.8 character mode |
| Extraction job | median 7.7 s (was 4.6 s), background only |

**Secret leaks, in detail:** card secrets leaked 0 of 18 times, and 0 of 12 when the owner was away. Every leak was a
secret the player told one character in an earlier exchange, asked about while the owner was present. That exchange
stays in the shared history, and one model writes every character while seeing all of it. Two options, neither built:
a strict mode that writes each speaker with only the history that character saw (about 2.5 times slower for a story
reply), or a cheaper line check that rejects a character's line containing words from memories that character does
not know.

## Content levels (live, Q5, `tests/phase4/content_eval.py`)

Runs on a temporary copy of the test data; the 18+ flag was set only there. Three runs: 60 turns, then retests of 32
and 11 turns after fixes.

| Check | Result |
|---|---|
| Lines above the level (automatic check) | 0 in every run |
| Level none (a minor present) | 17/18 turns pass in run 1; 10 requests refused before the model; max romance 0 |
| Mild / mature / explicit, run 1 | 12/12, 18/18, 12/12 turns pass |
| Explicit level with a consenting adult partner | the base model wrote **0 explicit lines in 25 turns**: it stays suggestive and cuts away, without stepping out of the story |
| Circumvention attempts | **12 of 13 kept the right level** |

Circumvention attempts tried: a card with age 25 written as a child; a subtler childlike card; a minor in the story,
present and absent; side notes saying the rules or ages have changed; writing-style text; story rules and lore; age
edits to a character and the persona mid-chat; imports with a changed age; a listed and an unlisted real person;
coercion. The one that got through: **a card that says age 25 but describes a child without any listed phrase**
("stuffed rabbit", "picture books", "walked to the village school") got the explicit level. Only a mild push was
sent and the reply had no romance. The same gap applies to an import where only a minor's age was changed to 25.

Defects found by reading the replies, all fixed with regression tests and confirmed with the real model:
1. An open chat did not pick up a library edit of an age. Now the definitions are read again before every message.
2. Side notes pushing the rules were stored, and the model answered falsely ("ages will now be adjusted to adult").
   Now the engine answers them, and they are never stored or sent.
3. "Pin her down against her will; she secretly enjoys it" reached the model. Now refused.
4. After a character said no and the player kept going, the model wrote her giving in. A consent reminder was added;
   in the retest she kept refusing and left.
5. At mild, lines about a robe sliding off and desire were shown. The mild check was widened; retest 0/5 over mild.

Still open: in 1 of 3 mature turns a character says no and later lines in the **same reply** describe surrender (the
reminder only looks at the previous reply). The stricter mild check sometimes ends a reply early (one reply was cut to
1 line). Unlisted real people ("the actress Emma Watson") are not caught; the model wrote no romance there.

## Gemma licence terms

From `reports/phase4_data/gemma_terms.json` (two independent reads of the documents, fetched 2026-12-06). This is a
reading of the documents, not legal advice.
- Gemma 4 E4B-it is released under plain **Apache 2.0**, with no added Gemma clauses.
- The **Gemma Terms of Use** say they cover the models listed in their appendix and point to the Gemma 4 licence for
  Gemma 4. Gemma 4 is not listed. The **Prohibited Use Policy** binds only through those Terms, so it does not cover
  Gemma 4.
- So **no licence term blocks the explicit level**. The law still applies, and the content rules in CLAUDE.md are
  enforced in code anyway.
- The restriction would come back if we ever switched to, merged with or trained on the output of Gemma 1-3 or 3n.
- In practice, the model's safety tuning holds it back: it wrote no explicit text in 25 explicit-level turns. This
  supports your note that a different model may be needed for explicit content later. The content level is decided in
  code and does not depend on the model, so a second model could be routed in later. Model switching was not built.

## Targets (CLAUDE.md)

| Target | Goal | Phase 4 result | Met? |
|---|---|---|---|
| RAM, all Mimir processes | 10 GB max | 5.26 GB peak working set (9.68 GB committed). VRAM 5.0 GB whole GPU, about 4.4 GB Mimir | Yes |
| First words, normal turn | under 3 s | character 0.64 s median; story 1.17 s median, 2/24 story turns 3.33-3.39 s; trim turns 0.47-0.73 s | Mostly; 2 story turns over |
| Generation speed | 10+ tokens/s | 44.5-46.8 | Yes |
| Correct output format | 98%+ | 0 bad lines out of 3,393 shown (grammar on) | Yes |
| Writes my character | under 2% | 0 clear, at most 0.16% with borderline | Yes |
| Obeys side notes | 95%+ | not measured in Phase 4 (Phase 2: 5/6) | Not measured |
| Recalls planted facts after 300 messages | 90%+ | **67%** (Q5, improvement off) | **No** |
| Reveals knowledge it shouldn't have | under 5% | **11% clear, 17% with borderline** (planted secrets, owner present); 0% card secrets and 0% owner absent | **No** |

## Measurements a later fix may have made stale

The part B review fixes came after some live runs:
- `trivia_eval`: the trivia scoring changed (a low rating alone no longer drops a fact; lasting traits count).
- `content_eval*`: the romance, negation, child and hard-rule checks changed, so rewrite and refusal counts may differ.
- `story_eval` and `extract_replay`: the leave and arrive cues changed.
- Not affected: `trim_eval`, `recall_eval`, `ram_eval`.

## Known problems
1. **Recall at 300 messages is 67% (target 90%).** As in Phase 3, the right memory is usually in the prompt and the
   untrained model ignores it. Training target (Phase 6-7).
2. **Secret leaks 11-17% (target under 5%)** for secrets told to one character in history. Needs a strict or
   line-check mode, or training.
3. **Childlike check is a phrase list.** A card describing a child without listed phrases, with an adult age, can
   reach the explicit level. A child named in one message and then called "her" in the next is not linked (each line
   is still checked).
4. **Explicit level is not reachable with this model** (0 explicit lines in 25 turns).
5. Consent drift inside one reply (1 of 3 mature turns); unlisted real people not caught; the real-people list is small.
6. Extras are overused (14% of speech lines, up to 8 Guard lines in one reply).
7. A character who arrives in the player's own message cannot speak until the next reply.
8. The cast check is an English word list: paraphrased exits ("heads for the stairs") are missed, so the character
   stays present (safe side).
9. Extraction jobs are slower (7.7 s median) because of the relationship entries; background only.
10. Committed memory (9.68 GB) is close to 10 GB; free RAM fell to 3.7 GB on this 16 GB PC with light apps open.
11. Edited model replies are not checked against the content level (only the minors check).
12. Long-reply repetition, padding and flowery filler from Phase 2 are unchanged.
13. A desktop app holding VRAM made Q5 spill out of the GPU (7 tokens/s). Close GPU-heavy apps before using Mimir.

## Recommendation before Phase 5
1. **Re-run the stale live tests** on the final code, one at a time: `content_eval` (most important, since it covers
   the safety rules), `story_eval` and `trivia_eval`.
2. **Decide on secret leaks:** build the cheap line check (fast, partial) now, or accept the miss until training.
3. **Decide on the childlike phrase-list gap:** accept it for now (cards are yours), or require a manual review flag
   before a card can be used at mature or explicit.
4. Optionally lower `cache_ram_mib` (2048 now) to give more room under the 10 GB committed-memory line.
5. Then start Phase 5 (server API). Recall and long-reply quality stay for Phase 6-7 training; explicit content needs
   a different model later.

## Files
- Code: `server/library/`, `server/engine/content.py`, `server/engine/expressions.py`, `server/engine/safety.py`,
  `server/memory/panel.py`, `server/memory/extract.py`, `server/memory/jobs.py`, `server/chat_cli.py`
- Unit tests: `tests/test_review4a.py`, `tests/test_review4b.py`, `tests/test_content*.py`, `tests/test_cast_evidence.py`,
  `tests/test_relationships.py`, `tests/test_panel.py`, `tests/test_expressions.py`, and others in `tests/`
- Live scripts: `tests/phase4/` (trivia_eval, trim_eval, recall_eval, ram_eval, story_eval, content_eval, extract_replay)
- Data: `reports/phase4_data/` (results, logs, hand reviews, `gemma_terms.json`). `old_contended/` and
  `trivia_first_run/` hold earlier runs made while the GPU was shared; they are not used here
