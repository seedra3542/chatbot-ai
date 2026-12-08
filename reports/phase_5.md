# Phase 5 report: server and phone access

Date: 2026-12-08. Model: Gemma 4 E4B-it Q5_K_M, untrained. Status: **built and tested on the PC. The "Done when"
check (phone on mobile data) still has to be done by you, because Tailscale is not installed on this PC.** One live
defect (a crash mid-reply gave `internal_error`) was fixed after the live run, but the fix has not been tried live yet.

## What was built

- **HTTP API** (`server/api/`, spec in `API.md`): versioned `/v1/` paths, one error shape with fixed codes, paged lists.
  Standard library only (`http.server`), no new dependencies.
  - **Titles:** characters, stories, personas and lore: create, read, edit, duplicate, archive, restore, delete
    (asks for `confirm=true`), import and export, tags, drafts, starting scenarios.
  - **Pictures:** upload PNG, JPG or WebP (size limit, checked, saved again as PNG with metadata removed, scaled down to
    2048 px), WebP thumbnails (256 and 768 px), signed picture links so the token never goes in a URL.
  - **Library:** recently played, my titles, search (name, description, tags), recent searches (20 kept, remove one or
    all), favorites, drafts.
  - **History and chats:** chat list with title, cover, last message preview and time; start a new chat or continue one.
  - **Messages:** send, streamed replies, every Phase 4 message action (regenerate, swipe, continue, resend, edit,
    delete, trash and restore, branch, pin, rate, stop, auto progress), status line per reply, info panel, speaker
    images.
  - **Settings:** per chat and defaults for new chats (including avatars and user notes), my slash commands, user
    notes, memories, side notes, ratings, and the `innocence` toggle. **The 18+ flag and the content level are never
    in any answer, and a request that tries to set the flag gets 403.**
  - **Status:** `GET /v1/status` says loading, ready, busy or error, with the model state and last load time.
- **Streaming and the queue** (`server/api/stream.py`): one reply is written at a time; others wait in a queue with
  their position. Replies stream as server-sent events with ids 1, 2, 3..., so a phone that drops can resume with
  `Last-Event-ID` (or `?after=`). The reply is finished and saved even if the phone goes away. A `client_message_id`
  makes a message sent twice count once. A crash or restart marks unfinished requests as interrupted.
- **Model supervisor** (`server/api/run.py`): starts llama-server, restarts it if it crashes (at most 5 times an hour,
  then "error"), optional unload when idle, and reload on the next reply. llama-server now needs a key
  (`.llama-server.key`), has CORS limited, and `/slots` and `/metrics` off.
- **Security:** both servers listen on 127.0.0.1 only (anything else is refused at start). A long random token is
  needed for every call except `/v1/ping` and `/test`. Wrong tokens are rate-limited without locking out the right
  token. Host header check (127.0.0.1, localhost, `*.ts.net`). No chat text, request bodies, query strings or token in
  any log. No telemetry.
- **One-click start and stop:** `scripts/start_mimir.bat`, `scripts/stop_mimir.bat`, optional start with Windows
  (`scripts/install_autostart.ps1`, which you run yourself; nothing in Mimir runs it). Details in `scripts/README.md`.
- **TEMPORARY test page** at `/test` (`server/api/static/test.html`): one static page, no framework. It asks for the
  token once, lists chats, starts a new one (story and persona), shows history, sends, streams the reply, and has Stop
  and Regenerate. It uses only the public `/v1/` API, writes chat text only as plain text, and never shows the 18+
  flag or the content level. Phase 9 replaces it.
- **Database schema 4:** `api_requests`, `favorites`, `recent_searches`.

### How to start and stop
- Start: double-click `scripts\start_mimir.bat` (or `.venv\Scripts\python -m server.api.run`). The API answers in
  about 2 s; the model is ready about 40 s later. `start_mimir.bat --fallback` uses the Q4 model.
- Stop: double-click `scripts\stop_mimir.bat` (or `.venv\Scripts\python -m server.api.run stop`), or Ctrl+C in the
  server window. A reply being written is stopped with its lines kept, llama-server stops and an exit backup is made.
- Do not use the command-line chat while the server runs (both would write the same chats).

### The token
- It lives in `.env` in the project folder (`MIMIR_API_TOKEN=...`). The first server start creates it and says so.
  `.env` is never committed.
- Show it: `.venv\Scripts\python -m server.api.admin token --show`
- Change it: `.venv\Scripts\python -m server.api.admin token --rotate`. The old token stops working at once, with no
  restart. Type the new one into the phone.

## Tests

**Unit tests: 771 run, all pass** (91.6 s, `.venv/Scripts/python -m unittest discover -s tests`, run for this report, fake models,
no GPU). Phase 4 ended with 528. New: `tests/test_api_core.py`, `test_api_stream.py`, `test_api_library.py`,
`test_api_chats.py`, `test_api_ops.py`, `test_api_e2e.py` (the real entry point over HTTP) and `test_review5.py`
(regression tests for the review). No existing test was weakened. Three tests changed with the contract, each to a
stricter or wider check: the lockout test (the right token now gets through while wrong ones get 429), and two key
lists that gained `clean_font` and `status_line`. One OPS test was made stricter (the exit backup must really contain
the database and definitions).

**Adversarial review:** 24 issues claimed, **22 confirmed, all fixed**, each with a regression test. The main ones:
llama-server was open to any local program or web page (now needs a key); chat imports skipped the minor-romance
checks; a stale "ready" after a crash; Stop did not work while the model was loading; picture links changed on every
answer so the phone could not cache them; the test page could hang on a silent connection. Two claims were rejected
(the phone can change ages, which is editing a card, not setting the level; a landscape notch layout detail).

**Bugs found while joining the parts:** the exit backup always failed (it ran after the database was closed), and
llama-server's host was not checked. Both fixed.

## Live measurements (real model, `tests/phase5/live_eval.py`, raw data in `reports/phase5_data/`)

Run on a throwaway copy of the project and of the test fixtures; the real `userdata/` and `.env` were not touched.
The desktop already used 3.1 GB of VRAM (video wallpaper, browsers, Discord, Steam).

**Stale:** this run was made **before** the review fixes, which changed streaming, the supervisor and llama-server's
start flags (API key, CORS, no `/slots`). The numbers below should be close, but the live suite must be run again.
These items in particular are untested live: that llama-server b12977 accepts the new key and CORS flags as its help
says, and the crash-mid-reply fix.

| Target (CLAUDE.md) | Goal | Phase 5 result | Met? |
|---|---|---|---|
| First words, normal turn | under 3 s | median 0.92 s, max 1.07 s, 0 of 10 over 3 s (over HTTP, streamed) | Yes |
| First words, first reply after any model start | under 3 s | **3.7-4.5 s** (cold prompt cache) | **No** |
| Generation speed | 10+ tokens/s | 36.3 tokens/s as the client sees it (39.7 in llama-server) | Yes |
| Correct output format | 98%+ | 133 lines, 0 bad (100%) | Yes |
| Writes my character | under 2% | 0 in 10 replies | Yes |
| RAM, all Mimir processes | 10 GB max | peak working set **4.83 GB**; committed **9.16 GB** (close to the line); free system RAM fell to 1.39 GB | Yes, tight |
| VRAM (reported separately) | - | about 4.2 GB for Mimir; 7.33 of 8.19 GB on the whole GPU, so 0.86 GB headroom; no spill | - |
| Side notes, recall, knowledge leaks | - | not measured in Phase 5 (no model change) | - |

Other live results:

| Item | Result |
|---|---|
| Start (start script) | API answers in 2.3 s; ready at 40-46 s (model load 40.2 s) |
| Stop (stop script) | 1.1-1.3 s, clean, nothing left listening, exit backup complete (3 of 3) |
| Listening ports | `127.0.0.1:8080` (llama-server) and `127.0.0.1:8780` (Mimir) only. No 0.0.0.0 or IPv6 |
| **Reload after idle unload** | `measure_reload.py`: **36.1, 35.7, 36.3 s**. In the server: unloaded 31 s after the last work (0.5 min setting), VRAM 7.36 to 3.15 GB; next message got a `loading` event with an accurate `expected_seconds` (37-38), **first words 41.2-41.9 s** (3 of 3 done) |
| **Restart after crash** (llama-server killed while idle) | status showed loading within 0.8 s, ready again in 42.4 s, next message done (first words 4.5 s) |
| Crash mid-reply | the 2 lines so far were saved as partial and Regenerate worked after the restart (ready in 39.7 s). **The phone got `internal_error` (defect). Fixed afterwards: it now ends `model_unavailable` or keeps the lines; not yet tried live** |
| Drop mid-stream, resume | resumed with Last-Event-ID after 5 s: no gaps, no repeats; 13 lines streamed = 13 saved |
| Drop and never come back | reply finished 6.2 s later and was saved complete |
| Same message sent twice | answered once (200 duplicate, same stream); same id with a different text: 409 |
| Two chats at once | one ran, one queued (positions 2 then 1), no overlap; a third message to the busy chat: 409 `chat_busy` |
| Stop | stopped 0.05 s after the call, lines kept; stopping a queued reply cancels it cleanly |
| Regenerate and swipe | versions 1 of 2 / 2 of 2, swipe back and forth works |
| `/test` page | served without a token, with a CSP; a headless run of the page's own script against the live server opened a chat, streamed a reply (1 to 12 lines over 5 s), regenerated and stopped; 0 calls outside `/v1/` |
| Privacy | 8 phrases from my messages searched in every log: none found; the token is in no log |

Why loading is slow: the model file is on D:, a hard disk (about 145 MB/s for 5.1 GB), and with little free RAM
Windows cannot keep it in its file cache. Every start, crash restart and idle reload costs about 36-42 s.

## Using it from your phone (Tailscale Serve)

Tailscale Serve gives Mimir a private HTTPS address that only your own devices, signed in to your Tailscale account,
can reach. **Never use Tailscale Funnel** (that puts it on the public internet) and never open router ports. Mimir
itself keeps listening on 127.0.0.1 only; Tailscale passes the phone's requests to it.

Commands checked against the Tailscale docs: "Tailscale Serve" (tailscale.com/kb/1242, last validated 26 Jan 2026)
and "Enabling HTTPS" (tailscale.com/kb/1153, last validated 10 Dec 2025), read on 2026-12-08.

1. **Install Tailscale on the PC.** Download it from https://tailscale.com/download (Windows), install, and sign in.
   Remember which account you used (Google, Microsoft, GitHub...).
2. **Install the Tailscale app on the phone** (App Store or Google Play) and sign in with the **same account**. Turn
   the app's connect toggle on. Both devices now appear on https://login.tailscale.com/admin/machines.
3. **Turn on MagicDNS and HTTPS certificates** (once): in the admin console open the **DNS** page, enable
   **MagicDNS** if it is off, then under **HTTPS Certificates** select **Enable HTTPS**. Tailscale warns that machine
   names and the tailnet name go into a public certificate log; that publishes the names only, not access.
4. **Start Mimir** on the PC (`scripts\start_mimir.bat`).
5. **Start Serve** in a terminal on the PC:
   ```
   tailscale serve --bg --https=443 127.0.0.1:8780
   ```
   `--bg` keeps it running after the terminal closes, and it comes back after a reboot. (The form
   `http://127.0.0.1:8780` also works.)
6. **Find the address:**
   ```
   tailscale serve status
   ```
   It shows `https://<pc-name>.<tailnet>.ts.net` (for example `https://desktop-abc.tail1234.ts.net`). The same name is
   on the admin console's Machines page.
7. **Get the token** on the PC: `.venv\Scripts\python -m server.api.admin token --show`. Send it to your phone in a
   private way (or type it).
8. **On the phone**, with the Tailscale toggle on, open `https://<pc-name>.<tailnet>.ts.net/test`. The very first
   visit can take a few seconds while the certificate is issued. Paste the token once; the page keeps it on that
   phone.
9. It works on **mobile data** as well as Wi-Fi, as long as the Tailscale app is connected and the PC is on, awake,
   and running Mimir.

**To turn Serve off:** `tailscale serve --https=443 127.0.0.1:8780 off` (or `tailscale serve reset`, which clears all
Serve settings). If the token was ever shown to someone else, run `token --rotate`.

## Power settings (read only; nothing was changed)

Read with `powercfg` (`reports/phase5_data/power_readonly.txt`):
- Plan: Balanced.
- Plugged in: sleep after **Never**, hibernate after **Never**, screen off **Never**. So the PC does not sleep by
  itself and can answer the phone while you are away.
- On battery (not used by a desktop): sleep after 10 minutes.
- Sleep states available: S3 sleep and hibernate; hybrid sleep is not available. Wake timers are enabled.

What this means: **nothing needs changing today.** The phone cannot wake a sleeping PC over Tailscale, so if you ever
put the PC to sleep (Start > Power > Sleep) or change the plan, Mimir is unreachable until you wake it. A Windows
Update restart also stops it; with the optional autostart task it comes back only after you sign in. If you want, I
can change a power setting, but **I will ask you first** and have changed nothing.

## "Done when" check: what you still need to do

From your phone on **mobile data** (Wi-Fi off):
1. Follow steps 1-8 above.
2. **Test request:** open `https://<pc-name>.<tailnet>.ts.net/v1/ping`. Success: the page shows `{"ok": true}`.
3. **Test page:** open `.../test`, paste the token, tap New chat, pick `Jinyun` (or any story) and your persona,
   start, and send a short message.
   Success: the reply appears **line by line** as it is written, within a few seconds (up to about 45 s if the model
   was still loading; the page says so). Then try Regenerate and Stop once.
4. Tell me the result. If it fails, note what the page or the browser says (for example "unauthorized", a certificate
   warning, or "site can't be reached") and whether the Tailscale toggle was on.

## Known problems and missed targets

1. **Live results are stale** after the review fixes (see above). The live suite (`tests/phase5/live_eval.py --run
   main` and `--run idle`) must run again, including a crash mid-reply.
2. **Model load takes 36-42 s** every time (start, crash restart, idle reload) because the model is on a hard disk.
   Idle unload is off by default for this reason.
3. **First reply after any model start: 3.7-4.5 s** to first words (target under 3 s). Normal turns are about 1 s.
4. **Committed memory peaks at 9.16 GB** (10 GB line); free system RAM fell to 1.39 GB with desktop apps open.
5. **VRAM headroom 0.86 GB** with your usual desktop load; a GPU-heavy app could make the model spill and slow down.
6. `tests/phase2/long_eval.py` reads llama-server's `/slots`, which is now off, so that old live script will fail.
7. If a llama-server started by the command-line chat is still loading when the API server starts, the server may
   report "port taken" instead of reusing it. Rare, untested.
8. In a crash mid-reply where the engine had already accepted some lines, the reply may end "done" with those lines
   rather than "failed". Either way it is no longer `internal_error`.
9. `server/memory/jobs.py` may write traceback text to `logs/jobs.log` in rare errors, and its log handle is never
   closed (from Phase 3; outside Phase 5's files). A failed backup leaves a broken backup folder behind (from Phase 3).
10. `GET /v1/settings/slash-commands` lists the reserved command name `/level` among the built-in commands. It is a
    name only; sending it gets 400. Could be hidden.
11. The test page's story list includes `sty_minor001` (a test story with a 12-year-old); romance is locked in code
    there. It only appears on test data.
12. The phone test on mobile data is not done (needs you; see above).
13. From Phase 4, still open: recall after 300 messages 67%, secret leaks 11-17%, the childlike phrase-list gap, long
    reply repetition and padding. Phase 5 did not change the model or the prompt.

## Recommendation before Phase 6

1. **Do the phone test** above and tell me the result.
2. **Re-run the live suite** on the final code (main and idle runs, plus a crash mid-reply) to confirm the review
   fixes against the real llama-server.
3. **Move the model files to the C: SSD** (34 GB free) and point `config.toml` at them: this should cut the 36-42 s
   load a lot and makes idle unload worth using. Ask-first item only if you want me to do the move.
4. Optionally lower `cache_ram_mib` (2048 now) to get further from the 10 GB committed-memory line.
5. Then Phase 6 (training data).

## Files
- Code: `server/api/` (`app.py`, `http.py`, `auth.py`, `admin.py`, `routes_core.py`, `routes_library.py`,
  `routes_chats.py`, `stream.py`, `sessions.py`, `run.py`, `static/test.html` TEMPORARY), `server/library/thumbs.py`,
  `server/library/prefs.py`, changes in `server/library/`, `server/memory/db.py` (schema 4), `server/memory/store.py`,
  `server/engine/llm.py`, `server/engine/engine.py`, `server/chat_cli.py`
- Docs and config: `API.md`, `STRUCTURE.md`, `README.md`, `scripts/README.md`, `config.toml` (`[api]`), `.gitignore`
- Scripts: `scripts/start_mimir.bat`, `stop_mimir.bat`, `install_autostart.ps1`, `uninstall_autostart.ps1`,
  `measure_reload.py`
- Tests: `tests/test_api_*.py`, `tests/test_review5.py`, `tests/api_helpers.py`; live scripts in `tests/phase5/`
- Data: `reports/phase5_data/` (`live_main.json` and `live_idle.json` may contain reply text from test chats)
