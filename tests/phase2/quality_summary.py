"""Print the automatic metrics for each quality variant (reports/phase2b_data/V*.json)."""
import glob
import json
import os
import statistics as st

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
print("| Variant | Speakers per reply | Replies with 3 speakers | Same shape as previous | Hohoho | little one | senior brother | Focus | Stutters | Lines rejected | Errors | First line median / p90 |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|")
for f in sorted(glob.glob(os.path.join(ROOT, "reports", "phase2b_data", "V*.json"))):
    d = json.load(open(f, encoding="utf-8"))
    ms = [c["metrics"] for c in d["chats"]]
    cc = {k: sum(m["catchphrase_counts"][k] for m in ms) for k in ms[0]["catchphrase_counts"]}
    fl = sorted(x for c in d["chats"] for x in c["first_line_s"] if x > 0)
    n = sum(m["replies"] for m in ms)
    rej = sum(len(c["rejected"]) for c in d["chats"])
    err = sum(len(c["errors"]) for c in d["chats"])
    flt = f"{st.median(fl):.2f} / {fl[int(len(fl) * .9)]:.2f} s" if fl else "-"
    print(f"| {d['variant']} | {st.mean(m['mean_speakers'] for m in ms):.2f} | "
          f"{sum(m['replies_with_3plus_speakers'] for m in ms)}/{n} | {sum(m['same_shape_as_previous'] for m in ms)} | "
          f"{cc['hohoho']} | {cc['little one']} | {cc['senior brother']} | {cc['focus']} | {cc['s- stutter']} | "
          f"{rej} | {err} | {flt} |")
