"""Follow-up to trivia_eval.py: is one planted fact (default: the allergy, exchange 59) lost by extract_filter on,
or was the single run just unlucky sampling? Re-extracts that one exchange with N seeds per setting. The chat up to
it is inserted without extraction (fresh database per seed), so only the target reply is extracted.

  .venv/Scripts/python tests/phase4/trivia_seeds.py [--exchange 59] [--word allerg] [--seeds 10]

Writes reports/phase4_data/trivia_seeds.json. Needs the GPU (starts llama-server if needed, stops it if it did).
"""
import argparse
import copy
import json
import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(__file__))
from trivia_eval import CHATS, FIX, OUT, SeededLLM  # noqa: E402
from server.engine.config import load_config  # noqa: E402
from server.engine.llm import LlamaServer  # noqa: E402
from server.engine.models import Library  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.jobs import JobRunner  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402


def once(flag, seed, chats, cfg, llm, upto):
    cfg = copy.deepcopy(cfg)
    cfg.setdefault("improvements", {})["extract_filter"] = flag
    lib = Library(FIX)
    st = lib.story(chats["story_id"])
    chars = {c: lib.character(c) for c in st.character_ids}
    player = lib.player(chats["player_id"])
    d = tempfile.mkdtemp()
    db = Database(os.path.join(d, "mimir.db"))
    store = ChatStore(db)
    chat = store.create_chat(st.id, player.id, "seeds")
    parent = None
    for ex in chats["exchanges"][:upto]:
        u = store.add_message(chat, parent, "user", ex["user_raw"], prompt_text=ex["user_prompt"])
        if ex.get("present") is not None:
            store.add_state(chat, "present", ex["present"], source_message_id=u)
        parent = store.add_message(chat, u, "model", ex["reply"], prompt_text=ex["reply"], blocks=ex["blocks"])
    seeded = SeededLLM(llm)
    seeded.seed = seed
    runner = JobRunner(store, seeded, cfg, lambda cid: {"chars": chars, "player": player, "story": st})
    store.add_job(chat, "extract", parent)
    job = store.next_job()
    runner._run(job)
    mems = [m["text"] for m in store.memories(chat)]
    info = json.loads(store.db.one("SELECT error FROM jobs WHERE id=?", (job["id"],))[0] or "{}")
    db.close()
    return mems, info.get("rejected", [])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exchange", type=int, default=59)
    ap.add_argument("--word", default="allerg")
    ap.add_argument("--seeds", type=int, default=10)
    a = ap.parse_args()
    chats = json.load(open(CHATS, encoding="utf-8"))
    cfg = load_config()
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, "trivia_seeds_llama.log"))
    res = {"exchange": a.exchange, "word": a.word, "runs": []}
    try:
        for flag in (False, True):
            for s in range(a.seeds):
                seed = 1000 + a.exchange if s == 0 else 5000 + s     # seed 0 = the one trivia_eval used
                mems, rej = once(flag, seed, chats, cfg, llm, a.exchange)
                hit = any(a.word in m.lower() for m in mems)
                dropped = [x for x in rej if a.word in x.lower()]
                res["runs"].append({"extract_filter": flag, "seed": seed, "found": hit, "memories": mems,
                                    "dropped_with_word": dropped})
                print(f"filter {flag} seed {seed}: found {hit} {mems} {dropped}", flush=True)
        for flag in (False, True):
            rs = [r for r in res["runs"] if r["extract_filter"] == flag]
            res["on" if flag else "off"] = f"{sum(r['found'] for r in rs)}/{len(rs)}"
    finally:
        with open(os.path.join(OUT, "trivia_seeds.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False)
        if started:
            llm.stop()
    print(res.get("off"), res.get("on"))


if __name__ == "__main__":
    main()
