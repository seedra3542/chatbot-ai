# Mimir

A local roleplay AI for one person. It runs on your own PC with a local model (Gemma 4 E4B through llama.cpp), remembers the story, and later will be used from a phone app. The project is built in phases with Claude Code; see "Working on it" below.

**Status:** Phases 1-4 are done and Phase 5 (the server for the phone) is built. See `PROGRESS.md` for what is finished and what is next.

## What you need
- Windows 10/11 (the commands below are for Windows; paths use `.venv/Scripts/`)
- An NVIDIA GPU with 8 GB VRAM or more, and a driver that supports CUDA 12.4
- 16 GB RAM
- Python 3.14
- About 6 GB of free disk for the model, plus 1 GB for llama.cpp

## Setup (once)
Run these from the project folder (Git Bash or PowerShell).

1. **Python environment**
   ```
   python -m venv .venv
   .venv/Scripts/python -m pip install -r requirements.txt
   ```

2. **llama.cpp (the model server).** Download both zips from the llama.cpp release **b12977** and unzip them into the same folder, `tools/llama-b12977/`:
   - https://github.com/ggml-org/llama.cpp/releases/download/b12977/llama-b12977-bin-win-cuda-12.4-x64.zip
   - https://github.com/ggml-org/llama.cpp/releases/download/b12977/cudart-llama-bin-win-cuda-12.4-x64.zip

   Check it: `tools/llama-b12977/llama-server.exe --list-devices` should list your GPU.

3. **The model.** Download `gemma-4-E4B-it-Q5_K_M.gguf` (5.5 GB) into `models/unsloth_gemma-4-E4B-it-GGUF/`:
   - https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/resolve/bfc15c3822/gemma-4-E4B-it-Q5_K_M.gguf

   Optional fallback (smaller): `gemma-4-E4B-it-Q4_K_M.gguf` from the same page, into the same folder (used with `--fallback`).

   The paths are set in `config.toml` (`[server]`). Change them there if you put the files elsewhere.

4. **Your data folder.** `userdata/` is never in git (it holds your characters, chats and settings). Start from the sample characters and stories:
   ```
   cp -r tests/fixtures/userdata userdata
   ```

## Run it
**Tests** (no GPU needed):
```
.venv/Scripts/python -m unittest discover -s tests
```

**Chat** (starts llama-server for you and stops it on exit):
```
.venv/Scripts/python -m server.chat_cli --story sty_jinyun01 --player ply_hyun0001    # new chat
.venv/Scripts/python -m server.chat_cli --list                                        # list chats
.venv/Scripts/python -m server.chat_cli --chat 1                                      # continue chat 1
```
Type `/help` inside the chat for every command. Ctrl+C while a reply is being written stops it; Ctrl+C at the prompt quits.

How to write messages:

| You type | Meaning |
|---|---|
| `*text*` | An action or scene direction |
| plain text | Your character speaking |
| `(text)` | A side note to Mimir; characters never hear it |

Example: `*I lower the sword* I'm done for today. (keep Jinyun strict but not cruel)`

**Characters, stories, personas and lore** (create, edit, pictures, import/export):
```
.venv/Scripts/python -m server.library.cli --help
```

**The server** (for the phone; Phase 5). Starts llama-server and the API on `http://127.0.0.1:8780/` (this PC only):
```
scripts\start_mimir.bat                                  # or: .venv/Scripts/python -m server.api.run
scripts\stop_mimir.bat                                   # or: .venv/Scripts/python -m server.api.run stop
.venv/Scripts/python -m server.api.admin token --show    # the access token (made on the first start, kept in .env)
.venv/Scripts/python -m server.api.admin token --rotate  # a new token; the old one stops working at once
```
The phone reaches it through **Tailscale Serve** (private HTTPS inside your own tailnet); never Tailscale Funnel and never an open router port. The steps, power settings, crash restarts and idle unloading are in `scripts/README.md`; the endpoints are in `API.md`. `http://127.0.0.1:8780/test` (or `/test` on the Tailscale address) is a **temporary** test chat page; the Phase 9 phone app replaces it. Do not run the command-line chat while the server runs: both would write the same chats.

**Account settings** are in `userdata/settings.json` (your own slash commands, defaults for new chats). The 18+ setting can only be changed from the PC:
```
.venv/Scripts/python -m server.library.admin adult --status
```

## Where things are
| Path | What |
|---|---|
| `CLAUDE.md` | The master spec: goals, targets, rules. Read first |
| `STRUCTURE.md` | File and database formats (the source of truth) |
| `PROMPT_FORMAT.md` | How the prompt to the model is built |
| `PROGRESS.md` | What is done, decisions, known problems, next step |
| `phase_*.md` | The task for each phase |
| `reports/` | One report per phase, with measurements |
| `SOURCES.md` | Every download, with licence and version |
| `config.toml` | Model, ports, lengths, sampling, switches (no secrets) |
| `server/engine/` | Parser, prompt builder, output checks, safety, chat session |
| `server/memory/` | Database, memories, summaries, background jobs |
| `server/library/` | Characters, stories, personas, lore, pictures, settings |
| `server/api/` | The HTTP server for the phone (Phase 5; `API.md`) |
| `scripts/` | Start and stop the server, optional autostart, how to reach it from the phone |
| `API.md` | Every endpoint the phone app uses |
| `server/chat_cli.py` | The command-line chat |
| `tests/` | Unit tests; `tests/phase*/` hold the live (GPU) evaluation scripts |

Never commit `userdata/`, `models/`, `datasets/`, `tools/`, `.env` or `.llama-server.key` (they are in
`.gitignore`). `.llama-server.key` is the key llama-server needs for every request, made on the first start, so no
web page or other program on this PC can use the model.

## Working on it
The project is built one phase at a time with Claude Code. To continue:
1. Open Claude Code in this folder
2. Ask it to read `CLAUDE.md`, `STRUCTURE.md` and `PROGRESS.md`, then do the next phase from its `phase_N_*.md` file, and stop when it is done
3. Check the report in `reports/phase_N.md`, then go on to the next phase

| Phase | Result |
|---|---|
| 1 Setup and model | A tested base model chosen for the PC |
| 2 Core engine | Roleplay in a command line |
| 3 Memory | It remembers and saves |
| 4 Roleplay features | Stories, images, info panel, controls |
| 5 Server | Reachable from a phone |
| 5B Hosted models | Use hosted models through an API, test them against the local model, and decide whether training is needed (not started) |
| 6 Training data | Clean data in Mimir's exact format (only if Phase 5B says training is still needed) |
| 7 Training | The fine-tuned Mimir (only if Phase 5B says training is still needed) |
| 8 Quality | Testing, tuning, comparison |
| 8B Basic and Advanced models | The cheap tiers: smaller context, shorter replies, lowest cost per message (local or hosted) |
| 9 Phone app | Play from a phone |
| 10 Product | Accounts, credits, limits, hosting (later) |
| 11 Economy | Models (Basic, Advanced, Ultra), prices, credits, achievements (later) |
| 12 Adult content | The Passion model, age verification, mature levels (after release) |

Training comes late on purpose: it must use the same prompt format as the finished engine. It may not be needed at all: Phase 5B tests hosted models first, and Phases 6-7 only go ahead if tuning a local model is still worth it.

The OOC reference screenshots (`reference/ooc/`) are not in git because they are other people's art; `reference/OOC_REFERENCE.md` describes them.
