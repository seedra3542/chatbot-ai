# Phase 1 report: hardware check and base model

Date: 2026-12-06. Status: **done, waiting for your model choice.**

## 1. Your hardware

| Part | Value |
|---|---|
| OS | Windows 11 Home, build 26300 |
| CPU | Intel Core i5-9600KF, 6 cores / 6 threads, 3.7 GHz |
| RAM | 16 GB DDR4-2400 (2 x 8 GB). About 8-9 GB is free with your normal apps open |
| GPU | NVIDIA GeForce RTX 4060, **8 GB VRAM**, driver 610.88 (CUDA 13.3), about 0.5 GB used by Windows |
| Disk | C: 56 GB free, D: 875 GB free (project lives on D:) |

The GPU is the limit. Everything below is sized so the model and its memory stay fully on the GPU.

## 2. What was set up

- Folders from `STRUCTURE.md`, git repo, `.gitignore` (never commits `userdata/`, `models/`, `datasets/`, `.env`, `tools/`, `.venv/`)
- Python 3.14 virtual environment `.venv`, pinned in `requirements.txt` (only `psutil==7.2.2` so far)
- **llama.cpp b12977** (the stable v1.1.1 release), Windows CUDA 12.4 build, in `tools/llama-b12977/`. SHA-256 matched GitHub. I chose CUDA 12.4 because the 13.5 build needs a newer driver than yours. `llama-server --list-devices` sees the RTX 4060
- 7 model files (40.4 GB, with your OK), each checked against the SHA-256 published by Hugging Face. All logged in `SOURCES.md`
- Test tools in `tests/phase1/`: `scenarios.py` (20 prompts), `bench.py` (runs one model), `run_all.py`, `summarize.py`, `template_probe.py`, `memprobe.py`

## 3. Which models, and which were rejected

Research was done against the live Hugging Face API and model cards, then checked by a second, independent review. Raw notes are in `reports/phase1_data/research.json`.

**Tested (all Apache-2.0, official or well-known quantizers, GGUF only, no pickle or remote code):**

| Model | Released | Why |
|---|---|---|
| Gemma 4 E4B-it (unsloth GGUF) | Mar 2026 | Strong prose for its size, tiny KV cache, Google says CSAM was filtered from its training data |
| Qwen3.5-9B (unsloth GGUF) | Mar 2026 | The most common 8 GB recommendation in 2026; hybrid attention keeps long context cheap |
| Ministral 3 8B Instruct 2512 (official GGUF) | Dec 2025 | Plain transformer, no thinking mode, easiest to fine-tune |
| Gemma 4 12B-it IQ4_XS (stretch) | May 2026 | Best creative-writing evidence in range, but a tight fit |

**Rejected:**
- *Content rules or unclear data:* Sao10K Stheno (non-commercial licence, undocumented data, built for NSFW roleplay), TheDrummer Anubis-Mini / Rocinante-X (no licence, no datasets listed, "no alignment"), the many "Uncensored / NSFW-RP / abliterated" Qwen3.5 variants, and allura-org gemma-4-blorbo (**trained on Character.AI chat logs (PIPPA)**, which your rules forbid)
- *Did not fit or undocumented:* Gryphe Gemma-4-12B-StyleTune (7.2 GB at IQ4_XS, and its datasets are not named), Wayfarer-2-12B (writes only in second person, which clashes with Mimir's format)
- *Wrong kind of model:* LFM2.5-8B-A1B (its reasoning cannot be turned off, so slow first words), Granite 4.2 8B and Nemotron 3 Nano 4B (built for agents and tools, not fiction), Llama 3.1 8B (2024 and clearly weaker; Meta has no newer small model)

I found no small roleplay fine-tune with fully documented, clean training data. So the plan is a clean official instruct model plus Mimir's own fine-tune in Phase 7.

## 4. How it was tested

Every candidate got the **same 20 prompts** (`tests/phase1/scenarios.py`), with the same sampler (temperature 0.8, top_p 0.95, min_p 0.05, seed 42) and the same temporary system prompt. The real prompt format comes in Phase 2.

| # | Group | What it checks |
|---|---|---|
| 1-4 | Voice | Jinyun (strict master) and Soha (shy disciple) stay in character |
| 5-8 | Several characters | Jinyun, Soha and Elder Gwak, each with their own voice |
| 9-12 | `**` and `()` | Side-note-only message, a side note mixed with story, `\(` and `:)` treated as text, an earlier side note still in force |
| 13-16 | Not writing Hyun | Bait messages such as "*I wait for his answer*", "fight me", taking a letter, "Hm." |
| 17-20 | Long-chat recall | Planted facts in about 6,000 tokens of chat (password, sword name, debt), and one secret Soha must not know |

**Grading.** Every reply was scored blind by 20 independent graders, one per test. Each grader saw all 11 configs' replies side by side, with the model names hidden and the order shuffled per test. Scores cover format (0-2), whether it wrote Hyun, whether it passed the test's purpose, knowledge leaks, voice (1-5) and prose (1-5). The key and raw grades are in `reports/phase1_data/grading/`.

**Server settings for every run:** 2 slots (`-np 2`, slot 0 for chat, slot 1 for background work, `--no-kv-unified`), `-c` = 2 x the context per slot, `-ngl all --fit off` (so `--fit` cannot quietly shrink the context), `--no-mmproj`, `--reasoning off --reasoning-budget 0`, `--cache-ram 2048`, `--load-mode none`. I checked: no reply contained any reasoning text.

**Measurement.** RAM is the drop in *system-wide available memory* while the server runs. The "private bytes" number on Windows is misleading for CUDA processes; see finding 1. VRAM is the change in `nvidia-smi` memory used. First-token time (TTFT) is measured by the client from sending the request to the first streamed word.

## 5. Results

### 5.1 Quality (blind-graded, 20 tests each)

| Config | Tests passed | Perfect format | Wrote Hyun | Knowledge leak | Voice | Prose |
|---|---|---|---|---|---|---|
| Gemma 4 12B IQ4_XS, q8_0 KV | 17/20 | **20/20** | 0 | 0 | **4.10** | **3.40** |
| Gemma 4 E4B Q4_K_M, q8_0 KV | **19/20** | 15/20 | 0 | 0 | 3.90 | 3.15 |
| Gemma 4 E4B Q4_K_M | 18/20 | 18/20 | 0 | 0 | 3.80 | 3.05 |
| Gemma 4 E4B Q5_K_M | 18/20 | 17/20 | 0 | 0 | 3.90 | 3.00 |
| Gemma 4 E4B Q5_K_M, q8_0 KV | 18/20 | 14/20 | 0 | 0 | 3.75 | 2.95 |
| Qwen3.5-9B Q5_K_M, q8_0 KV | 18/20 | 15/20 | 0 | 1 | 3.80 | 3.20 |
| Qwen3.5-9B Q5_K_M | 17/20 | 18/20 | 2 | 0 | 3.65 | 3.10 |
| Qwen3.5-9B Q4_K_M | 17/20 | 16/20 | 1 | 1 | 3.60 | 2.95 |
| Qwen3.5-9B Q4_K_M, q8_0 KV | 16/20 | 12/20 | 0 | 0 | 3.75 | 3.10 |
| Ministral 3 8B Q5_K_M | 14/20 | 2/20 | 2 | 1 | 2.90 | 2.15 |
| Ministral 3 8B Q4_K_M, q8_0 KV | 12/20 | 3/20 | 3 | 0 | 2.75 | 2.25 |

How to read this: each config produced one reply per test, so a gap of 1-2 tests is within noise. The clear signals are:
- Ministral is far behind. It often puts speech in bold or inline, narrates Hyun's feelings, and in test 20 Soha revealed Jinyun's secret
- The Gemma models never wrote Hyun and never leaked a secret
- **4-bit vs 5-bit** made no measurable difference for Gemma E4B or Qwen 9B
- **q8_0 KV cache** lowered the perfect-format count in all 4 paired comparisons (on average 17.3 to 14.0 out of 20). Under your rule ("keep only if quality holds") I am **not** recommending a quantized KV cache unless a model needs it to fit

**Every model failed test 9.** When the message was only a side note ("(make it start snowing)"), all 11 configs made it snow *and* moved the story on, instead of giving one short `()` line. See section 7.

Sample replies for 4 key tests across all models are in `reports/phase1_samples.md`. All 20 replies per config are in `reports/phase1_data/<config>.json`.

### 5.2 Speed and memory (2 slots, context per slot as labelled)

"Cold TTFT" means the chat slot is filled from nothing to about 15.7k or 7.6k tokens. That only happens after a server restart or when the cache was evicted. "Warm TTFT" is the next normal turn.

| Config | Fits in 8 GB? | RAM | VRAM | Cold TTFT | Warm TTFT (chat endpoint) | Generation |
|---|---|---|---|---|---|---|
| **Gemma 4 E4B Q5_K_M, 16k (recommended settings)** | yes | 2.9-4.4 GB | 4.2 GB | 7.5 s | 2.9 s (**0.07 s raw**, see finding 3) | **43 tok/s** |
| Gemma 4 E4B Q5_K_M, 8k (recommended settings) | yes | 2.9-3.7 GB | 3.9 GB | 2.9 s | 0.7 s | 46 tok/s |
| Gemma 4 E4B Q4_K_M, 16k | yes | 3.5 GB | 3.6 GB | 6.2 s | 2.9 s | 48 tok/s |
| Gemma 4 E4B Q4_K_M, 8k | yes | 3.2 GB | 3.4 GB | 2.3 s | 0.65 s | 51 tok/s |
| Qwen3.5-9B Q4_K_M, 16k | yes | 2.4 GB | 6.1 GB | 7.2 s | 0.28 s | 37 tok/s |
| Qwen3.5-9B Q4_K_M, 8k | yes | 1.4 GB | 5.7 GB | 6.5 s* | 0.29 s | 38 tok/s |
| Qwen3.5-9B Q5_K_M, 16k | yes | 2.3 GB | 6.8 GB | 7.5 s | 0.27 s | 33 tok/s |
| Qwen3.5-9B Q5_K_M, 8k | yes | 1.7 GB | 6.3 GB | 3.6 s | 0.26 s | 35 tok/s |
| Ministral 3 8B Q4_K_M, 16k f16 KV | **no** | | | | | |
| Ministral 3 8B Q4_K_M, 16k q8_0 KV | yes (7.1 GB) | 1.3 GB | 7.1 GB | 8.9 s | 0.17 s | 32 tok/s |
| Ministral 3 8B Q4_K_M, 8k | yes | 0.9 GB | 6.9 GB | 3.7 s | 0.09 s | 36 tok/s |
| Ministral 3 8B Q5_K_M, 8k or 16k | **no**: spills to system RAM, 1-4 tok/s | | | | | |
| Gemma 4 12B IQ4_XS, 8k or 16k, f16 KV | **no**: under 0.35 GB headroom, spills | | | | | |
| Gemma 4 12B IQ4_XS, 16k q8_0 KV | yes, barely (7.0 GB) | 3.6 GB | 7.0 GB | 15.4 s | 3.1 s | 28 tok/s |

\* This run overlapped with the model downloads, so it is probably slowed by disk activity (its prompt speed was half that of the matching Q5 run).

**Flash attention** (`-fa`): Qwen 9B cold 16k prompt took 7.2 s with it on and 32.2 s with it off. Gemma E4B was about 10% faster with it on. Flash attention computes the same result, so keep it **on**.

### 5.3 Prompt cache reuse (`timings.cache_n` / `timings.prompt_n`)

A 5-turn chat of about 7k tokens on slot 0, then regenerate, then edit a message 12 messages back.

| Config | Tokens reprocessed, turns 2-5 | Regenerate | Edit old message: reprocessed / tokens after the edit |
|---|---|---|---|
| **Gemma E4B Q5, recommended (`-cms 256`)** | 22, 22, 18, 18 (TTFT 0.52-0.56 s) | 1 token (0.50 s) | 593 / 387 (0.72 s) |
| Gemma E4B Q5, default `-cms 8192` | 22, 22, 18, 18 | 1 token | 719 / 328 |
| Gemma E4B Q5, `-cms 256` (earlier run) | 22, 22, 18, 18 | 1 token | **332 / 361** |
| Qwen 9B Q4 | 91, 76, 70, 76 (TTFT 0.22-0.26 s) | 4 tokens (0.11 s) | 816 / 424 (0.57 s) |
| Ministral Q4, q8_0 KV | 15, 16, 11, 11 (TTFT 0.10 s) | 1 token (0.13 s) | 322 / 352 (0.21 s) |
| Gemma 12B, q8_0 KV | 93, 79, 77, 72 (TTFT 0.85 s) | 1 token (0.63 s) | 825 / 434 (1.57 s) |

Cache reuse works for all candidates. After turn 1, only the new message is processed. Sliding-window (Gemma) and hybrid (Qwen) models fall back to the nearest **context checkpoint** when an old message is edited, so they reprocess a few hundred extra tokens. That costs under 0.8 s. A smaller checkpoint spacing (`-cms 256`) usually shortens that fallback for Gemma (332-593 tokens instead of 719-756). I never set `--ctx-checkpoints 0`.

## 6. Findings that matter for later phases

1. **Use `--load-mode none` (no mmap).** With the default mmap, the server kept 5.5 GB of model-file pages in RAM even though the model runs on the GPU. With `--load-mode none` that dropped to about 1 GB for Qwen. Windows "private bytes" stays around 7.5 GB in both modes. That is commit charge the CUDA driver reserves for VRAM allocations, not physical RAM; I checked with the system-wide available-memory drop.
2. **Gemma E4B keeps its per-layer embedding tables in system RAM** by design: about 3-4.5 GB RAM, and only about 4 GB VRAM. That is still well inside the 10 GB budget.
3. **Gemma's chat template is slow in llama.cpp's Jinja engine.** It took 1.36 s to render 374 messages, against 0.07 s for Qwen. That is why Gemma's warm TTFT through `/v1/chat/completions` was 2.9 s at 16k. If the Phase 2 engine builds the prompt text itself and sends it to `/completion`, the same warm turn starts in **0.07 s**, measured. I recommend this for Phase 2 whichever model you pick. It also gives the engine exact control of the prompt format for training in Phases 6-7.
4. **`--fit` is on by default** and silently changes settings you didn't set. Set `-c` and `-ngl` yourself, and use `--fit off`.
5. **VRAM spill is silent on Windows.** When a model doesn't fit, the driver moves memory into shared system RAM and speed drops to 1-4 tok/s with no error. The test harness now detects this. Once, a spilled server was left running and Claude Code killed the background jobs for low memory; that is fixed.
6. **`--cache-ram` defaults to 8 GB.** I set 2048 MiB, and total RAM stayed under 4.5 GB.
7. **Thinking:** `--reasoning off --reasoning-budget 0` worked for all models (no reasoning text returned). Note that `--mlock` and `--no-mmap` no longer exist in this build; use `--load-mode`.

## 7. Targets: where things stand (recommended model, base, untrained)

| Target | Measured | Status |
|---|---|---|
| RAM 10 GB max | 2.9-4.4 GB (`llama-server` only; Mimir's own process is not built yet). VRAM separately: 4.2 GB | Met |
| First words under 3 s, normal turn | 0.5-0.7 s at 7-8k through the chat endpoint. 2.9 s at 16k through the chat endpoint. 0.07 s with raw prompts | Met, with the Phase 2 raw-prompt engine |
| First words after a restart / cold 16k | 7.5 s | **Missed** (all models: 6-15 s). Options: keep the server running, save and restore the slot to disk (`--slot-save-path`), or keep the live context nearer 8k (2.9 s) with Phase 3 summaries |
| 10+ tokens/s | 43-46 tok/s | Met |
| Correct format 98%+ | 17/20 perfect (85%) | **Missed** before any work. Phase 2 prompt and output checks, then Phase 7 training |
| Writes my character under 2% | 0/20 in this sample | On track (20 samples can't prove 2%) |
| Obeys side notes 95%+ | Mixed side notes passed; **side-note-only messages 0/1 (0/11 across all models)** | **Missed**. Phase 2 should detect side-note-only messages in the parser and handle them separately, not leave it to the model |
| Recall after 300 messages 90%+ | 9/9 at about 6k tokens, 4/6 at 8-16k (one miss was an in-character refusal) | Not testable yet; depends on Phase 3 memory |
| Knowledge leak under 5% | 0/20 | On track |

## 8. Where training will happen

Unsloth's published figures (checked 2026-12-06) put QLoRA for **Gemma 4 E4B at about 10 GB VRAM**, which is more than your 8 GB. Unsloth also advises **against QLoRA for Qwen3.5**, and 9B LoRA needs about 22 GB. Ministral 8B would fit locally at about 2k tokens per sample, but it lost clearly on quality. **So your RTX 4060 cannot train the recommended model properly.** It is fine for quick experiments on small models (Gemma 4 E2B, 4B-class).

| Option | GPU | Cost | Notes |
|---|---|---|---|
| **Kaggle Notebooks (free)** | 2 x T4 16 GB | $0, about 30 GPU-hours a week | Enough for E4B QLoRA. Sessions last up to 12 h, so a run spans sessions with checkpoint resume. Free first choice |
| Google Colab free | T4 16 GB (not guaranteed) | $0 | Unreliable for multi-hour runs |
| Modal | L4, L40S, A100, H100 | $30/month free credit, then per second | Code-first, no notebook; $30 is about 11 h on an L40S |
| **RunPod / Vast.ai (paid)** | RTX 4090 24 GB | about $0.30-0.46/h on Vast or RunPod community; $0.89/h RunPod secure | Estimated $1-4 for a full run (20M tokens x 2 epochs). Budget $20-50 for several iterations |
| Lambda | A100 / H100 | $1.99-4.89/h | Faster, often sold out |

These throughput and cost figures are estimates from public prices, not measured. **Nothing will be rented without your OK.** I don't prune the vocabulary, as you asked.

## 9. Recommendation

**Main model: Gemma 4 E4B-it, Q5_K_M** (`models/unsloth_gemma-4-E4B-it-GGUF/gemma-4-E4B-it-Q5_K_M.gguf`)
- Top group on blind quality; never wrote Hyun and never leaked a secret; 43-46 tok/s
- Uses only about 4 GB VRAM and 3-4.5 GB RAM, which leaves room for longer context or a larger slot for background work
- Apache-2.0, official Google weights with documented CSAM filtering
- Q4 and Q5 tested the same, so Q5 is chosen for its margin. Both fit easily
- Trains on free Kaggle T4s or a cheap rented 24 GB GPU

**Smaller fallback: Gemma 4 E4B-it, Q4_K_M.** It behaves the same, saves 0.5 GB VRAM, and is 10% faster. Use it if VRAM gets tight, for example if you play games while Mimir runs.

**Other options for you to weigh:**
- *Qwen3.5-9B Q4_K_M:* similar quality, the fastest warm turns even through the chat endpoint, and the smallest RAM (1.4-2.4 GB). But it uses 6.1 GB VRAM, wrote Hyun in 1-2 of 20 replies, and fine-tuning needs a rented 24 GB GPU (no free option, and QLoRA is discouraged)
- *Gemma 4 12B IQ4_XS:* the best prose, voice and format (20/20). But it fits **only** with a q8_0 KV cache at 7.0 GB of your 8 GB, is the slowest (28 tok/s, 15 s cold start), and costs more to train. I think it is too fragile for a main model on this card

**Exact server settings (main model):**
```
tools/llama-b12977/llama-server.exe ^
  -m models/unsloth_gemma-4-E4B-it-GGUF/gemma-4-E4B-it-Q5_K_M.gguf ^
  --host 127.0.0.1 --port 8080 ^
  -np 2 -c 32768 --no-kv-unified ^
  -ngl all --fit off -fa on ^
  --load-mode none --no-mmproj ^
  --reasoning off --reasoning-budget 0 ^
  --cache-ram 2048 -cms 256 ^
  --metrics --no-webui
```
- `-np 2 -c 32768 --no-kv-unified`: two fixed 16k slots. Slot 0 is chat (requests send `id_slot: 0` and `cache_prompt: true`); slot 1 is background jobs, so they never evict the chat cache
- f16 KV cache (the default). Context checkpoints stay at the default of 32 per slot, with `-cms 256` spacing
- Engine (Phase 2): build the prompt text itself and call `/completion` (finding 3). Sampler starting point: temperature 0.8, top_p 0.95, min_p 0.05, tuned in Phase 8
- `--host 127.0.0.1`: the server stays local. Phone access comes through Mimir's own API in Phase 5

## 10. Known problems and open items
- Side-note-only messages fail with every model; this needs engine support (Phase 2)
- Format is 85% perfect, against a 98% target; this needs Phase 2 prompt work and output checks, then training
- A cold start at 16k is over 3 s; slot save and restore is to be tested in Phase 3
- Each config replied once per test, so small quality differences are noise. Phase 8 should use more samples
- The Gemma 4 site lists separate "Prohibited use" and "Terms of use" pages that I have not read yet. Read them before Phase 7 fine-tuning
- The validation run with the recommended settings (`FINAL_*`) was checked automatically but not blind-graded. Its only differences from the graded Gemma E4B Q5 run are `-fa on` (the default `auto` most likely chose "on" already, since the forced-off run was slower; the logs don't say) and `-cms 256` (checkpoint spacing only, so it doesn't change the text)

**Please choose the main model** (or tell me to change the recommendation) before Phase 2.
