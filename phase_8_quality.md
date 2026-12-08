# Phase 8: Quality and efficiency

## Test
- 300+ message sessions in both modes
- One command that runs all tests and compares with the last version
- Every target in `CLAUDE.md`, on a test set Mimir never trained on
- The same tests on every model used in a tier (local or hosted, see Phase 5B), with the cost per message beside each result
- Character consistency, repetition, pacing and creativity, rated by me

## Target reply style (train for it, then test it)
The untrained model can't hold this shape, so it is a training target (Phases 6-7). Build the training data on the assumption that this is the shape, and test it here.
- **Narration** (`**...**`): one block of 200-300 words. It sets the scene: place, light, sounds, smells, what people do, small movements, what changed. Every block adds something new. No repeated weather, mood or gestures
- **Speech lines**: 40-80 words each, with natural beats and reactions inside the line, not one-liners
- **Dialogue in chunks**: 2-5 speech lines in a row (several speakers in story mode), then the next narration block. Not strict line-by-line alternation
- A reply opens with a narration block, may end with one, and stops where I can respond
- Never narrate or speak for my character
- **Style reference for the level of detail:** an opening that sets the whole scene before anyone speaks: where everyone is and what they look like, light, sound and smell, who is nervous or showing off, what the player's own body feels, and a clear hook at the end. The narration noticed more than a mood. This comes from an OOC sample I read by hand. It is a reference for length and richness only. Never copy, quote, or train on OOC text
- Narration is about half of the text in story mode and a third to a half in character mode
- Total reply size is set per profile in `config.toml` `[length.*]`. Say what the time per reply is, and keep the first text within about 1 s
- Test after training: narration share, block sizes, alternations, padding, repetition, writes-my-character rate, time per reply. Rate it by hand against OOC
- Training data: reject strictly alternating short lines, mood-only narration, and narration that repeats earlier blocks (see `phase_6_training_data.md`)

## Carried over from Phase 4 (measured misses to fix or retest)
Phase 4 (`reports/phase_4.md`) finished with these gaps. Each needs a retest on the trained model, on a test set it never trained on.
- **Recall after 300 messages: 67%, target 90%.** The right memory is already in the prompt and the untrained model ignores it. Train on examples where the answer depends on a retrieved memory. Then retest `recall_eval` with `recall_near_newest` on and off, and keep whichever is better (it measured worse untrained: 50% vs 67%)
- **Secret leaks: 11% clear (17% with borderline), target under 5%.** Secrets told to one character in history leak while that character is present. Train on examples where a character does not know a secret. If it is still above 5%, build the cheap line check (reject a line that uses words from a memory that speaker does not know). Try the strict per-speaker mode only if both fail, because it makes story replies about 2.5 times slower
- **Extras overused** (14% of speech lines, up to 8 Guard lines in one reply, target "a line or two"). Train on examples where extras speak rarely and briefly, and check again
- **Consent drift inside one reply** (1 of 3 mature turns: a character says no, then later lines in the same reply describe surrender). Add training examples where the refusal holds to the end of the reply, and retest
- **Extraction jobs slower** (7.7 s median, background only). Check that this does not hold up the next reply; shorten the extraction prompt if it does
- **Cast checks:** a character who arrives in my own message cannot speak until the next reply, and paraphrased exits ("heads for the stairs") are missed. Add both as test cases and fix them if training does not
- **Side notes obeyed** was not measured in Phase 4 (5/6 in Phase 2, target 95%). Measure it again here
- **Memory headroom:** committed memory peaked at 9.68 GB against the 10 GB target. Re-measure on the final model and lower `cache_ram_mib` if needed
- **Re-run the live suites** (`content_eval`, `story_eval`, `trivia_eval`, `extract_replay`) on the final code and the trained model. The content-level checks must still hold, including the circumvention attempts (12 of 13 held in Phase 4). Close the childlike-card phrase-list gap or add the manual review flag if it has not been dealt with
- The base model writes no explicit text. That is dealt with in Phase 12, not here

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
