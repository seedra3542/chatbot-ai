# Phase 11: Credits economy, models and rewards

An add-on to Phase 10. Read `phase_10_product.md` first: accounts, the ledger, metering, hard limits and the cost table are built there. This phase sets the actual models, prices and ways to earn credits. **Do not start until I say so.** All numbers below are starting values. Every one lives in config and can be changed without code.

## Rules for this phase
- Every price is shown to the user before they send. No hidden costs, and no "surprise" charges
- Every model must really differ in what it does or costs to run (see Models). Do not sell two models that are the same thing at different prices
- Credits that were **bought are permanent**: they never expire. Credits that were **earned** (check-in, achievements, promo codes, ads) can expire as set below. Keep the two in separate balances so this is always clear
- Free credits cost real money. Set a free-credit budget (credits per day and per month across all users) and an alert when it is passed
- **Margin rule:** on every plan and tier, a heavy user (about 1,200 messages a month) must cost less than they pay, after app-store and payment fees. Check it with the measured cost per message (Phase 5B or 8B), never with list prices
- The free tier uses the cheapest model only, with a hard daily cap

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
- If it runs on a hosted model: the provider, a fallback model, and the date its price was last checked

Launch list. Three models at launch, and the adult model comes after release.
| Model | Real difference |
|---|---|
| Mimir Basic | the weakest and cheapest: smallest context, shorter replies, shallow memory, lowest queue priority. Built in Phase 8B |
| Mimir Advanced | between Basic and Ultra: larger context, longer replies, deeper memory, better queue priority. Settings set in Phase 8B |
| Mimir Ultra | today's model: the full Phase 8 Mimir with the full context, the longest and most detailed replies, the deepest memory and the best queue priority. Costs the most credits |
| Mimir Passion | **not at launch.** See `phase_12_adult.md` |

Tell me the real cost and quality difference of each when you build it. If two tiers turn out too close to tell apart, say so and merge them or change what they do. Don't ship them as different products.

**Adult content is not part of the launch.** At launch every account is limited to the `mild` level, whatever the account says, and the Phase 4 `mature` and `explicit` levels are switched off in the product build. The Passion model, age verification and everything else 18+ are built in Phase 12, after release. There is no extra check-in reward for verified 18+ accounts.

## Monthly plans (subscriptions)
- A plan is a monthly **credit allowance**, never unlimited use. Cheap tiers can be generous. Ultra is always metered, because a heavy user on the best model can cost more than a plan pays
- Plan names, prices and allowances are config values that I set from the margin rule. Don't invent prices
- **Decision for me:** do monthly-plan credits expire at the end of the month, or roll over once? (Credits bought as top-ups are permanent, as decided)
- Sold through the app stores or the web: the store fee (15-30%) and the payment fee come off before margin
- Cancel any time. Downgrading never removes credits that were bought

## Earning credits
All earned credits go in the ledger with a reason and an expiry.

**Daily check-in**
- One button once a day: **400 credits**, which **expire 30 days** after they are given. The amount is the same for every account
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

**Daily ad credits (ads)**
- Every day there is an extra **200 credits** to claim by watching ads. The number of ads per day is **1 or 2** and is set in config (`ads_per_day`)
- Earned credits, so they expire like the others (30 days, set in config)
- **Catch-up inside the same week:** if you miss a day or two, you can watch the ads for each missed day and claim the credits for each one. One claim per day, each claim needs its own ads
- **No catch-up across weeks:** the week resets on a fixed day (config, default Monday, at the account's time zone). When a new week starts, any unclaimed days from the last week are gone for good
- **No claiming ahead:** a day's 200 credits can only be claimed on that day or later in the same week. You can't claim Tuesday's credits on Monday, and you can't take the whole week on the first day
- Maximum per week is therefore 7 x 200 = 1,400 credits. Show "claimed / available / missed" for each day of the week in the app
- Day and week boundaries are decided by the server clock and the account's stored time zone, never by the device clock. Changing the time zone can't be used to claim extra days (limit changes, and the server keeps the first claim for each day)
- **Ad verification (important, web vs app):** credit only when the ad network confirms a completed view to the server, and the client can't claim it by itself. Google's server-side verification for rewarded ads only works in native mobile apps, not on the web. So before building this, choose one of: (a) a web-native rewarded-ad network that gives its own server-confirmed completion, or (b) a native app (the Phase 9 MAUI option) with a network that supports server-side verification. If neither is available, do not ship ad credits: report it instead of crediting on the client's word
- Use an established ad network and follow its policies. The ad rules for age: don't show ads to under-18 accounts unless the network allows it, and give the legal list for a lawyer to check
- Show it clearly as "watch ads to earn credits", with the number of ads needed, and a clear way to refuse ads

**Ad economics check (must pass before ad credits go live)**
- Measure real ad revenue per completed view (eCPM by country and platform), not a guess. Web pays far less than a native app, and tier-1 countries pay much more
- Work out the model cost per credit (GPU time or provider tokens) from the Phase 10 cost table. Ad revenue per credit given must be **above** that cost, or lower the daily amount or raise the ads per day
- Treat ads as a way to offset free-tier cost, not as profit. Real income is bought credits and plans
- Turn it into messages: how many Basic messages one ad view pays for at the measured cost. On a cheap hosted model a web ad may pay for dozens of messages. On a dearer one, only a few. Set the daily ad credits to match
- Report in `reports/phase_11.md`: revenue per view, cost per 200 credits, the ads per day needed to break even, and what happens if eCPM falls by half

## Protecting the economy
- Fake or duplicate accounts farming daily credits, promo codes and ads: limits per device, per payment method and per address, and flags for the admin
- A free-credit budget and alerts (see above)
- Spend order: earned credits first (soonest expiry first), then bought credits, so bought credits are used last and never lost
- Admin can adjust, revoke or freeze credits with a reason, and the ledger is never edited, only added to
- Clear emails or in-app notices when credits are about to expire

## App changes (Phase 9 app)
- A rewards screen: the check-in button, the streak, achievements with progress, a promo code box and the daily ad credits with the week view
- Balance split into expiring and non-expiring credits, with the next expiry date
- The model picker with the price and the real differences in plain words
- Never use dark patterns: no fake countdowns, no hiding the price, and a clear way to refuse ads

## Tests
- Check-in: once per day, a streak counts correctly, two devices at once give one claim, time-zone edge cases
- Expiry: earned credits expire on day 30, spend order, ledger totals still equal the balance
- Promo codes: single use per account, expired and used-up codes, guessing is rate-limited
- Achievements: can't be claimed twice or faked, and fake activity doesn't count
- Daily ad credits: no credit without server confirmation, one claim per day, catch-up works inside a week, missed days are lost when the week resets, future days can't be claimed, the 1,400 weekly cap holds, time-zone changes can't give extra claims
- Launch content cap: every account is held at `mild`, and nothing in a request, setting or account can raise it
- Free-credit budget alert fires
- Margin: a simulated heavy user costs less than their plan pays, on every plan

## Done when
`reports/phase_11.md` shows each model's real cost and real differences, the credit economy simulated for 1,000 users (free credits given, credits spent, hosting cost, ad revenue, revenue from bought credits and plans, and the margin for a heavy user on each plan), and the list of legal and ad-network items to check before launch.
