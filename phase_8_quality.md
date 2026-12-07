# Phase 8: Quality and efficiency

## Test
- 300+ message sessions in both modes
- One command that runs all tests and compares with the last version
- Every target in `CLAUDE.md`, on a test set Mimir never trained on
- Character consistency, repetition, pacing and creativity, rated by me

## Target reply style (train for it, then test it)
The untrained model can't hold this shape, so it is a training target (Phases 6-7). Build the training data on the assumption that this is the shape, and test it here.
- **Narration** (`**...**`): one block of 200-300 words. It sets the scene: place, light, sounds, smells, what people do, small movements, what changed. Every block adds something new. No repeated weather, mood or gestures
- **Speech lines**: 40-80 words each, with natural beats and reactions inside the line, not one-liners
- **Dialogue in chunks**: 2-5 speech lines in a row (several speakers in story mode), then the next narration block. Not strict line-by-line alternation
- A reply opens with a narration block, may end with one, and stops where I can respond
- Never narrate or speak for my character
- Narration is about half of the text in story mode and a third to a half in character mode
- Total reply size is set per profile in `config.toml` `[length.*]`. Say what the time per reply is, and keep the first text within about 1 s
- Test after training: narration share, block sizes, alternations, padding, repetition, writes-my-character rate, time per reply. Rate it by hand against OOC
- Training data: reject strictly alternating short lines, mood-only narration, and narration that repeats earlier blocks (see `phase_6_training_data.md`)

## Compare with OOC
Give me 10 scenarios to play by hand in both OOC and Mimir, with a score sheet. Do not scrape or automate OOC, and do not train on its replies.

## Tune, in this order
1. Prompt and sampling settings (including anti-repetition)
2. Memory retrieval and budgets
3. Speed: cache hits, GPU layers, context size, threads, quantization. Try speculative decoding only if RAM allows
4. Retraining

Change one thing at a time and measure it.

## Keep
- Ratings and notes stay local. My bad examples become test cases
- Every model version, so I can roll back

## Done when
A final report lists every target with its result, peak RAM, and the remaining gaps compared with OOC.
