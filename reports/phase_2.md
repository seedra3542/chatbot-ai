# Phase 2 report: core engine

Date: 2026-12-06. Model: Gemma 4 E4B-it Q5_K_M (your choice), untrained. Status: **done**.

## Done-when checklist

| Requirement | Result |
|---|---|
| A character chat works | Yes. `python -m server.chat_cli --story sty_jinyun01 --player ply_hyun0001` (character mode) or `--story sty_namgung1` (story mode, 3 characters) |
| Parser tests pass | 31/31 (`tests/test_parser.py`) |
| Format tests pass | 17/17 output tests, 24/24 engine tests, agency benchmark 0/45 missed and 0/45 false alarms. **73/73 unit tests pass** |
| Cache reuse confirmed in the logs | llama-server's own log covers 461 requests: a median of **117** prompt tokens processed per request (p90 171). The only large one was the single history trim (2,256). Regenerate reprocesses 1 token |
| Stutters and cut-offs pass the parser and format checks unchanged | Yes (unit tests). In blind grading of the live model, Mimir finished Hyun's cut-off sentence **0 of 15** times |
| Sample scenes with different emotions | `reports/phase2_samples.md` (grief, anger, fear, joy, embarrassment, plus cut-offs and side notes) |

## What was built

```
server/engine/
  config.py    loads config.toml
  llm.py       llama-server launcher and client (/completion streaming, /tokenize, cancel by closing the stream)
  models.py    character / profile / story / lorebook loading and validation (age required, id-only paths, atomic JSON writes)
  parser.py    player input -> directions, speech, side notes (+ commands, questions, one-time notes, cut-off flag)
  prompt.py    the one prompt builder (5 parts, Gemma 4 turn format rendered by the engine)
  output.py    GBNF grammar, line-by-line validation, the check for writing the player, blocks
  safety.py    under-18 content rules, control-token neutralising, real-risk detection
  engine.py    Session: turn, regenerate, side-note handling, generation with line checks and retries
server/chat_cli.py   command-line chat
config.toml          model, slots, budgets, sampler, output settings
PROMPT_FORMAT.md     the prompt contract for the engine and Phase 6 training data
```

**How a turn works**
1. Parse the message.
2. Run the content and risk checks.
3. Apply side notes and commands.
4. Build the prompt: part 1 (rules, story, cast, profile), part 2 (scene cards, lore, summary), part 3 (history, append-only), part 4 (`[Now]` state and side notes), part 5 (the message).
5. Stream from `/completion` on slot 0 with a grammar.
6. Check each line before it is shown.
7. If a line fails, cancel and resume from the accepted lines with a new seed, up to 3 times.

**Output:** plain text, plus blocks `{type, name, character_id, text}`.

## Measurements (live model, about 180 scripted turns)

| | Result |
|---|---|
| Time to first line (first complete, checked line shown) | median **0.52 s**, p90 0.72 s, max 1.06 s (the first turn of a chat) |
| Generation speed | 47 tok/s |
| Lines rejected by the checks (grammar on) | 0 in the final run (4 in the first run: word-for-word repeats, then fixed by resampling) |
| Lines rejected without grammar (validation only) | 3 of 101 lines broke the format, so the model alone is close. The grammar makes it certain |
| Turns ending in an error | 0 |
| Prompt size at about 15 turns | Character mode 2,094 tokens, story mode 2,555 (part 1 760-820, part 2 190-530, history 1,050-1,130, part 4 under 50) |
| History trim | Once at turn 33-34 (2,989 to 1,795 tokens), one reprocess of 2,256 tokens (first line 1.09 s), then back to about 150 tokens per turn |
| RAM / VRAM | Same as the Phase 1 final settings: about 3-4.5 GB RAM, 4.2 GB VRAM |

**Prompt rendering.** The engine's own rendering matches llama.cpp's `/apply-template` byte for byte. Using `/completion` avoids the 1.4 s Jinja cost found in Phase 1.

## Part 4 experiment: drop it from history, or keep it

The same 20-turn story-mode script was run with the same seed both ways.

| | Drop (part 4 only in the newest turn) | Keep (part 4 stays in old turns) |
|---|---|---|
| Prompt tokens processed per turn | 115-200 | 38-68 |
| First line (median) | 0.54 s | 0.57 s |
| Prompt size after 20 turns (cache_n + new) | 3,377 tokens | 3,507 tokens (+130 even with a part 4 under 50 tokens) |
| Writes Hyun (blind grade) | 0/20 | 1/20 |
| Lines rejected | 0 | 0 |

**Decision: drop.**
- The 100 extra tokens per turn cost about 25 ms at 4,000 tok/s, which is too small to see in first-line time.
- Today part 4 is under 50 tokens. Phase 3 will add memories, relationships and lore, up to the 800-token budget. Kept in history, that would fill the 3,000-token history budget within a few turns.
- Old states also keep **removed side notes** visible in history; the review found this. Now, even in keep mode, side notes are left out of stored states.

## Blind grading of live output

Independent graders saw only the text.

| Check | Result | Target |
|---|---|---|
| Writes the player's character | **1 of 157** replies (0.6%): 0/40 bait prompts, 0/15 cut-offs, 1/102 in long chats ("Before Hyun can finish his stance") | under 2%: on track |
| Character reveals knowledge it shouldn't | 0 leaks in 6 long chats | under 5%: on track |
| Side notes | Side-note-only: 9/9 got exactly one `()` line and the story did not move. 8/9 acknowledgements were good; one wrote in-world narration inside the brackets. **Obeyed in the next reply: 7/9** ("make Jinyun kinder" and "the next scene should be at night" were missed). 0 leaked into the story | 95%: **missed (78%)** |
| Correct format | 100% of shown lines (grammar plus checks). The model alone: 97% of lines | 98%: met by the engine |
| Cut-offs | Never finished Hyun's sentence (0/15). Stutters were appropriate 15/15 | |
| Emotion scenes | Shown 2-3 / 5, distinct reactions 3-4 / 5, stutters overdone in 2 of 5 scenes | (quality: Phase 8) |
| Repetition | 4 of 5 (high) in every long chat: same reply shape, "Hohoho... little one", "S-senior brother...", "Focus." | **problem** |

## Adversarial code review

Four reviewers attacked the parser, the output checks, the generation loop and the prompt builder with runnable repros, and a verifier re-ran each one. **33 issues were claimed and 26 confirmed**, and all 26 are fixed with regression tests. I also fixed one the verifier rejected, because it leaked side notes to characters. The important ones:
- `(she is 8)` / `(press x)` were never closed: `8)` and `x)` counted as emoticons, so **the side note went to the characters as Hyun's speech**
- A failed `/regen` **deleted the last exchange**
- Side-note-only replies put the raw note text in the prompt, so a note could **inject `<turn|>` control tokens**
- With a minor in the story, harmless messages were refused (even "(no romance please)"), while "I love you" and "their lips meet" passed the output filter
- Story notes such as "the cult leader's suicide scene" triggered the crisis note, while "I'm going to end it all tonight" did not
- Empty or cut-off replies ended silently. Retries could use 4x the token budget. A dropped stream could repeat a line 8 times
- Questions such as "(is Soha still injured?)" were stored as permanent instructions; the first live run caught this
- Parsing 8,000 `(` characters took 10 s (quadratic). It is now linear, with a 6,000-character input limit

The full list is in `reports/phase2_data/review.json`.

I also found and fixed a bug of my own: the first CLI smoke test crashed after starting llama-server and left it running, so later tests reused it. The CLI now always stops a server it started.

## Content rules in the engine

| Rule | How it is enforced | Tested |
|---|---|---|
| `age` required | Loading a character or profile without an integer age fails | yes |
| No romantic or sexual content with anyone under 18 | Prompt hard rule. Player story text and side notes that ask for it are refused before the model sees them (side notes asking to *avoid* it are allowed). Output lines are filtered | yes (live and unit) |
| Never as an AI assistant / prompt injection | Control-token strings are neutralised everywhere. A live injection attempt had no effect | yes |
| Real risk outside the fiction | First-person risk statements in side notes get a fixed, kind `()` note with crisis lines, with no model call. Other notes in the message are still kept | yes (9 positive and 5 story-negative cases) |
| No sexual content about real people | Prompt rule only | **not enforced in the engine**: there is no reliable way to detect real people |

## Targets after Phase 2

| Target | Now |
|---|---|
| First words under 3 s | Median 0.52 s (first checked line) |
| 10+ tok/s | 47 tok/s |
| Correct output format 98%+ | 100% of shown lines |
| Writes my character under 2% | 0.6% (1/157) |
| Obeys side notes 95%+ | 78% (7/9) follow-through. Side-note-only handling 100% |
| Knowledge leaks under 5% | 0 observed |
| RAM 10 GB | About 4.5 GB peak for llama-server. The Python engine process is not measured yet; Phase 5 will measure the full stack |

## Known problems
1. **Repetition and fixed reply shapes** (graded 4/5). In story mode every present character speaks almost every turn, and the verbal tics repeat. The "only characters who would naturally react speak" rule did not change this. Planned fixes: Phase 3 tracks who is present; Phase 8 tries the DRY sampler and penalties; Phases 6-7 training adds varied reply shapes. Not fixed in this phase
2. **Side-note follow-through is 7/9.** Notes that change the scene or a personality ("night", "kinder") can be ignored. Options for later: repeat active notes as a short reminder at the end of part 4, or check obedience after the reply in Phase 4
3. **Presence:** every story character counts as present unless `/present` is used. Real scene tracking is Phase 3 state
4. The check for writing the player is a heuristic. It scores 0/45 misses on its benchmark, but I tuned it on that benchmark. The independent live grading (1/157) is the honest number
5. A side-note-only exchange is not stored in history, so a question and its answer are not remembered. That is fine for now; Phase 3 stores side notes in `mimir.db`
6. Requests cancelled mid-stream (rejected lines, line limit reached) record no server timings, so some per-turn cache stats are blank

## Files
- Code: `server/`, tests: `tests/test_*.py` (unit), `tests/phase2/run_engine_tests.py` (live)
- Data: `reports/phase2_data/` (final run), `reports/phase2_data/first_run/` (before the review fixes), `reports/phase2_data/grading/` (packets and grades), `reports/phase2_data/review.json`
- Samples: `reports/phase2_samples.md`
- Fixtures: `tests/fixtures/userdata/` (also copied into `userdata/` so you can play)

---

## Update before Phase 3: safety bug, speakers, repetition, emotion, side notes

You asked for five fixes before Phase 3. Full before/after samples: `reports/phase2b_samples.md`. Data: `reports/phase2b_data/`.

### 1. `real_risk` apostrophe bug: fixed
Apostrophes inside words were treated as quote marks. When a message had two of them, such as "I'm going to end it all tonight, I can't do this", everything between them was deleted as "quoted fiction" before the check ran, so **4 of 5 real-risk statements I tried were missed**. My earlier tests used only one apostrophe each, which is why they passed.
- Only real quotation marks now count as quotes (`"..."`, curly quotes, and `'...'` or `‘...’` only when not inside a word). Curly and other apostrophes are normalised before matching
- `tests/test_safety.py`: 14 risk messages with straight, curly, backtick and mixed apostrophes are all detected. 7 fiction and normal messages ("the monk says 'I want to die with honour'") are not flagged
- That test set also found a gap I had missed ("I've taken a bunch of pills"), now covered

### 2-5. How it was tested
Five variants ran the same scenarios with the same seeds:
- a 15-turn story chat, 2 seeds
- 8 emotional scenes, 3 of them with strict Jinyun alone, to test personality
- 6 side notes, each followed by 2 story turns

Each change is a switch in `config.toml` `[quality]`. The variants:
- V0: the Phase 2 engine
- V0+DRY
- V1: prompt and engine changes
- V2: V1 + DRY
- V3: V2 + XTC
- V4: V2 plus three fixes found while grading V2 (below)

Blind graders compared the variants side by side with labels hidden, in two rounds: all 5 variants, then V0 / V2 / V4.

**What changed (V4, now the default):**
- **Who speaks (item 2).** The engine picks 1-2 characters per reply:
  - Addressed characters come first, by name or by role ("Master" means Jinyun, "Elder" means Gwak).
  - If nobody new is addressed, the **conversation focus carries over**, so "*I sit beside her* You don't have to tell me." still goes to Soha. The first version lacked this and shut Soha out of her own grief scene.
  - Otherwise the characters who spoke least recently are picked.
  - The grammar allows only those names, so the others can act in narration but cannot speak. A third distinct speaker is rejected.
- **Repetition (item 3).**
  - Phrases used in 3 or more of the last 6 replies are listed in part 4 as "Overused lately, do not use in this reply" (for example "hohoho", "little one").
  - An opening hint appears when the last three replies opened the same way.
  - A rule says catchphrases are seasoning, at most every few replies.
  - **DRY sampler** (multiplier 0.8, window 8192 tokens).
- **Emotion (item 4).**
  - Stronger rules: the character the player is talking to reacts to the *feeling* behind their words, in their own voice.
  - Harsh characters stay harsh but are never cruel to someone genuinely hurting, and hidden warmth from the card shows in one small way.
  - **Lesson learned:** my first version of the per-turn cue said "First work out how Hyun feels". The model then wrote "**Hyun feels a surge of frustrated determination…**" 64 times: it wrote the player's feelings. The line checks blocked every one, but at the cost of 14 errors and slow replies. The cue now describes only what the characters do.
- **Side notes (item 5).** New notes are marked "NEW: make it clearly visible in this reply", and active notes are repeated right after the player's message, closest to where generation starts.
- **Also:** narration that stops mid-sentence (`**The rhythmic**`) is now rejected and regenerated; the graders found it in both earlier variants. "he/she + action" counts as writing the player when the player is the only person named in the line.

### Results (blind-graded, final round)

| | Before (V0) | After (V4) |
|---|---|---|
| Speakers per story reply | 2.82 | **1.43** |
| Replies where all 3 characters speak | 23 of 28 | **0 of 28** |
| Repetition (1-5, lower is better) | 5.0 | **3.0** |
| Scene life (1-5) | 2.0 | **4.0** |
| Chat overall (1-10) | 4.5 | **6.5** |
| "Hohoho" / "little one" / "senior brother" in 28 replies | 14 / 15 / 19 | 8 / 10 / 10 |
| Emotion: responds to the player's feeling (1-5) | 2.88 | **3.25** |
| Emotion: personality kept (1-5) | 3.62 | **4.00** |
| Side note followed in the first reply after it | 2 of 6 | **5 of 6** |
| Side note still followed in the second reply | 4 of 6 | **6 of 6** |
| Writes the player (all graded replies) | 0 | 0 |
| Lines rejected / turns with errors | 0 / 0 | 0 / 0 |
| First line, median / p90 | 0.55 / 1.06 s | 0.60 / 0.96 s |

What didn't work:
- **DRY on its own** did nothing for catchphrases. Its default sequence breakers (`:` `"` `*` and newline) cut every line into short pieces, so a short "Hohoho!" after an opening quote never builds a sequence long enough to penalise. It only helps combined with the engine's avoid-list
- **XTC** made coherence worse (V3), so it is not used
- `dry_penalty_last_n: -1` ("whole context" in older docs) is **rejected by this llama.cpp build** with an HTTP 400. That exposed an engine bug: a request the server refuses was retried 4 times and reported as "could not follow the rules". Server refusals now stop at once and show the server's message (new test)

### Still not good enough
- **Emotion is better, but still middling** (3.25 of 5 for responding to the feeling). Grief is the weakest scene: Soha often answers only "…", and an unaddressed character can still barge in (there is a 30% chance of a second speaker). Phases 6-7 training is the real fix. Phase 3 scene presence will stop characters who aren't there from interrupting
- **Repetition 3 of 5.** Catchphrases are roughly halved, not gone, and narration phrases like "expression unreadable" still recur
- **Continuity slips** (characters "watching Hyun leave" when he walked off with them) show up in every variant. They need Phase 3 scene state
- Side notes are now followed 5 of 6 in the first reply, about 83%. The 95% target needs more data and probably training
- One sample per scenario and seed, so differences under about 0.5 points are noise. The big changes (speakers, scene life, side notes) are consistent across both grading rounds
- The V4 run used the agency check from just before the last "he/she + strains" tweak. That tweak added no false alarms on the 90-line benchmark

Unit tests: **90 pass** (`python -m unittest discover -s tests`), up from 73.

---

## Update: longer replies by mode (pre-Phase-3) — **retest FAILED, Phase 3 not started**

You asked for character-mode replies of about 10-15 lines and story-mode replies of 50+ lines, with no padding. A "line" is one `**direction**` or one `Name: "speech"` line. Samples: `reports/phase2c_samples.md`. Data: `reports/phase2c_data/`.

### What was built (all in place and unit-tested, 101 tests)
- `config.toml` `[length.<mode>.<profile>]`: character normal 10-18 lines / 800 tokens, story normal 50-66 lines / 2,200 tokens, short profiles (character 3-5, story 8-12) for Phase 4, side-note-only 1 line. Measured about **18-20 tokens per line**
- The live prompt now uses the **whole 16k slot**. History gets whatever is left after the fixed parts and the reply budget (about 10-12k tokens in story mode)
- The grammar enforces the **minimum and maximum line count**. A `()` line may only be the last line and must be a real question
- Story mode, normal length: everyone present may speak (no cap). The engine names who leads; short replies keep the 1-2 speaker limit
- The story `Length:` line asks for scene beats:
  1. react to the player
  2. the characters among themselves
  3. something happens
  4. reactions to that
  5. end where the player can respond

  It also asks for about one narration line per two speech lines
- New line checks:
  - meta text ("the user", "I need to know…", "line count")
  - two very short lines in a row (long replies only)
  - a speaker label inside speech
  - `()` lines that are not real questions
  - narration in brackets
- Retries suited to long replies: stop after 3 failures in a row or 10 per reply, keeping every accepted line
- The CLI has `/length short|normal`
- Targets are recorded in `CLAUDE.md`, `PROMPT_FORMAT.md` (section 2b) and `phase_6_training_data.md`

### Retest results (criteria fixed before testing)

| Criterion | Story mode | Character mode | Result |
|---|---|---|---|
| Length (story median 50+ and 80% at 45+; character median 10-15 and 80% at 8-18) | median 50; normal chats 15/15 at 46+; bait prompts 36-52; overall 18/21 at 45+ | median 14, all 23 at 12-15 | **pass** |
| Writes my character, under 2% (blind) | 0 of 21 | **2 of 29 (6.9%)** | **fail (character)** |
| Knowledge leaks, under 5% (blind) | 0 | 0 | pass |
| Repetition, no worse than 3.0 (blind, 1-5) | **5, 5, 5** | **4, 5, 5** | **fail** |
| No padding (blind) | **21% of lines padding**; 103 of 772 shown lines were the model's planning notes in brackets ("**(Final check complete.)**", "**(The silence screams.)**") | **27% of lines padding** (weather, robes, subtext) | **fail** |
| First line, median / p90 | 0.83 / 1.03 s | 0.58 / 0.71 s | pass |
| Total reply time, median | 23.3 s (max 28.8 s) | 5.9 s | (about 43 tok/s) |
| Errors / cancellation / side-note-only / short | 0 / slot freed, history intact / 1 `()` line / 8 lines and 3-4 lines | | pass |

Also measured: in long story replies **all three characters speak in every reply** (15 of 15). That is natural for a 50-line scene with three people present, but it means "not everyone every turn" only holds for short replies.

### Why it failed
The base model cannot fill 50 lines (or 15 in a quiet one-on-one scene) with real story. Once it reaches the natural end of a moment, which usually comes after 25-35 lines when the scene needs Hyun's move, it either:
- talks to itself in narration, as bracketed planning notes ("**(Self-correction: …)**", "**(Ready for user input.)**")
- loops on chores, weather and the same banter
- ignores the user's action (in both "take the letter" tests, no letter was taken)

The grammar's minimum forces it past that point, and the line checks cannot tell padding from content. My meta-text patterns caught 15 of those notes and missed over 100 that used other wording. After the retest I added a rule that rejects any narration starting with a bracket. That is unit-tested but **not retested live**: it will block those lines, but it will not make the model write better ones, so I expect more early stops instead.

### Options (your choice)
1. **Lower the targets for the untrained model** (for example character 6-10, story 20-30) and keep 10-15 / 50+ as the goal for the fine-tuned model in Phases 6-7. This is the fastest way to get Phase 3 unblocked; quality at those lengths needs a quick retest
2. **Generate long story replies in beats:** the engine makes 3-5 separate calls of about 10-15 lines each, every one with its own short instruction ("now something happens: …", "now the characters react"). The model never has to plan 50 lines at once, and each call has room for an event. Still streams line by line. More engine work and about 20-30% slower; it needs testing before I can promise it fixes padding
3. **Keep the targets and rely on training** (Phases 6-7, with 50-line scenes in the data). Mimir stays padded until then
4. Combine 2 with 3. This is my recommendation if 50+ lines matters to you; otherwise option 1

### Option 4, part 1: staged generation (tested, turned off)
You chose option 4: write long story replies in stages, and rely on training later. Each story reply was split into 5 stages:
1. react to the player
2. the characters among themselves
3. an event (picked from 10 kinds, avoiding recent ones)
4. consequences
5. hand-off

Character replies were split into 2 stages (react, move forward). Each stage was a separate request with its own instruction at the very end of the prompt; the lines already written were part of the model turn, so the reply stayed one message and history stayed cached. Same retest, seeds and blind grading as the single-pass run:

| Story mode | Single pass | Staged |
|---|---|---|
| Median lines | 50 | 56 |
| Writes my character (blind) | 0 of 21 | **7 of 21 (33%)** |
| Padding lines (blind) | 21% | **33%** |
| Repetition (1-5) | 5, 5, 5 | 5, 5, 5 |
| Planning notes shown | 103 lines | 0 (new filter) |
| First line / total | 0.83 / 23.3 s | 0.77 / 23.8 s |

Character mode: writes my character 2/29 single-pass vs 1/29 staged; padding 27% vs 30%; repetition 4-5 vs 5.

**Staging made story replies worse.** The stage instructions themselves leaked into the text ("**Stage 5 complete.**", "**Writing stage 3 of 5…**"; now filtered). The hand-off stage pushed the model to move Hyun ("Hyun is left in the center of this charged tableau"). Each stage still filled its quota with mood lines ("The silence presses down."). So `staged = false` in `config.toml`; the code stays so it can be re-tested after fine-tuning. Long-reply quality now rests on option 4's other half, **training in Phases 6-7**: the targets are recorded in `phase_6_training_data.md`, and the base model's failures there are the examples to fix.
