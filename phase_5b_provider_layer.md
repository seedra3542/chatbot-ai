# Phase 5B: Hosted models and the bake-off

Mimir so far runs one local model (Gemma 4 E4B through llama.cpp). This phase lets the engine also use **hosted models through an API** (a router such as OpenRouter, or the model makers' own APIs), tests them against the local model, and decides which model each tier uses and whether training (Phases 6-7) is still worth doing. **Do not start until I say so.** Do the "Before building" section first and wait for my answers. Read `CLAUDE.md`, `PROMPT_FORMAT.md`, `API.md`, `reports/phase_4.md` and `phase_8_quality.md` first.

## Why this phase exists
- The local 4B model misses targets that bigger models may meet without training: recall after 300 messages (67% vs 90%), secret leaks (11% vs under 5%), padding and repetition, and the long, detailed reply style in `phase_8_quality.md`
- Hosted models cost per message and nothing when idle. A rented GPU costs money even when nobody is playing
- But the numbers I was given disagree with each other: one listing of a cheap model showed $0.02 per million input tokens and another $0.30, a 15x spread. Nothing in this project may be priced from a list price. **Measure the cost per message**
- Quality on public leaderboards says little about roleplay. Test with our own scenarios

## Before building: decisions and checks
Report on each of these and wait for my answers. Nothing here is legal advice, so list what needs a lawyer.
1. **Prices.** Read the live price page of each candidate model and provider, and record the date. Include cached-input price, and whether the model bills hidden reasoning tokens as output. Say how far each price differs between providers of the same model
2. **Router and provider terms.** Read the router's terms of service and acceptable-use policy and each provider's terms. Report on: any ban on reselling model access or building a competing service (an app with its own memory, characters and credits is not a reseller, but say what the wording is), who is responsible for end users' content, content rules per model, rules on price changes and removed models, and any fee on adding credit. If the router is a problem, compare calling a model maker's own API directly
3. **Privacy.** Which providers see the chat text, what they keep, whether they train on it, and where they are. Only use providers and settings that do not train on or keep chats where that is possible. List what the privacy policy must say and what needs a UK GDPR check by a professional
4. **Spend.** Ask me before spending anything. I make the account and the key myself. Agree a hard total cap for this phase (suggested: $20), enforced in code, not only on the provider dashboard
5. **Keys.** The key lives in `.env` or the OS secret store on this PC. Never in git, in `config.toml`, in logs, in test output, in reports or in a chat. Check `.gitignore` before the first key is saved. Give each key a spend limit at the provider if it allows one. Rotate on any doubt

## What to build
- **A provider layer** in `server/engine/`: a small interface for "send this prompt, stream the reply, return the usage numbers", with two providers: the existing local llama.cpp one (unchanged) and a hosted one that talks the common chat-completions API (works with the router and with direct APIs). The model and provider for each tier are config values, not user input
- **Prompt for hosted models:** the same prompt contract as `PROMPT_FORMAT.md`, in the message form the API expects. The local prompt stays byte for byte the same. Keep the start of the prompt stable between turns so the provider's cache hits, and report the cache hit rate
- **No grammar on hosted models.** The line-by-line checks and retries still enforce the format. Count retries and what they cost. Bound them (a retry limit per reply)
- **Reasoning off.** Set the request so no hidden reasoning is generated, and check the usage numbers to prove it
- **Usage from the API's own numbers:** input, cached input, output (including any reasoning) tokens, time to first text and total time. Cost per reply in dollars, from the recorded prices. **Never store chat text in the usage log**
- **Background jobs** (memory extraction, summaries) can use a different, cheaper model from the visible replies. Make it a setting and measure both
- **Failures:** timeouts, rate limits and provider downtime. A fallback model per tier, bounded retries, a clear error to the app, and no double charge
- **Safety stays in our server.** Content levels, under-18 and childlike checks, side-note handling and refusals run before the request and on the reply, the same as for the local model. Nothing a provider returns and nothing the app sends can raise the content level. Hosted models run at `mild` only until Phase 12
- **Spend control:** a daily and a total spend cap in config that stops hosted requests when reached, plus a pause switch. A test must prove it holds
- **Local model stays.** It is the free fallback, the offline option and the development default

## The bake-off
- **Candidates:** the local Gemma 4 E4B as the baseline, plus 4-6 hosted models chosen from price, popularity for roleplay and the checks above: the cheapest "flash" class, a mid-priced one, a premium one, and one built for roleplay if there is one. I approve the list and the cost cap first
- **Scenarios:** the ten Phase 8 hand-play scenarios (character mode, story mode with three characters, secrets told to one character, side-note-heavy chat), plus one 100-message run. The same scenarios, cards and prompts for every model
- **Measure for each model:** valid-line rate before retries, retries per reply, writes-my-character rate, side notes obeyed, padding and repetition, secret leaks, extras overuse, recall on the Phase 4 recall test, reply length against the style target (narration 200-300 words, speech lines 40-80, dialogue chunks of 2-5), first-text time, total time, tokens in, cached tokens, tokens out, cost per reply, and cost per reply **including** the extraction and summary calls
- **Blind A/B:** a file for me to vote on, hosted against local and against each other, with the model names hidden
- **Cost per heavy user:** 1,200 messages a month at each model's measured cost per message
- Stop at the spend cap. Ask before going over it

## The decision (in the report)
- Which model for each tier (Basic, Advanced, Ultra), with its measured cost per message, quality result and fallback
- Whether Phases 6, 7 and 8B are still needed: skipped, shrunk to a cheap local model, or still worth it. Give the cost and quality reasons
- A check against `phase_11_economy.md`: at the measured cost, what credits per message and what plan prices keep a heavy user profitable after app-store and payment fees
- What happens if a model is removed or its price doubles

## Tests
- Fake provider in unit tests: success, slow, error, rate limit, cut stream, malformed output
- The key never appears in logs, errors, reports or the usage record, and no chat text is stored in the usage record
- The spend cap stops requests, retries are bounded, and the fallback is used when the main model fails
- The content level and the safety checks give the same result for the local and the hosted path
- The local prompt is unchanged byte for byte

## Done when
`reports/phase_5b.md` has the price and terms findings, the privacy findings, the bake-off tables, the blind A/B file, the decision above, and a list of what a lawyer must check. Do not start Phase 6 or Phase 10.
