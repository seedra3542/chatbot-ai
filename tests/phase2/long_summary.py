"""Summarise reports/phase2c_data/long_eval.json (lengths, timings, rejections)."""
import json
import os
import statistics as st
import sys
from collections import Counter

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
d = json.load(open(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "reports", "phase2c_data", "long_eval.json"),
                   encoding="utf-8"))


def rep(name, rows):
    rows = [r for r in rows if not r["side_note_only"]]
    L = [r["lines"] for r in rows]
    fl = sorted(r["first_line_s"] for r in rows if r["first_line_s"])
    tt = sorted(r["total_s"] for r in rows)
    tok = [r["tokens"] / r["lines"] for r in rows if r["lines"]]
    print(f"| {name} | {len(rows)} | {st.median(L)} | {min(L)}-{max(L)} | {sum(r['narration'] for r in rows) / max(1, sum(L)):.0%} | "
          f"{st.median(fl):.2f} / {fl[max(0, int(len(fl) * .9) - 1)]:.2f} s | {st.median(tt):.1f} s (max {tt[-1]:.1f}) | "
          f"{st.median(tok):.1f} | {sum(len(r['rejected']) for r in rows)} | {sum(len(r['errors']) for r in rows)} |")
    return Counter(x.split(":")[0][:45] for r in rows for x in r["rejected"])


print("| Set | Replies | Median lines | Range | Narration share | First line median / p90 | Total time median | Tokens per line | Lines rejected | Errors |")
print("|---|---|---|---|---|---|---|---|---|---|")
reasons = Counter()
reasons += rep("Story chats", [r for c in d["story_chats"] for r in c])
reasons += rep("Story bait", d["story_bait"])
reasons += rep("Character chats", [r for c in d["char_chats"] for r in c])
reasons += rep("Character bait", d["char_bait"])
print("\nRejection reasons:", dict(reasons.most_common()))
print("Story lines:", [r["lines"] for c in d["story_chats"] for r in c if not r["side_note_only"]], "bait",
      [r["lines"] for r in d["story_bait"]])
print("Short:", {k: [r["lines"] for r in v] for k, v in d["short"].items()})
print("Side-note-only:", [(r["lines"], r["notes"]) for c in d["story_chats"] + d["char_chats"] for r in c if r["side_note_only"]])
c = d["cancel"]
print("Cancel: lines before", c["lines_before_cancel"], "slot busy after", c["slot_busy_after_cancel"],
      "history", c["history_len"], "next turn lines", c["next_turn"]["lines"], "errors", c["next_turn"]["errors"])
print("Speakers per story reply:", dict(Counter(len(r["speakers"]) for cc in d["story_chats"] for r in cc if not r["side_note_only"])))
