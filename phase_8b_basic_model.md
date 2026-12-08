# Phase 8B: The Basic and Advanced models

> **Depends on Phase 5B.** Read `reports/phase_5b.md` first. If Basic runs on a hosted model, use the section "If Basic runs on a hosted model" below; the GPU-only levers (quantization, batching, speculative decoding) then do not apply.

Read `CLAUDE.md`, `PROGRESS.md`, `reports/phase_8.md` and `phase_11_economy.md` first. Phase 8B starts after Phase 8, with the main fine-tuned Mimir finished and measured. That main model is **Mimir Ultra**, the best and most expensive model. Basic and Advanced are cheaper versions of it.

## Goal
Make **Mimir Basic**: the free, weakest and cheapest model. It is built from the Ultra model (or the best small model that does the job) and tuned to be **much faster, with a much smaller context, and with the lowest GPU use per message**, but still good enough to be enjoyable. Then set up **Mimir Advanced**, a step between Basic and Ultra (see the end). Free users will be most of the traffic, so every GPU-second it uses comes straight out of profit. The aim is the lowest cost per message that stays above the quality floor below.

**Detail target (my wish):** Basic should still write with the scene detail of the style reference in `phase_8_quality.md`: place, light, sound, smell, what other people do and feel, small movements, and what the player's character notices. Do not cut that to save cost without telling me. First measure the cost of Basic at the full detail and length, show it to me, then show what each shorter or plainer setting would save and what it would lose, and let me choose. Prefer replies that are dense over replies that are long.

## The quality floor (set first, in numbers)
Don't tune anything until this is written down and agreed with me.
- A blind A/B test against Mimir Ultra, on the Phase 8 test set, rated by me: the Basic model must be rated "good enough to keep playing" in at least a share of chats that I choose (suggested: 70%)
- It must still follow the format (100% valid lines), never write my character (under 2%), and never leak what a character doesn't know
- Padding and repetition no worse than the Phase 8 results for the full model, scaled for the shorter replies
- It may be shorter, plainer and less detailed. It may not be broken, repetitive or confusing

## What can be made cheaper (try each, measure each, change one thing at a time)
1. **Smaller context.** Test 4k, 6k and 8k instead of 16k. A smaller context means a smaller memory cache and more chats on one GPU. Decide how much history, how many memories and which cards fit
2. **Shorter replies.** A Basic profile in `config.toml` `[length.*]` with a smaller reply budget (narration blocks and speech lines shorter than the main targets), so each message generates fewer tokens
3. **Cheaper memory.** Run extraction every 2-3 replies instead of every one (or only when something worth saving has happened), shallower retrieval, fewer memories per prompt, and summaries less often. Keep the saved memory correct. Measure recall loss
4. **Smaller or faster model files.** Compare a smaller quantization (Q4, Q3 if it holds up) and, only if quality survives, a smaller model. Check quality after every step, not only speed
5. **Speed on the server.** Test batching many chats at once (several users per GPU), cache reuse, flash attention, and speculative decoding with a tiny helper model. Report tokens per second per user and per GPU
6. **A shorter prompt.** Trim the stable rules and cards for this model. Fewer tokens in every request
7. **Lighter background jobs.** Run memory jobs on the same small model, or a smaller one, and queue them behind live chat so they never slow replies

## Training for this model
- Check whether the main training data (Phase 6) is enough, or whether Basic needs its own fine-tune: shorter replies, shorter prompts, lower memory depth. Prefer one data set with a profile switch over a second data set
- If it needs training, follow Phase 7 (tiny trial first, validation, GGUF check, base-vs-tuned A/B) and ask me before spending anything on renting a GPU
- Everything the Basic model is trained on follows the same licence and content rules as Phase 6

## What to measure (for every change, before and after)
- Quality: the blind A/B and the format and safety checks above
- Speed: first line, total reply time, tokens per second for one user and per GPU with several users at once
- **GPU cost per message**: GPU-seconds (or tokens) used per message including the background memory jobs, then turned into a money figure from the hosting prices in `phase_10_product.md`. This is the number to push down
- Memory and RAM, and how many chats one GPU can hold at once
- Recall at 300 messages, with the cheaper memory settings

## If Basic runs on a hosted model (Phase 5B)
- The levers that still apply: a smaller context (less history and fewer memories sent), shorter replies, cheaper memory (extraction less often, on a cheaper model), a shorter prompt, and keeping the start of the prompt stable so the provider's cache hits
- Measure cost per message in dollars from the API's own usage numbers, including retries and the background calls. Compare with the cheapest option that meets the floor
- Pick a fallback model, and say what happens if the model is removed or its price doubles
- The quality floor, the blind A/B and the safety checks are the same as for a local model

## Fit with the credit system
- Put the measured cost of one Basic message in the cost table (Phase 10, `models_pricing.toml`), and say what a free user costs per day at the check-in allowance (Phase 11)
- Propose the free allowance and the credits per Basic message from the measured cost, so the free tier is a planned cost, not a guess
- The real difference from the paid models (smaller context, shorter replies, shallower memory, slower queue) is written in plain words for the app. Don't describe a limit as a feature

## Mimir Advanced (after Basic)
A clear step up from Basic, but still much cheaper than Ultra. Use the same base model and the same training where you can, and change only the profile settings: a larger context, longer replies, deeper memory (more memories, extraction on every reply) and a better queue priority, with settings picked between Basic's and Ultra's.
- Run the same measurements and the same blind A/B (Advanced against Basic and against Ultra) and report GPU cost per message for each tier
- Advanced must be clearly better than Basic in the A/B, and clearly cheaper than Ultra to run. If it isn't both, say so and propose different settings
- Adult content is not part of any tier at launch (see `phase_12_adult.md`)

## Don't
- Don't cut quality below the floor to save a few percent. A model players won't use earns nothing
- Don't change the memory format or the prompt format so that the paid models break. Use profiles and switches
- Don't leave any switch half-done. Each one is on or off, with its result in the report

## Done when
`reports/phase_8b.md` shows, for the Basic model and then for Advanced: the agreed quality floor and the result, the table of every change with its before and after (quality, speed, GPU cost per message, memory), the chosen settings, how many chats one GPU can hold, the GPU cost per message and per free user per day, and my A/B ratings. If no setting meets both the floor and a cost I'm happy with, say so, and give the best compromise and what it would take.
