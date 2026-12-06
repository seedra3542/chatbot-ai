# Phase 1: Hardware check and base model

## Tasks
1. Show me my OS, CPU, RAM, GPU, VRAM and free disk space.
2. Create the folders in `STRUCTURE.md`, an isolated environment, pinned versions and git.
3. Install a current llama.cpp build with GPU support if I have a GPU. Use `llama-server` as the inference engine. Do not write one.
4. Do not train from scratch. Research the small open-weight models available **today** (about 3B-9B): current Qwen, Gemma, Llama, Mistral and established roleplay fine-tunes. Check licences, and reject models built for or trained on content that breaks my content rules.
5. Test at least 3, at 4-bit and 5-bit, with the same 20 roleplay prompts: voice, several characters, `**` and `()` handling, not writing my character, long-chat recall.
6. Measure RAM, VRAM, time to first token and tokens/s at 8k and 16k context.

## Speed and RAM checks (required for every candidate)
- **Prompt cache reuse across turns.** Log `timings.cache_n` and `timings.prompt_n`. After turn 1, only a small part should be reprocessed. Also test regenerate and editing an old message
- Hybrid and sliding-window models (several current Qwen and Gemma models) depend on context checkpoints. Never set `--ctx-checkpoints 0`
- **llama-server's extra RAM prompt cache can default to 8 GB.** Set `--cache-ram` deliberately so the total stays within budget
- Set the number of slots explicitly. Plan one for chat and one for background work, each with enough context
- Do not load a vision projector (`mmproj`). Mimir doesn't need vision, and it costs RAM and can break caching
- Make sure "thinking" or reasoning mode is off
- Test flash attention and a quantized KV cache. Keep them only if quality holds

## Also
Decide where training will happen. If my GPU can't do QLoRA for the chosen model, list free and paid options with costs. Being English only does not shrink an existing model, so don't prune vocabulary.

## Done when
`reports/phase_1.md` compares candidates with sample replies and measurements, and recommends a main model, a smaller fallback and exact server settings. Wait for my choice.
