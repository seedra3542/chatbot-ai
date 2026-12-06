# Phase 6: Training data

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
