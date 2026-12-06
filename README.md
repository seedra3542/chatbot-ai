# Mimir prompt pack

This replaces every earlier Mimir file. Delete the old copies so they don't get mixed up.

## How to run it
1. Put all these files in one empty folder called `mimir`
2. Open Claude Code in that folder
3. Paste:
   > Read CLAUDE.md, STRUCTURE.md and PROGRESS.md (if it exists). Then do phase_1_setup_and_model.md. Stop when it is done.
4. Check the report, then repeat with the next phase

| Phase | Result |
|---|---|
| 1 Setup and model | A tested base model chosen for your PC |
| 2 Core engine | You can roleplay in a command line |
| 3 Memory | It remembers and saves |
| 4 Roleplay features | Stories, images, info panel, controls |
| 5 Server | Reachable from your phone |
| 6 Training data | Clean data in Mimir's exact format |
| 7 Training | The fine-tuned Mimir |
| 8 Quality | Testing, tuning, comparison with OOC |
| 9 Phone app | Play from your phone, based on the OOC screenshots |

Training comes late on purpose: it must use the same prompt format as the finished engine.

## What you will need to provide
- Approval at the end of each phase
- Character portraits you have the right to use
- A few examples of replies you like and dislike
- A decision on paid cloud training, if your GPU can't do it
- Tailscale on your PC and phone (Phase 5)

The OOC screenshots are in `reference/ooc/`, explained in `reference/OOC_REFERENCE.md`. The phone app is Phase 9.
