# Phase 7: Train Mimir

## Tasks
1. QLoRA/LoRA fine-tune with Unsloth or the best current tool for the chosen model.
2. Tiny trial first: train, export to GGUF, run in llama-server.
3. Train only on Mimir's turns; mask my turns and the instructions.
4. Save checkpoints, make training resumable, and watch validation loss and samples for overfitting.
5. Check that fine-tuning has not damaged memory extraction or summaries. If it has, add those tasks to the data, or ship Mimir as a LoRA adapter that is switched off for memory tasks (confirm llama.cpp supports this for the model).
6. If merging, merge into 16-bit or full-precision weights, not the 4-bit ones.
7. Confirm the GGUF behaves like the trained model. Check the chat template and special tokens, including doubled start tokens.
8. Compare quantizations and repeat the Phase 1 speed, RAM and cache checks.
9. Compare base and Mimir on the same test set, with a blind A/B file for me to vote on.

## Done when
`models/mimir-v1.gguf` (and adapter, if used) exists, with honest before/after results. If Mimir is not better than the base, keep using the base and propose a fix.
