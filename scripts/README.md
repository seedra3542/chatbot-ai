# Running the Mimir server

## Start and stop

- **Start:** double-click `scripts\start_mimir.bat` (or run `.venv\Scripts\python -m server.api.run`). A window opens,
  llama-server loads the model in the background, and the API listens on `http://127.0.0.1:8780/`. While the model
  loads, `GET /v1/status` says `loading`; replies sent meanwhile wait for it.
  - `start_mimir.bat --fallback` uses the smaller fallback model.
  - The first start creates the access token in `.env` and says so. Show it with
    `.venv\Scripts\python -m server.api.admin token --show`. It also creates `.llama-server.key`, the key llama-server
    needs for every request (never share or commit it).
  - If another program already uses llama-server's port (8080), Mimir does not start the model and `GET /v1/status`
    says so. Close that program (a llama-server Mimir started earlier with the same key is used as it is).
- **Stop:** double-click `scripts\stop_mimir.bat` (or `.venv\Scripts\python -m server.api.run stop`), or press Ctrl+C
  in the server window. A reply that is being written is stopped and its lines so far are kept; llama-server is
  stopped and an exit backup is made. If the server has not stopped after 30 seconds, the stop script ends it and
  llama-server with `taskkill`.
- **Only one server at a time.** A second start says Mimir is already running. The lock is
  `userdata\run\mimir.lock` (with the process id in `mimir.pid`); Windows releases it when the server ends, even after
  a crash, so it never needs deleting by hand.
- **Do not use the command-line chat (`python -m server.chat_cli`) while the server runs.** Both would write the same
  chats. Stop the server first.
- **Logs** (no chat text): `userdata\logs\api.log` (one line per request, plus model events such as "model ready in
  8.1s" or "llama-server stopped by itself; restart 1"), `userdata\logs\llama-server.log` (llama-server's own output;
  the previous run's is kept as `llama-server.log.prev`).

## If llama-server crashes

The server restarts it by itself (`config.toml` `[api] restart_on_crash`). If it crashes more than
`max_restarts_per_hour` (5) times within an hour, the server gives up: `GET /v1/status` says `error` and replies
fail with `model_unavailable` until you restart Mimir. A reply that was being written when the crash happened ends as
`failed`, and the lines written so far are kept.

## Unloading the model when idle (optional)

`[api] idle_unload_minutes` (0 = never, the default). With, say, `30`, the model is unloaded after 30 minutes with no
reply and no background memory work, which frees about 4.4 GB of graphics memory and the RAM llama-server uses. The
next reply loads it again first: the phone gets a `loading` event with the expected wait
(`expected_seconds`, the last measured load time), and `GET /v1/status` shows `model.state: "unloaded"` and
`model.last_load_s`. Pending memory jobs also reload it.

**How long a reload takes:** measure it on this PC with Mimir stopped:

```
.venv\Scripts\python scripts\measure_reload.py --runs 3 --out reports\phase5_data\reload.json
```

It starts and stops llama-server 3 times and prints each load time. The first load after a reboot reads the model
from disk; later ones usually come from Windows' file cache and are faster, and that is the typical wait after an
idle unload. The running server also records every load in `api.log` and in `/v1/status`.

## Start with Windows (optional)

`scripts\install_autostart.ps1` adds a Task Scheduler task that starts Mimir (minimized) 30 seconds after you sign in.
You run it yourself; nothing in Mimir runs it:

```
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
powershell -ExecutionPolicy Bypass -File scripts\uninstall_autostart.ps1     (to remove it)
```

It only adds a task for your own account. If Windows refuses, put a shortcut to `start_mimir.bat` in your Startup
folder instead (Win+R, `shell:startup`).

## Sleep and power

The phone can only reach Mimir while the PC is **on and awake**. Sleep or hibernation stops everything, and the
phone cannot wake the PC over Tailscale. Mimir does not change any power setting. If you want it reachable while you
are away, you can change these yourself in Windows Settings > System > Power & battery > Screen, sleep & hibernate
timeouts:

- "Make my device sleep after" (when plugged in): **Never**. Turning the screen off is fine; it does not stop Mimir.
- Hibernate (if shown): **Never**.

This costs electricity: the PC stays on. Windows Update may still restart the PC; with the autostart task Mimir starts
again after you sign in (it does not start before sign-in).

## Reaching it from the phone (Tailscale Serve)

The server listens on this PC only (127.0.0.1). The phone reaches it through **Tailscale Serve**, which gives a
private HTTPS address inside your own tailnet. Never use Tailscale Funnel (that would put it on the public internet)
and never open router ports. After installing Tailscale on the PC and the phone and signing in to the same account,
with MagicDNS and HTTPS certificates turned on in the Tailscale admin console (DNS page):

```
tailscale serve --bg --https=443 http://127.0.0.1:8780
tailscale serve status          (shows the https://<pc-name>.<tailnet>.ts.net/ address)
tailscale serve reset           (turns it off again)
```

Then open `https://<pc-name>.<tailnet>.ts.net/test` on the phone (the TEMPORARY test page) and paste the token once.
Check the current Tailscale documentation (tailscale.com/kb/1242/tailscale-serve) before running these, as the
commands have changed between versions.
