# Phase 8: Quality and efficiency

## Test
- 300+ message sessions in both modes
- One command that runs all tests and compares with the last version
- Every target in `CLAUDE.md`, on a test set Mimir never trained on
- Character consistency, repetition, pacing and creativity, rated by me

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
