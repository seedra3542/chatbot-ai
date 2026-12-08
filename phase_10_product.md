# Phase 10: Product (accounts, credits, limits, hosting)

Mimir so far is a prototype for one person on one PC. This phase turns it into a service other people pay for. **Do not start it until I say so**, and do the "Before building" section first. Read `CLAUDE.md`, `API.md` and the Phase 5 and Phase 9 docs.

## Before building: decisions and checks
Report on each of these and wait for my answers. Nothing here is legal advice, so list what needs a lawyer.
1. **Model licence.** Read the licence and prohibited use policy of the chosen base model. Can I use it commercially, host it for others, and sell access? Does it restrict sexual content? Do the same for the training data in `SOURCES.md`. If anything is unclear, say so and give alternatives
2. **Hosting cost.** My PC (RTX 4060, 8 GB) can serve me, not paying users. Compare hosted model APIs (pay per token; see `phase_5b_provider_layer.md`) and rented GPU options (a rented GPU by the hour, a serverless GPU service, a dedicated server) for the model: price per million tokens or cost per hour, how many users at once, cost per message at our reply sizes, load time and idle cost. Give a table and a recommendation. Ask before renting or spending anything. Use the measured cost per message from the Phase 5B bake-off, not list prices: reply length, retries, memory calls and cache hits change the real cost a lot
3. **Age and adult content.** The 18+ self-declaration works on my own PC. A public service needs real age verification before any `explicit` content, plus advice on the law where my users are. Until then the `explicit` level stays off for everyone
4. **Payments.** Use an established payment provider. Mimir never sees or stores card numbers
5. **Privacy and data.** What is stored per user, where, for how long, who can read it (not me by default), how a user exports or deletes everything. If hosted models are used: which providers see the chat text, what they keep, whether they train on it, and where they are. Use only providers and settings that don't train on or keep chats, say so plainly in the privacy policy, and have the UK GDPR side checked by a professional
6. **Provider terms.** Read the router's and each provider's terms: bans on reselling or building a competing service, who is responsible for end users' content, content rules per model, and rules on price changes and removed models. If a clause is unclear, ask the provider and keep the answer

## Accounts
- Sign-up and login with email plus a password or a one-time code, or a trusted login provider. Passwords stored only as strong salted hashes
- Email verification, password reset, and delete-my-account that really deletes the data
- Sessions and device tokens that can be revoked. Rate-limit login attempts
- Each account has its own characters, stories, personas, chats, memories and settings, kept apart from every other account. A test must prove one account can never read another's data
- Roles: user and admin. The admin tools never show chat text unless a user reports a problem and agrees
- Replace the single shared token from Phase 5 with per-account auth

## Metering
- For every reply record: account, chat, model, provider, input tokens (and how many were cached), output tokens (including any hidden reasoning tokens), time to first text, total time, retries, result (finished, stopped, failed) and the credits charged. **Never store the chat text in the usage log**
- Count tokens from the server's own numbers, not guesses
- Background jobs (memory extraction and summaries) are metered too, as their own entries, so I can see their real cost
- Retries and failed or cancelled replies are charged by a clear rule that I set. The default is that a user is not charged for a failed reply, and is charged only for tokens produced on a stopped one
- Usage can be viewed per account, per model and per day, and exported

## Cost table
- A config file, `models_pricing.toml`, with one entry per model: name, what it is for, credits per message at each reply length (short, normal, long), and optionally credits per 1,000 input and output tokens
- Set the prices from the measured real cost (Phase 10 hosting table) plus the app-store fee (15-30%), the payment fee and a margin that I choose. Show the maths in the report
- For hosted models, use the provider's real per-token prices with the date they were checked, and add the memory and summary calls and the retries. Alert when a provider changes a price or removes a model, and keep a fallback model for each tier
- Models can be added, retired or repriced without code changes. A price change applies from the next message and never alters past records
- Show the price before a message is sent (the app shows "this costs N credits") and what it actually cost afterwards

## Credits
- A balance per account with a ledger: every change is a row (purchase, monthly allowance, spend, refund, adjustment) with the time and the reason. The balance is the sum of the ledger
- Reserve the maximum cost before generating, then settle on the real cost when the reply ends, so the balance can never go below zero, even with several requests at once
- Credits come from payment-provider purchases, an optional monthly allowance, and admin grants. Provider webhooks must be checked and handled exactly once
- Refunds and adjustments by an admin, always with a reason
- Expiry rules, if any, are decided by me and shown to the user

## Limits
- **Hard output cap per message**, enforced by the server (the model's maximum tokens), set by model and length. A reply can never cost more than the credits reserved for it. This is the main protection against runaway cost
- Message limits per account: per minute, per day and per month, per plan. The numbers live in config
- A cap on prompt size per account (history and memory size), so one chat can't use the whole slot
- Free tier, if any: small daily allowance, cheapest model only
- One reply at a time per account, and a queue with a visible position when the servers are busy. A maximum queue time, then a clear "try again" message
- Clear messages in the app when a limit or the balance stops a message. Never silently drop a message
- Abuse protection: spam and bot signup checks, and per-address rate limits
- An emergency switch to pause all generation, and an alert when spend per hour goes above a limit I set, and a daily cap on provider spend that stops generation until I raise it

## Serving many users
If the models are hosted by an API provider, this section is about the Mimir server (queue, per-account limits, retries, fallback models), not about GPU slots.

- The prototype runs two fixed slots for one user. Design a serving setup for many: how many users per GPU, how slots or batching are shared, and how the cache for each chat is kept or dropped
- Memory (the background jobs) must not slow replies: queue it behind live chat, or run it on separate capacity
- Per-account storage in a database that supports many users (not a single SQLite file on a PC), with backups and a tested restore
- Health checks, restarts, logs without chat text, and basic monitoring for errors, queue length, speed and cost
- Stream replies as they are generated (word by word, checked at sentence ends) so a 30-60 second reply feels fast. Handle dropped connections without double-charging

## App changes (Phase 9 app)
- Sign-up, login and account screens, a credit balance and history, the price of each model, and a model picker if more than one model is offered
- A "this costs N credits" hint on the send button, a low-balance warning and a buy-credits flow through the payment provider
- Limits and queue messages, and settings for export and delete my data
- Remove the PC-only controls. The 18+ setting follows the age-verification rules above

## Admin
A simple private dashboard: users, balances, usage and cost per model and per day, revenue against hosting cost, failed payments, reports, abuse flags, a pricing editor and the pause switch. No chat text.

## Security and safety
- Review the whole API again for multi-user risks (one user reaching another's data, injection through card text, file upload abuse, token theft)
- Keep the content rules (levels, under-18 and childlike checks) running on the server, with no way for the client to turn them off
- Provider API keys live only on the server (environment or a secrets store), never in the app, the repo, the logs or a chat. Each key has a spend limit, and is rotated on any doubt
- A report button for replies, and a process for handling reports
- Terms of service, a privacy policy and age rules: I'll get these written or checked by a professional. List what they have to cover

## Tests
- Two accounts: neither can read, edit or delete anything of the other's, through the API or by guessing ids
- Credits: ledger always equals the balance, reservations settle correctly, simultaneous requests can't overspend, a failed or stopped reply follows the rule, duplicate payment webhooks are applied once
- Limits: the output cap holds on every model and length, daily and monthly limits stop messages with a clear message
- Load: many simulated users at once, with the measured speed, queue time and cost per message, compared with the hosting table
- Provider outage: the fallback model is used and the user is not charged twice. The provider spend cap stops generation
- Restore a backup, delete an account and confirm that the data is gone

## Done when
`reports/phase_10.md` has the licence and hosting findings, the pricing table with its maths, test results and a launch checklist that lists what still needs a lawyer, payment setup and age verification.
