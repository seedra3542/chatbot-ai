# Mimir progress

## Phase 1: Setup and model (done 2026-12-06, waiting for model choice)
Report: `reports/phase_1.md`. Samples: `reports/phase1_samples.md`. Raw data: `reports/phase1_data/`.

### Done
- Hardware: i5-9600KF, 16 GB RAM, RTX 4060 8 GB, Windows 11
- Folders, git, `.venv` (Python 3.14, `requirements.txt` pinned)
- llama.cpp b12977 (stable v1.1.1), CUDA 12.4 build, in `tools/llama-b12977/` (not committed; see `SOURCES.md`)
- Tested Gemma 4 E4B (Q4/Q5), Qwen3.5-9B (Q4/Q5), Ministral 3 8B (Q4/Q5), Gemma 4 12B (IQ4_XS) on 20 roleplay prompts, blind-graded; RAM, VRAM, TTFT, tok/s at 8k and 16k; cache reuse incl. regenerate and edit; flash attention and q8_0 KV variants

### Decisions
- Recommended main model: Gemma 4 E4B-it Q5_K_M; fallback: same model at Q4_K_M (**user has not chosen yet**)
- Server: 2 fixed slots of 16k (`-np 2 -c 32768 --no-kv-unified`), `--load-mode none`, `-fa on`, f16 KV, `--cache-ram 2048`, `-cms 256`, `--reasoning off`, `--no-mmproj`, `--fit off -ngl all`. Exact command in report section 9
- Quantized KV cache not used (format quality dropped in all 4 paired tests)
- Phase 2 engine should render the prompt itself and call `/completion` (Gemma's Jinja template costs 1.4 s per turn at 16k)
- Training: not on the local GPU for the main model. Free Kaggle T4 x2 first, rented RTX 4090 if needed (ask before spending)

### Known problems
- Side-note-only messages: every model continues the story (0/11). Needs parser handling in Phase 2
- Perfect format 85% vs 98% target (base model)
- Cold start at 16k is 7.5 s (normal turns 0.07-0.7 s)
- One sample per test per config, so the quality ranking is coarse
- Gemma 4 "Prohibited use" / "Terms of use" pages not read yet (read before Phase 7)

### Next
- User picks the main model
- Phase 2: core engine (`phase_2_core_engine.md`)
