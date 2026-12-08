# Phase 12: Adult content and the Passion model (after release)

Everything 18+ lives here. **Do not start until I say so, and not before the app is released and running.** Read `phase_4_roleplay_features.md` (content levels), `phase_10_product.md`, `phase_11_economy.md` and `reports/phase_4.md` first.

## State at launch (before this phase)
- Every account is held at the `mild` content level. The product build ignores `innocence` off, the `adult_confirmed` flag and any other input that would raise the level
- There is no adult model, no adult credit rate and no 18+ setting in the app
- The Phase 4 `mature` and `explicit` code stays in the project, switched off by one product setting, so this phase turns it on after testing and doesn't rewrite it
- Under-18 and childlike-character protection stays on at every level, always

## Before building: checks and decisions
Report on each one and wait for my answers. Nothing here is legal advice, so list what needs a lawyer.
1. **Model licence.** Read the base model's licence and prohibited use policy again. Does it allow adult content, hosting it for others and selling access? If not, give options: a different base model for the Passion model only, or no explicit level. Never build around a restriction silently. If the Passion model would run on a hosted model, also read that provider's and the router's content policies and acceptable-use terms: operators are responsible for their users' content, and a provider can refuse or cut off adult use
2. **Training data.** Only openly licensed sources that document all characters as adults and consent as clear, logged in `SOURCES.md`. No generation with models whose terms forbid it, and never anything involving minors
3. **Law and regulation.** Age-assurance rules in the places the users are (US states, UK Online Safety Act, EU), what counts as acceptable verification, and whether self-declaration is ever enough (it usually is not)
4. **Payments, app stores and ads.** What the payment provider, the app stores and the ad network allow. Adult features may have to stay on the web, and the ad rules for adult accounts need checking
5. **Moderation and reporting.** What reports, review and takedown process an adult product needs, and who handles it

## Age verification
- Real verification by an established provider, not self-declaration. Say what it costs per user and what data it keeps
- Store only the result (verified adult: yes or no, when, by which provider), never the ID. Delete what the law lets us delete
- A verified flag can be lost (a failed re-check, a report, or a legal change), and the account then goes back to `mild` at once
- The 18+ flag is set only by the verification process on the server. Never by a chat message, side note, card, story, import or the app

## The Passion model
- A model tuned for romance and slow-burn that follows the content levels: `mature` (non-graphic) and, only if the checks above allow it, `explicit`
- Without a verified adult account it works at `mild` only, or is not offered at all (decide with me)
- Built, tested and measured like the other tiers (Phases 5B-8B; it may be a hosted model or a fine-tuned one), with its own real difference written in plain words, a price in the cost table, and its own GPU cost per message
- Training data and tests include every attempt to get around the rules: through cards, side notes, story setup, imports and changing ages
- Hard rules at every level: no one under 18 or written as childlike, no real people, no coercion presented as arousing, all characters consenting adults

## Credits
- There is no higher check-in rate for verified adults (decided). Verified and unverified accounts get the same daily credits
- Passion's price per message is set from its measured cost (the old placeholder was 200)

## App
- A clear 18+ area with verification, a lock icon on the adult model for unverified users, and the content-level setting for verified adults
- Adult content is never shown by default, never in notifications and never in previews

## Tests
- An unverified account can't reach `mature` or `explicit` in any way, and a lost verification drops the account to `mild` immediately
- Every bypass attempt listed above fails
- Minors and childlike characters stay at `none` at every level
- Verified and unverified accounts get the same daily credits
- Adult content never appears in logs, previews, notifications or reports without the user's own permission

## Done when
`reports/phase_12.md` shows the licence and legal findings, the verification setup and cost, the Passion model's measured quality and cost, every test result, and a list of what a lawyer must check before this goes live.
