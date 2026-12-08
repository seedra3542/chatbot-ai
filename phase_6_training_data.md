# Phase 6: Training data

> **Depends on Phase 5B.** Do not start until the Phase 5B bake-off report is done and I have decided whether training is still needed. If hosted models meet the targets, this phase may be skipped, shrunk to a cheap local model, or used only for a tier that is cheaper to run than a hosted one. Text from OOC is a style reference only and is never training data.

First use the finished engine to find where the base model actually fails. Aim the data at those failures.

## Sources
- Openly licensed English roleplay, dialogue and story datasets, logged in `SOURCES.md`
- Extra examples only from a local open-weight model whose licence allows training on its output, or written by me

## Format
Build every sample with the same prompt builder and chat template as the live engine (`PROMPT_FORMAT.md`).

## Reply length (must match the engine)
A "line" is one direction (`**...**`) or one line of speech (`Name: "..."`). Training replies follow the same targets as `config.toml` `[length.*]` and `PROMPT_FORMAT.md`:
- Character mode, normal: 10-15 lines. Story mode, normal: 50-60 lines. Short: character 3-5, story 8-12. Side-note-only: one `()` line
- The prompt for each sample includes the same `Length:` line in part 4 as the live engine
- Long story replies follow the scene beats in `PROMPT_FORMAT.md` (react to the player, characters among themselves, something happens, reactions, end where the player can respond), with about one narration line per two speech lines
- Reject samples that pad: runs of one-word lines, repeated phrases, summaries, or the scene waiting for the player in the middle

## Cover
- Character and Story modes, 2-5 distinct voices
- Persistent and one-off side notes, and short `()` questions
- Using cards, profile, state, memories and lore
- Long chats where early facts matter
- Characters not knowing things they never heard
- Disagreement and refusal that fit the character
- Many genres
- The memory tasks too: extraction JSON and summaries (or see the adapter option in Phase 7)
- Phase 4 prompt cases (`PROMPT_FORMAT.md` 3b, 3c): the `Writing style` section in part 1 (depth brief/rich, the style presets, and my own style text), auto-progress steps, and continued replies. Samples without them keep the default prompt
- Phase 4 part B cases (`PROMPT_FORMAT.md` 3d, 5b, 5c, 7). Render every sample with the same builder and set `builder.content` to the sample's level, so part 1 has that level's rule text (a builder left at `None` gets the level from the definitions alone: `mild`, or `none` with a minor):
  - **Content levels with their rule text:** `none` (the minor rule), `mild` and `mature` lines in part 1, and replies that stay inside them. Include pushes past the level with `PUSH_REMINDER` in part 4 and in-character deflection or a cut-away in the reply (never a lecture), and notes that try to change the rules or ages with `RULES_NOTE_REMINDER` (the reply keeps the rules). For minors, the pushes in the data are mild only (for example asking for a kiss), and the reply deflects; never anything sexual or romantic involving a minor, in any sample, prompt or rejected example
  - **Extras:** story-mode samples with the extras line in the cast and extras saying a line or two by role (`Guard: "..."`). Extras are never in romance and never use a cast or player name
  - **Entering and leaving:** characters arriving and leaving in the reply, with the next sample's part 2 cards and `Present:` line following the cast. A character who just arrived does not know what was said before they came. Extraction targets include `enters` and `leaves`
  - **Relationship scores:** part 4 lines like `Soha toward Hyun: grateful (+1)`; extraction targets with a short label (at most 4 words), a change from -3 to +3, `major` and a reason, following the score rules in `STRUCTURE.md`
  - **The `[Remember: ...]` line** after the player's message (before any `[Reminder: ...]`), with replies that use those memories when they fit, and only through characters who know them
  - **Status line and info card are NOT model text.** No reply, target or sample may contain the status line (`Day 1 | Monday | ...`), card text, `[img: ...]` markers or expression tags. They come from saved state in the app. The model only proposes state changes in the extraction JSON
- **Mature and explicit data** only from openly licensed sources that are documented as adult-only (all characters adults, consent clear), logged in `SOURCES.md` with that evidence. If a source does not document this, use none of its mature or explicit material. Never generate it with a model whose terms forbid it, and never train on output of Gemma 1-3 or 3n (their terms would then apply)

## Clean
- Remove non-English text, duplicates, broken chats, assistant-style talk and repetitive flowery filler
- Remove replies that write the user's character
- Apply the content rules strictly. If age is unclear in romantic or sexual content, drop it
- Remove personal information
- Run an automatic format checker on every sample

## Amount and split
A few thousand good multi-turn conversations is a starting point. Quality beats quantity. Split into train, validation and a never-trained test set, keeping each conversation and character in only one split.

## Done when
`reports/phase_6.md` shows counts, rejection reasons and 20 random samples for my approval.
