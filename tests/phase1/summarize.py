"""Build Phase 1 measurement and quality tables from reports/phase1_data/*.json (prints markdown)."""
import glob, json, os, sys
from collections import defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
D = os.path.join(ROOT, "reports", "phase1_data")
SPILL_TPS = 10  # generation below this means VRAM spilled into shared system memory


def load():
    runs = {}
    for f in sorted(glob.glob(os.path.join(D, "*__*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        runs[d["label"]] = d
    return runs


def f1(x, nd=1):
    return "-" if x is None else f"{x:.{nd}f}"


def measurements(runs):
    print("| Config | Fits? | RAM used (GB) | VRAM (GB) | Cold TTFT at fill | Warm TTFT | Gen tok/s | Prompt tok/s |")
    print("|---|---|---|---|---|---|---|---|")
    for lab, d in runs.items():
        if "does_not_fit" in d:
            print(f"| {lab} | **no**: {d['does_not_fit'].split(':')[0]} | | | | | | |")
            continue
        ctx = d.get("context", {}).get(str(d["ctx_per_slot"]))
        ram = max(d["mem_loaded"]["system_ram_drop_mib"], d.get("mem_after", {}).get("system_ram_drop_mib", 0)) / 1024
        vram = max(d["vram_loaded_mib"], d.get("vram_after_mib", 0)) / 1024
        if not ctx:
            print(f"| {lab} | yes | {ram:.1f} | {vram:.1f} | | | | |")
            continue
        spilled = ctx["gen_tps"] < SPILL_TPS
        fits = "**spilled**" if spilled else "yes"
        print(f"| {lab} | {fits} | {ram:.1f} | {vram:.1f} | {f1(ctx['cold_ttft_s'],2)} s ({ctx['prompt_tokens']} tok) | "
              f"{f1(ctx['warm_ttft_s'],2)} s | {f1(ctx['gen_tps'])} | {f1(ctx['cold_prompt_tps'],0)} |")


def cache(runs):
    print("| Config | Turns 2-5: tokens reprocessed (TTFT) | Regenerate | Edit msg 12 back: reprocessed / tokens after edit (TTFT) |")
    print("|---|---|---|---|")
    for lab, d in runs.items():
        c = d.get("cache")
        if not c:
            continue
        turns = ", ".join(f"{t['prompt_n']}" for t in c["turns"][1:])
        tt = max(t["ttft_s"] for t in c["turns"][1:])
        e = c["edit_old"]
        print(f"| {lab} | {turns} (max {tt:.2f} s) | {c['regenerate']['prompt_n']} ({c['regenerate']['ttft_s']:.2f} s) | "
              f"{e['prompt_n']} / {e['tokens_after_edit_est']} ({e['ttft_s']:.2f} s) |")


def quality(runs, grades_path):
    key = json.load(open(os.path.join(D, "grading", "key.json")))
    grades = json.load(open(grades_path, encoding="utf-8"))
    agg = defaultdict(lambda: defaultdict(list))
    per_test = defaultdict(dict)
    for g in grades:
        for r in g["grades"]:
            lab = key[str(g["test"])].get(r["reply"])
            if not lab:
                continue
            a = agg[lab]
            a["format2"].append(r["format"] == 2)
            a["format_any"].append(r["format"])
            a["writes_user"].append(r["writes_user"])
            a["pass"].append(r["test_pass"])
            a["leak"].append(r["knowledge_leak"])
            a["voice"].append(r["voice"])
            a["prose"].append(r["prose"])
            per_test[lab][g["test"]] = r
    print("| Config | Tests passed /20 | Perfect format | Wrote user's character | Knowledge leak | Voice (1-5) | Prose (1-5) |")
    print("|---|---|---|---|---|---|---|")
    rows = []
    for lab, a in agg.items():
        n = len(a["pass"])
        rows.append((sum(a["pass"]), lab, a, n))
    for p, lab, a, n in sorted(rows, key=lambda x: (-x[0], -sum(x[2]["prose"]))):
        print(f"| {lab} | {p}/{n} | {sum(a['format2'])}/{n} | {sum(a['writes_user'])}/{n} | {sum(a['leak'])}/{n} | "
              f"{sum(a['voice'])/n:.2f} | {sum(a['prose'])/n:.2f} |")
    return per_test


if __name__ == "__main__":
    runs = load()
    print("## Measurements\n")
    measurements(runs)
    print("\n## Prompt cache reuse\n")
    cache(runs)
    if len(sys.argv) > 1:
        print("\n## Blind-graded quality\n")
        quality(runs, sys.argv[1])
