"""Improvement 3, live: recall of planted facts after 300 messages with [improvements] recall_near_newest off and on.

The same chat as the Phase 3 memory test (tests/phase3/memory_eval.py): 150 exchanges of story mode with short
replies, the same 13 planted facts (3 held out), the same filler messages, the same seeds (session rng 5, filler
rng 9), checkpoints at 50, 150 and 300 messages, probes asked on a side branch. Each setting runs the whole chat from
the start in its own copy of the fixture userdata. Everything else uses config.toml (so the other improvements are
as configured; the file records them).

  .venv/Scripts/python tests/phase4/recall_eval.py [--flag both|off|on] [--exchanges 150]

Writes reports/phase4_data/recall_eval_off.json and recall_eval_on.json (same layout as Phase 3's memory_eval.json,
plus "near_newest": the [Remember: ...] line used for each probe) and reports/phase4_data/recall_eval.json (the
summary: recall per checkpoint, tuned and held-out facts, for both settings). Takes about an hour per setting on the
RTX 4060. Starts llama-server if it is not running and stops it afterwards only if this script started it.
"""
import argparse
import copy
import json
import os
import random
import shutil
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests", "phase3"))
import memory_eval as p3  # noqa: E402
from server.engine.config import load_config  # noqa: E402
from server.engine.llm import LlamaServer  # noqa: E402
from server.engine.models import Library  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.jobs import JobRunner  # noqa: E402
from server.memory.session import PersistentSession  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402

OUT = os.path.join(ROOT, "reports", "phase4_data")


def probe(sess, store, question, who, want, forbid):
    """Phase 3's probe, plus the [Remember: ...] line the session gave for it."""
    ok, text, fl, used = p3.probe(sess, store, question, who, want, forbid)
    return ok, text, fl, used, getattr(sess, "last_near_newest", "")


def run(flag, cfg, llm, exchanges):
    cfg = copy.deepcopy(cfg)
    cfg.setdefault("improvements", {})["recall_near_newest"] = flag
    name = "on" if flag else "off"
    ud = os.path.join(OUT, f"recall_userdata_{name}")
    shutil.rmtree(ud, ignore_errors=True)
    shutil.copytree(p3.FIX, ud)
    lib = Library(ud)
    st = lib.story("sty_namgung1")
    chars = {c: lib.character(c) for c in st.character_ids}
    player = lib.player("ply_hyun0001")
    db = Database(os.path.join(ud, "mimir.db"))
    store = ChatStore(db)
    log = open(os.path.join(OUT, f"recall_eval_{name}_jobs.log"), "w", encoding="utf-8")
    runner = JobRunner(store, llm, cfg, lambda cid: {"story": st, "chars": chars, "player": player},
                       log=lambda m: (log.write(m + "\n"), log.flush()))
    runner.start()
    res = {"recall_near_newest": flag, "improvements": cfg.get("improvements"), "turns": [], "checkpoints": {},
           "absent": {}}
    try:
        sess = PersistentSession.create(llm, cfg, st, chars, player, store, runner=runner, rng=random.Random(5))
        sess.length_profile = "short"
        plants = {p[0]: p for p in p3.PLANTS}
        planted = set()
        rng = random.Random(9)
        for ex in range(1, exchanges + 1):
            if ex in plants:
                _, present, msg, fid = plants[ex]
                sess.set_present(present)
            else:
                msg, fid = rng.choice(p3.FILLER), None
                if ex - 1 in plants:
                    sess.set_present(p3.ALL)
            stats = {}
            for ev in sess.turn(msg):
                if ev.kind == "done":
                    stats = ev.stats
            runner.wait_idle(300)
            if sess._prewarm is not None and sess._prewarm.thread is not None:
                sess._prewarm.thread.join(60)              # the player "types" while the trim is prepared
            res["turns"].append({"ex": ex, "fact": fid, "first_line_s": stats.get("first_line_s"),
                                 "trimmed": stats.get("trimmed"),
                                 "near_newest": getattr(sess, "last_near_newest", "")})
            if fid:
                planted.add(fid)
            print(f"[near_newest {name}] ex {ex:3d} {fid or '':12s} first {stats.get('first_line_s') or 0:.2f}s",
                  flush=True)
            cp_name = p3.CHECKPOINTS.get(ex)
            if cp_name is None and ex == exchanges and exchanges not in p3.CHECKPOINTS:
                cp_name = f"{2 * ex} messages"
            if cp_name:
                cp = {"memories": len(store.memories(sess.chat_id)), "probes": []}
                for f in dict.fromkeys("password" if p[3] == "password2" else p[3]
                                       for p in p3.PLANTS if p[0] <= ex and (p[3] in p3.PROBES or p[3] == "password2")):
                    if f == "password" and "password2" not in planted:
                        who, q, want, forbid = p3.J, p3.PROBES[f][1], ["plum rain"], []
                    else:
                        who, q, want, forbid = p3.PROBES[f]
                    ok, text, fl, used, near = probe(sess, store, q, who, want, forbid)
                    cp["probes"].append({"fact": f, "ok": ok, "answer": text, "first_line_s": fl, "memories": used,
                                         "near_newest": near})
                    print(f"   probe {f}: {'OK ' if ok else 'MISS'} {text[:100]!r}", flush=True)
                cp["recall"] = sum(p["ok"] for p in cp["probes"]) / max(1, len(cp["probes"]))
                tuned = [p for p in cp["probes"] if p["fact"] not in p3.HELD_OUT]
                held = [p for p in cp["probes"] if p["fact"] in p3.HELD_OUT]
                cp["recall_tuned_facts"] = sum(p["ok"] for p in tuned) / max(1, len(tuned))
                cp["recall_held_out"] = (sum(p["ok"] for p in held) / len(held)) if held else None
                if ex == exchanges:
                    for f, who, q, forbid in p3.ABSENT:
                        ok, text, fl, used, near = probe(sess, store, q, who, ["\u0000"], [])
                        res["absent"][f] = {"leaked": any(w in text.lower() for w in forbid), "answer": text,
                                            "near_newest": near}
                res["checkpoints"][cp_name] = cp
                print(f"== {cp_name}: recall {cp['recall']:.0%}", flush=True)
        res["chat_id"] = sess.chat_id
    finally:
        with open(os.path.join(OUT, f"recall_eval_{name}.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False, default=str)
        runner.stop()
        db.close()
        log.close()
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--flag", choices=("both", "off", "on"), default="both")
    ap.add_argument("--exchanges", type=int, default=150)
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    cfg = load_config()
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, "recall_eval_llama.log"))
    summary = {}
    try:
        for flag in {"both": (False, True), "off": (False,), "on": (True,)}[args.flag]:
            t0 = time.time()
            r = run(flag, cfg, llm, args.exchanges)
            summary["on" if flag else "off"] = {
                "minutes": round((time.time() - t0) / 60, 1),
                "checkpoints": {k: {"recall": v["recall"], "tuned": v["recall_tuned_facts"],
                                    "held_out": v["recall_held_out"], "n": len(v["probes"])}
                                for k, v in r["checkpoints"].items()},
                "absent_leaks": sum(1 for a in r["absent"].values() if a["leaked"])}
    finally:
        with open(os.path.join(OUT, "recall_eval.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=1)
        if started:
            llm.stop()
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
