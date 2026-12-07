# Phase 11: Credits economy, models and rewards

An add-on to Phase 10. Read `phase_10_product.md` first: accounts, the ledger, metering, hard limits and the cost table are built there. This phase sets the actual models, prices and ways to earn credits. **Do not start until I say so.** All numbers below are starting values. Every one lives in config and can be changed without code.

## Rules for this phase
- Every price is shown to the user before they send. No hidden costs, and no "surprise" charges
- Every model must really differ in what it does or costs to run (see Models). Do not sell two models that are the same thing at different prices
- Credits that were **bought are permanent**: they never expire. Credits that were **earned** (check-in, achievements, promo codes, ads) can expire as set below. Keep the two in separate balances so this is always clear
- Free credits cost real money. Set a free-credit budget (credits per day and per month across all users) and an alert when it is passed

## Credits and pricing
- A message costs a **fixed number of credits** for its model and length setting. Not per token. The hard output cap from Phase 10 is what keeps a message inside that price
- Length limit per message: **not decided yet**. Leave it as a config value per model, with a clearly marked placeholder, and use the Phase 10 cost maths to propose values later
- Price table (starting values, in `models_pricing.toml`)

| Model | Credits per message | For |
|---|---|---|
| Mimir Basic | 50 | the free, weakest model: quick, everyday roleplay |
| Mimir Advanced | 80 | a step up from Basic: better writing and memory |
| Mimir Ultra | to set (the highest at launch) | the best model we have: the full Phase 8 Mimir |
| Mimir Passion | later (Phase 12) | the adult model. Not part of the launch |

I read "Basic 500" as 50 because it is below Advanced. Confirm. Ultra's price is set from its measured cost.

## Models
Each model is its own fine-tune (Phases 6-7), made to be as cheap to run as it can be and still work, and the more expensive ones are fine-tuned too but are more powerful. Every model has a real difference, written in its config entry and shown to the user:
- Base model and size, and the quantization
- Reply length and detail
- Memory depth (how much history and how many memories are used)
- Speed and queue priority
- What it is tuned for

Launch list. Three models at launch, and the adult model comes after release.
| Model | Real difference |
|---|---|
| Mimir Basic | the weakest and cheapest: smallest context, shorter replies, shallow memory, lowest queue priority. Built in Phase 8B |
| Mimir Advanced | between Basic and Ultra: larger context, longer replies, deeper memory, better queue priority. Settings set in Phase 8B |
| Mimir Ultra | today's model: the full Phase 8 Mimir with the full context, the longest and most detailed replies, the deepest memory and the best queue priority. Costs the most credits |
| Mimir Passion | **not at launch.** See `phase_12_adult.md` |

Tell me the real cost and quality difference of each when you build it. If two tiers turn out too close to tell apart, say so and merge them or change what they do. Don't ship them as different products.

**Adult content is not part of the launch.** At launch every account is limited to the `mild` level, whatever the account says, and the Phase 4 `mature` and `explicit` levels are switched off in the product build. The 600-credit adult check-in, the Passion model, age verification and everything else 18+ are built in Phase 12, after release.

## Earning credits
All earned credits go in the ledger with a reason and an expiry.

**Daily check-in**
- One button once a day: **400 credits**, which **expire 30 days** after they are given. (A higher rate for verified 18+ accounts comes with Phase 12)
- A day is reset at a fixed time per account's time zone. A check-in can't be claimed twice, even from two devices at once

**Promo codes**
- Admin-made codes: credits amount, expiry date, total uses, uses per account, optional account group
- Redeem exactly once per account. Rate-limit guesses, and log every redemption

**Achievements** (an admin-editable list, with a progress bar for each)
| Achievement | Reward |
|---|---|
| Spend 10,000 credits | 1,000 |
| Claim the daily check-in 7 days in a row | 1,500 |
| Create 5 bots | 500 |
| (more to be set: first story, first 100 messages, and so on) | to set |
- Each achievement is claimed once, and tracked from metering and library records, not from anything the client says
- Count only real use. Bots that are made and deleted straight away, or messages that are failed or empty, don't count

**Weekly credits (ads)**
- Up to **1,500 credits a week**, in steps, each step unlocked by watching an ad (the number of ads per step is set in config)
- Credit only when the ad network confirms a completed view to the server. The client can't claim it by itself
- Use an established ad network and follow its policies. The ad rules for age: don't show ads to under-18 accounts unless the network allows it, and give the legal list for a lawyer to check
- The weekly cap resets on a fixed day. Show it clearly as "watch ads to earn credits", with the number of ads needed

## Protecting the economy
- Fake or duplicate accounts farming daily credits, promo codes and ads: limits per device, per payment method and per address, and flags for the admin
- A free-credit budget and alerts (see above)
- Spend order: earned credits first (soonest expiry first), then bought credits, so bought credits are used last and never lost
- Admin can adjust, revoke or freeze credits with a reason, and the ledger is never edited, only added to
- Clear emails or in-app notices when credits are about to expire

## App changes (Phase 9 app)
- A rewards screen: the check-in button, the streak, achievements with progress, a promo code box and the weekly ad credits
- Balance split into expiring and non-expiring credits, with the next expiry date
- The model picker with the price and the real differences in plain words
- Never use dark patterns: no fake countdowns, no hiding the price, and a clear way to refuse ads

## Tests
- Check-in: once per day, a streak counts correctly, two devices at once give one claim, time-zone edge cases
- Expiry: earned credits expire on day 30, spend order, ledger totals still equal the balance
- Promo codes: single use per account, expired and used-up codes, guessing is rate-limited
- Achievements: can't be claimed twice or faked, and fake activity doesn't count
- Ads: no credit without server confirmation, the weekly cap holds
- Launch content cap: every account is held at `mild`, and nothing in a request, setting or account can raise it
- Free-credit budget alert fires

## Done when
`reports/phase_11.md` shows each model's real cost and real differences, the credit economy simulated for 1,000 users (free credits given, credits spent, hosting cost, and revenue), and the list of legal and ad-network items to check before launch.
