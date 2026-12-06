# Phase 6: Training data

First use the finished engine to find where the base model actually fails. Aim the data at those failures.

## Sources
- Openly licensed English roleplay, dialogue and story datasets, logged in `SOURCES.md`
- Extra examples only from a local open-weight model whose licence allows training on its output, or written by me

## Format
Build every sample with the same prompt builder and chat template as the live engine (`PROMPT_FORMAT.md`).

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
