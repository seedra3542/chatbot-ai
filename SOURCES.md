# Sources

Every download used by Mimir. Local copies of tools live in `tools/` (not committed), models in `models/`, datasets in `datasets/`.

| Date | What | URL | Version | Licence | Size | Reason |
|---|---|---|---|---|---|---|
| 2026-12-06 | llama.cpp Windows CUDA 12.4 build | https://github.com/ggml-org/llama.cpp/releases/download/b12977/llama-b12977-bin-win-cuda-12.4-x64.zip | b12977 (= stable v1.1.1), sha256 0a95aeee…a9591 | MIT | 358 MB | Inference engine (`llama-server`) |
| 2026-12-06 | CUDA 12.4 runtime DLLs for llama.cpp | https://github.com/ggml-org/llama.cpp/releases/download/b12977/cudart-llama-bin-win-cuda-12.4-x64.zip | 12.4, sha256 8c79a9b2…8d1d6 | NVIDIA CUDA EULA (redistributable runtime) | 373 MB | GPU runtime for llama.cpp |
| 2026-12-06 | psutil (PyPI) | https://pypi.org/project/psutil/ | 7.2.2 | BSD-3-Clause | <1 MB | Measuring process RAM in benchmarks |
| 2026-12-06 | Qwen3.5-9B-Q4_K_M.gguf | https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/blob/3885219b68/Qwen3.5-9B-Q4_K_M.gguf | rev 3885219b68, sha256 03b74727...2b7e8 | Apache-2.0 | 5.68 GB | Phase 1 candidate model (GGUF) |
| 2026-12-06 | Qwen3.5-9B-Q5_K_M.gguf | https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/blob/3885219b68/Qwen3.5-9B-Q5_K_M.gguf | rev 3885219b68, sha256 dc2a39ae...9c91c | Apache-2.0 | 6.58 GB | Phase 1 candidate model (GGUF) |
| 2026-12-06 | gemma-4-E4B-it-Q4_K_M.gguf | https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/blob/bfc15c3822/gemma-4-E4B-it-Q4_K_M.gguf | rev bfc15c3822, sha256 85a896a0...fab87 | Apache-2.0 (Gemma 4) | 4.98 GB | Phase 1 candidate model (GGUF) |
| 2026-12-06 | gemma-4-E4B-it-Q5_K_M.gguf | https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/blob/bfc15c3822/gemma-4-E4B-it-Q5_K_M.gguf | rev bfc15c3822, sha256 a5d6e634...17d36 | Apache-2.0 (Gemma 4) | 5.48 GB | Phase 1 candidate model (GGUF) |
| 2026-12-06 | Ministral-3-8B-Instruct-2512-Q4_K_M.gguf | https://huggingface.co/mistralai/Ministral-3-8B-Instruct-2512-GGUF/blob/0102285ad7/Ministral-3-8B-Instruct-2512-Q4_K_M.gguf | rev 0102285ad7, sha256 33e7a72c...ca761 | Apache-2.0 | 5.20 GB | Phase 1 candidate model (GGUF) |
| 2026-12-06 | Ministral-3-8B-Instruct-2512-Q5_K_M.gguf | https://huggingface.co/mistralai/Ministral-3-8B-Instruct-2512-GGUF/blob/0102285ad7/Ministral-3-8B-Instruct-2512-Q5_K_M.gguf | rev 0102285ad7, sha256 7a545412...04d35 | Apache-2.0 | 6.06 GB | Phase 1 candidate model (GGUF) |
| 2026-12-06 | gemma-4-12b-it-IQ4_XS.gguf | https://huggingface.co/unsloth/gemma-4-12b-it-GGUF/blob/fc034cfff7/gemma-4-12b-it-IQ4_XS.gguf | rev fc034cfff7, sha256 b0037d0e...76774 | Apache-2.0 (Gemma 4) | 6.38 GB | Phase 1 candidate model (GGUF) |
| 2026-12-06 | Pillow (PyPI) | https://pypi.org/project/pillow/ | 13.0.0 (cp314 win_amd64 wheel) | MIT-CMU (HPND) | 7 MB | Phase 4: decode, check and re-save uploaded pictures (strips metadata) |
| 2026-12-06 | Gemma 4 licence and Gemma Terms / Prohibited Use Policy (read, not downloaded) | https://gemma.ai/resources/apache-2/ , https://gemma.ai/resources/terms/ (last modified 2026-04-01), https://gemma.ai/resources/prohibited-use/ (2024-02-21) | fetched 2026-12-06 | Apache-2.0 for Gemma 4 | - | Phase 4 terms check before the explicit level (quotes in reports/phase4_data/gemma_terms.json) |
