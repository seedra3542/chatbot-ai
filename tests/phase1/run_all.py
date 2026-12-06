"""Run every Phase 1 benchmark config in sequence. Skips configs whose result file already exists.

Usage: .venv/Scripts/python tests/phase1/run_all.py [label-substring ...]
"""
import os, subprocess, sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PY = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
M = os.path.join(ROOT, "models")
MODELS = {
    "qwen9b-q4": f"{M}/unsloth_Qwen3.5-9B-GGUF/Qwen3.5-9B-Q4_K_M.gguf",
    "qwen9b-q5": f"{M}/unsloth_Qwen3.5-9B-GGUF/Qwen3.5-9B-Q5_K_M.gguf",
    "gemmaE4b-q4": f"{M}/unsloth_gemma-4-E4B-it-GGUF/gemma-4-E4B-it-Q4_K_M.gguf",
    "gemmaE4b-q5": f"{M}/unsloth_gemma-4-E4B-it-GGUF/gemma-4-E4B-it-Q5_K_M.gguf",
    "ministral8b-q4": f"{M}/mistralai_Ministral-3-8B-Instruct-2512-GGUF/Ministral-3-8B-Instruct-2512-Q4_K_M.gguf",
    "ministral8b-q5": f"{M}/mistralai_Ministral-3-8B-Instruct-2512-GGUF/Ministral-3-8B-Instruct-2512-Q5_K_M.gguf",
    "gemma12b-iq4": f"{M}/unsloth_gemma-4-12b-it-GGUF/gemma-4-12b-it-IQ4_XS.gguf",
}
RUNS = []
for k in MODELS:
    # Main run: 20 prompts + cache reuse + 16k context fill, default flash attention (auto) and f16 KV
    RUNS.append((f"{k}__16k", k, 16384, "", "quality,cache,context"))
    # 8k context: memory and speed only
    RUNS.append((f"{k}__8k", k, 8192, "", "context"))
# Flash attention and quantized KV variants (re-run the 20 prompts to check quality holds)
for k in MODELS:
    RUNS.append((f"{k}__16k_kvq8", k, 16384, "-fa on -ctk q8_0 -ctv q8_0", "quality,cache,context"))
    RUNS.append((f"{k}__16k_faoff", k, 16384, "-fa off", "context"))
# Checkpoint spacing for hybrid / SWA models (default --checkpoint-min-step is 8192 tokens)
for k in ["qwen9b-q4", "gemmaE4b-q5", "gemma12b-iq4"]:
    RUNS.append((f"{k}__16k_cms256", k, 16384, "-cms 256", "cache"))

filt = sys.argv[1:]
for label, k, ctx, flags, suites in RUNS:
    if filt and not any(f in label for f in filt):
        continue
    out = os.path.join(ROOT, "reports", "phase1_data", f"{label}.json")
    if os.path.exists(out) or not os.path.exists(MODELS[k]):
        continue
    print(f"=== {label}", flush=True)
    subprocess.run([PY, os.path.join(ROOT, "tests", "phase1", "bench.py"), "--label", label, "--model", MODELS[k],
                    "--ctx", str(ctx), "--flags", flags, "--suites", suites])
print("RUN_ALL DONE")
