"""Improvement 2, live: time to the first line on trim turns with [improvements] prewarm_trim off and on.

A trim turn is a turn where the history window moves (older exchanges are cut and the summary is swapped in), which
makes llama-server process the whole prompt again (Phase 3: 2.4-3.7 s to the first line). With prewarm_trim on, the
trimmed prompt is cached while the player "types", so the trim turn should be as fast as a normal turn.

Both settings run the same chat: character mode (sty_jinyun01, normal length, so history fills in a reasonable time),
the same player messages in the same order, the same session seed, the same background jobs, and the same "typing"
pause after every reply (wait until the background jobs are done, then until the prewarm is done, then --think
seconds). Every --impatient-th turn is sent right away instead, without waiting. Such a turn usually arrives while the
prewarm is still waiting for the background jobs (before it sends anything to llama-server), so it measures a turn
that cancels a waiting prewarm, NOT one that interrupts a prewarm request llama-server is already processing (the
Q4 run had 0 of those: every impatient "on" turn had no prewarm, prewarms_cancelled 0). The summary counts every
prewarm status (prewarm_statuses), so a prewarm stopped in any state is visible.

  .venv/Scripts/python tests/phase4/trim_eval.py [--setting both|off|on] [--turns 70] [--think 1.0]
                                                 [--impatient 7]

Writes reports/phase4_data/trim_eval.json: per turn (setting, first line seconds, whether the window moved, prompt
tokens processed, cached tokens, prewarm status and seconds, impatient or not) and a summary per setting (median, p90
and max first line for trim turns, normal turns and impatient turns). Starts llama-server if it is not running and
stops it afterwards only if this script started it. Needs the GPU (run nothing else on it).
"""
import argparse
import collections
import copy
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from server.engine.config import load_config  # noqa: E402
from server.engine.llm import LlamaServer  # noqa: E402
from server.engine.models import Library  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.jobs import JobRunner  # noqa: E402
from server.memory.session import PersistentSession  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402

OUT = os.path.join(ROOT, "reports", "phase4_data")
FIX = os.path.join(ROOT, "tests", "fixtures", "userdata")
MESSAGES = [
    "*I lower my practice sword* Again, Master?", "*I wipe my forehead* How was that stance?",
    "Master, why do we always start with the first form?", "*I sit on the steps for a moment*",
    "Can you show me the second form once more?", "*I watch the leaves fall in the yard*",
    "Is it true you fought at Black Cliff?", "*I fetch water from the well and offer you a cup*",
    "What should I practise tonight?", "*I try the step again, slower*", "Did I do better than yesterday?",
    "*I bow* Thank you for your patience, Master.", "The tournament is in spring. Am I ready?",
    "*I tighten the cloth around my grip*", "Why do you never smile when you teach?",
    "*I hear the bell ring for the evening meal*", "Can we train a little longer?",
    "*I pick up a fallen branch and test its weight*", "What was your own master like?",
    "*I stretch my sore shoulders*",
]


def gpu_now():
    """Whole-GPU memory used (MB) and utilization (%) right before a turn: other programs on the GPU (games) slow
    llama-server or push it into shared memory, which makes a turn's timing meaningless. Recorded per turn."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout.strip().splitlines()[0]
        used, util = [float(x) for x in out.split(",")]
        return {"used_mb": used, "util_pct": util}
    except Exception:
        return None


def pct(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def summary(rows):
    def stat(sel):
        xs = [r["first_line_s"] for r in rows if sel(r) and r["first_line_s"] is not None]
        return {"n": len(xs), "median": statistics.median(xs) if xs else None, "p90": pct(xs, 0.9),
                "max": max(xs) if xs else None}
    return {"trim_turns": stat(lambda r: r["window_moved"] and not r["impatient"]),
            "normal_turns": stat(lambda r: not r["window_moved"] and not r["impatient"]),
            "impatient_turns": stat(lambda r: r["impatient"]),
            "prewarms_used": sum(1 for r in rows if (r.get("prewarm") or {}).get("applied")),
            "prewarms_cancelled": sum(1 for r in rows if (r.get("prewarm") or {}).get("status") == "cancelled"),
            "prewarm_statuses": dict(collections.Counter((r.get("prewarm") or {}).get("status") or "none"
                                                         for r in rows))}


def run(flag, cfg, llm, turns, think, impatient):
    cfg = copy.deepcopy(cfg)
    cfg.setdefault("improvements", {})["prewarm_trim"] = flag
    name = "on" if flag else "off"
    d = tempfile.mkdtemp()
    shutil.copytree(FIX, os.path.join(d, "u"))
    lib = Library(os.path.join(d, "u"))
    st = lib.story("sty_jinyun01")
    chars = {c: lib.character(c) for c in st.character_ids}
    player = lib.player("ply_hyun0001")
    db = Database(os.path.join(d, "mimir.db"))
    store = ChatStore(db)
    runner = JobRunner(store, llm, cfg, lambda cid: {"story": st, "chars": chars, "player": player})
    runner.start()
    rows = []
    try:
        sess = PersistentSession.create(llm, cfg, st, chars, player, store, runner=runner, rng=random.Random(7))
        sess.length_profile = "normal"
        for i in range(turns):
            msg = MESSAGES[i % len(MESSAGES)]
            hurry = bool(impatient) and i > 0 and i % impatient == 0
            first_kept_before = _first_kept(sess)
            gpu = gpu_now()
            stats = {}
            for ev in sess.turn(msg):
                if ev.kind == "done":
                    stats = ev.stats
            req = (stats.get("requests") or [{}])[0]
            row = {"setting": name, "turn": i + 1, "impatient": hurry, "first_line_s": stats.get("first_line_s"),
                   "window_moved": _first_kept(sess) != first_kept_before or bool(stats.get("trimmed")),
                   "engine_trimmed": bool(stats.get("trimmed")), "prompt_n": req.get("prompt_n"),
                   "cache_n": req.get("cache_n"), "history_tokens": (stats.get("parts") or {}).get("part3_history"),
                   "history_budget": stats.get("history_budget"), "prewarm": getattr(sess, "last_prewarm", None),
                   "gpu_before": gpu}
            rows.append(row)
            print(f"[prewarm {name}] turn {i + 1:3d} first {row['first_line_s'] or 0:.2f}s moved "
                  f"{row['window_moved']} prompt_n {row['prompt_n']} prewarm {row['prewarm']}", flush=True)
            nxt = (i + 1) % impatient == 0 if impatient else False
            if not nxt:                                    # the player reads and types
                runner.wait_idle(300)
                pw = getattr(sess, "_prewarm", None)
                if pw is not None and pw.thread is not None:
                    pw.thread.join(120)
                time.sleep(think)
    finally:
        runner.stop()
        db.close()
    return rows


def _first_kept(sess):
    if 0 <= sess.history_start < len(sess.history):
        return sess.history[sess.history_start].meta.get("user_ref")
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--setting", choices=("both", "off", "on"), default="both")
    ap.add_argument("--turns", type=int, default=70)
    ap.add_argument("--think", type=float, default=1.0)
    ap.add_argument("--impatient", type=int, default=7, help="every Nth turn is sent without waiting (0 = never)")
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    cfg = load_config()
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, "trim_eval_llama.log"))
    res = {"turns": [], "summary": {}, "args": vars(args)}
    try:
        for flag in {"both": (False, True), "off": (False,), "on": (True,)}[args.setting]:
            rows = run(flag, cfg, llm, args.turns, args.think, args.impatient)
            res["turns"] += rows
            res["summary"]["on" if flag else "off"] = summary(rows)
    finally:
        with open(os.path.join(OUT, "trim_eval.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, default=str)
        if started:
            llm.stop()
    print(json.dumps(res["summary"], indent=1))


if __name__ == "__main__":
    main()
