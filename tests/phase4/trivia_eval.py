"""Improvement 1, live: how much trivia does extraction store, with [improvements] extract_filter off and on?

Both runs extract memories from the SAME fixed exchanges, one reply at a time, in order, exactly as the background
job does (JobRunner._run on slot 1, with a fixed seed per reply so both settings see the same sampling):
- the exchanges are the Phase 3 memory test's chat (reports/phase3_data/userdata/mimir.db, read-only), saved once to
  reports/phase4_data/trivia_chats.json; later runs read that file, so every run uses identical input
- if neither exists, a chat is generated once with the real model (150 exchanges, the Phase 3 script's messages and
  planted facts) and saved to that file

Each stored memory is scored with a FIXED keyword rubric (rubric() below: lasting / trivia / unclear; it is separate
from the filter's own scoring) and all memories are saved for a human check. The planted facts are checked too:
a filter that drops a real fact is worse than one that keeps some trivia.

  .venv/Scripts/python tests/phase4/trivia_eval.py [--settings both|off|on] [--limit N]

Writes reports/phase4_data/trivia_eval.json (counts, rubric results, every memory, what the filter dropped) and
reports/phase4_data/trivia_eval_memories.txt (the memories side by side, for reading). Starts llama-server if it is
not running and stops it afterwards only if this script started it. Needs the GPU (run nothing else on it).
"""
import argparse
import copy
import json
import os
import random
import re
import shutil
import sqlite3
import sys
import tempfile
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests", "phase3"))
from server.engine.config import load_config  # noqa: E402
from server.engine.llm import LlamaServer  # noqa: E402
from server.engine.models import Library  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.jobs import JobRunner  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402

OUT = os.path.join(ROOT, "reports", "phase4_data")
CHATS = os.path.join(OUT, "trivia_chats.json")
P3 = os.path.join(ROOT, "reports", "phase3_data")
FIX = os.path.join(ROOT, "tests", "fixtures", "userdata")
STORY, PLAYER = "sty_namgung1", "ply_hyun0001"

# Planted facts (Phase 3 memory test) and the words that show a memory holds them.
PLANTED = {
    "sister": ["mirae"], "password": ["plum rain"], "pendant": ["pendant"], "key": ["vault key", "third step"],
    "hairpin": ["hairpin"], "password2": ["iron moon"], "arm": ["left arm", "bandit"], "father": ["salt"],
    "promise": ["crane step"], "grandfather": ["baek mun", "grandfather"], "allergy": ["allerg"],
    "dream": ["noodle"], "mother": ["seo-yeon", "seoyeon", "seo yeon"],
}

# ------------------------------------------------------------------ the fixed rubric (not the filter's scoring)
_RUBRIC_LASTING = {
    "promise": r"\b(promis|swor|vow|oath)",
    "injury or health": r"\b(injur|wound|bandit|cut .{0,20}arm|scar|allerg|sick|poison|broke|blood|bleed|dead|died)",
    "secret or password": r"\b(secret|password|hid|hidden|confess|reveal|admit)",
    "decision or plan": r"\b(decid|plan|will |going to|intend|tomorrow|next |dream|goal|wants to|agree|refus)",
    "family or relationship": r"\b(sister|brother|father|mother|grandfather|family|friend|rival|enemy|trust|owe|"
                              r"debt|master|disciple|betray|love|hate)",
    "possession": r"\b(gave|gift|lost|bought|sold|own|belong|pendant|hairpin|key|sword named|stole|letter|map)",
    "place, name or history": r"\b(lives|born|named|called|from [A-Z]|years ago|used to|merchant|joined|village)",
}
_RUBRIC_TRIVIA = r"\b(command|order|told .{0,20} to |stance|posture|form|drill|practi|train|spar|correct|greet|bow|" \
                 r"nod|smil|glanc|look|watch|walk|step|turn|sigh|laugh|frown|sat |sits|stood|stand|sweep|swept|" \
                 r"polish|carr|stack|stretch|tea|weather|rain|cold|again|began|continued)"


def rubric(text):
    """'lasting' if the memory has a cue of a lasting effect, else 'trivia' if it has a cue of a routine action,
    else 'unclear'. Fixed before the runs; deliberately simple so anyone can check it."""
    low = text.lower()
    hits = [k for k, rx in _RUBRIC_LASTING.items() if re.search(rx, text if k.startswith("place") else low)]
    if hits:
        return "lasting", hits
    if re.search(_RUBRIC_TRIVIA, low):
        return "trivia", []
    return "unclear", []


# ------------------------------------------------------------------ the fixed exchanges
def load_from_phase3():
    path = os.path.join(P3, "userdata", "mimir.db")
    meta = os.path.join(P3, "memory_eval.json")
    if not (os.path.isfile(path) and os.path.isfile(meta)):
        return None
    chat_id = json.load(open(meta, encoding="utf-8")).get("chat_id") or 1
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)      # read-only: never migrate the report's data
    conn.row_factory = sqlite3.Row
    leaf = conn.execute("SELECT active_message_id FROM chats WHERE id=?", (chat_id,)).fetchone()[0]
    path_ids, cur = [], leaf
    while cur is not None:
        r = conn.execute("SELECT id, parent_id FROM messages WHERE id=?", (cur,)).fetchone()
        path_ids.append(r["id"])
        cur = r["parent_id"]
    path_ids.reverse()
    msgs = {r["id"]: dict(r) for r in conn.execute(
        f"SELECT * FROM messages WHERE id IN ({','.join('?' * len(path_ids))})", path_ids)}
    present = None
    out = []
    for i, mid in enumerate(path_ids):
        m = msgs[mid]
        for (v,) in conn.execute("SELECT value FROM state_changes WHERE source_message_id=? AND key='present' "
                                 "ORDER BY id", (mid,)):
            present = json.loads(v)
        if m["role"] == "user" and i + 1 < len(path_ids) and msgs[path_ids[i + 1]]["role"] == "model":
            r = msgs[path_ids[i + 1]]
            if json.loads(m["meta_json"] or "{}").get("opening"):
                continue
            out.append({"user_prompt": m["prompt_text"], "user_raw": m["raw_text"], "reply": r["raw_text"],
                        "blocks": json.loads(r["blocks_json"] or "[]"), "present": present})
    conn.close()
    return {"source": "reports/phase3_data/userdata/mimir.db (Phase 3 memory test, main branch)",
            "story_id": STORY, "player_id": PLAYER, "exchanges": out}


def generate(cfg, llm):
    """Only when no Phase 3 data exists: write a 150-exchange chat once (no extraction), save it."""
    import memory_eval as p3
    from server.memory.session import PersistentSession
    ud = tempfile.mkdtemp()
    shutil.copytree(FIX, os.path.join(ud, "u"))
    lib = Library(os.path.join(ud, "u"))
    st = lib.story(STORY)
    chars = {c: lib.character(c) for c in st.character_ids}
    player = lib.player(PLAYER)
    store = ChatStore(Database(os.path.join(ud, "m.db")))
    sess = PersistentSession.create(llm, cfg, st, chars, player, store, runner=None, rng=random.Random(5))
    sess.length_profile = "short"
    plants = {p[0]: p for p in p3.PLANTS}
    rng = random.Random(9)
    out = []
    for ex in range(1, 151):
        if ex in plants:
            sess.set_present(plants[ex][1])
            msg = plants[ex][2]
        else:
            msg = rng.choice(p3.FILLER)
            if ex - 1 in plants:
                sess.set_present(p3.ALL)
        list(sess.turn(msg))
        path = store.path(sess.chat_id)
        u, r = path[-2], path[-1]
        if r["role"] == "model":
            out.append({"user_prompt": u["prompt_text"], "user_raw": u["raw_text"], "reply": r["raw_text"],
                        "blocks": r["blocks"], "present": list(sess.present)})
        print(f"generated {ex}/150", flush=True)
    return {"source": "generated by tests/phase4/trivia_eval.py", "story_id": STORY, "player_id": PLAYER,
            "exchanges": out}


class SeededLLM:
    """Passes every request to llama-server with a fixed seed (so both settings sample the same way)."""

    def __init__(self, llm):
        self.llm = llm
        self.seed = 1

    def stream(self, prompt, **kw):
        kw["seed"] = self.seed
        return self.llm.stream(prompt, **kw)

    def count(self, text):
        return self.llm.count(text)


def run_setting(flag, chats, cfg, llm, limit, strict_prompt=True):
    cfg = copy.deepcopy(cfg)
    cfg.setdefault("improvements", {})["extract_filter"] = flag
    cfg["improvements"]["extract_strict_prompt"] = strict_prompt
    tag = ("on" if strict_prompt else "filter only") if flag else "off"
    lib = Library(FIX)
    st = lib.story(chats["story_id"])
    chars = {c: lib.character(c) for c in st.character_ids}
    player = lib.player(chats["player_id"])
    d = tempfile.mkdtemp()
    store = ChatStore(Database(os.path.join(d, "mimir.db")))
    chat = store.create_chat(st.id, player.id, "trivia eval")
    seeded = SeededLLM(llm)
    runner = JobRunner(store, seeded, cfg, lambda cid: {"chars": chars, "player": player, "story": st})
    parent, sources, times, dropped, rejected_all = None, {}, [], [], []
    exchanges = chats["exchanges"][:limit] if limit else chats["exchanges"]
    for i, ex in enumerate(exchanges, 1):
        u = store.add_message(chat, parent, "user", ex["user_raw"], prompt_text=ex["user_prompt"])
        if ex.get("present") is not None:
            store.add_state(chat, "present", ex["present"], source_message_id=u)
        r = store.add_message(chat, u, "model", ex["reply"], prompt_text=ex["reply"], blocks=ex["blocks"])
        parent = r
        sources[r] = i
        store.add_job(chat, "extract", r)
        job = store.next_job()
        seeded.seed = 1000 + i                                  # same seed for this reply in both settings
        t0 = time.perf_counter()
        runner._run(job)
        times.append(time.perf_counter() - t0)
        info = json.loads(store.db.one("SELECT error FROM jobs WHERE id=?", (job["id"],))[0] or "{}")
        rej = info.get("rejected", [])
        rejected_all += rej
        dropped += [x for x in rej if x.startswith("trivia (score")]
        print(f"[filter {tag}] {i}/{len(exchanges)} {times[-1]:.1f}s "
              f"memories {len(store.memories(chat))}", flush=True)
    rows = [dict(r) for r in store.db.query("SELECT * FROM memories WHERE chat_id=? ORDER BY id", (chat,))]
    live = {m["id"] for m in store.memories(chat)}
    mems = []
    for m in rows:
        kind, cats = rubric(m["text"])
        mems.append({"id": m["id"], "text": m["text"], "importance": m["importance"], "exchange": sources.get(
            m["source_message_id"]), "live": m["id"] in live, "replaced": m["id"] not in live, "rubric": kind,
            "categories": cats})
    n = len(mems)
    count = {k: sum(1 for m in mems if m["rubric"] == k) for k in ("lasting", "trivia", "unclear")}
    found = {f: any(any(w in m["text"].lower() for w in ws) for m in mems) for f, ws in PLANTED.items()}
    return {"extract_filter": flag, "extract_strict_prompt": bool(flag and strict_prompt), "exchanges": len(exchanges), "stored": n, "live": len(live),
            "rubric": count, "trivia_share": round(count["trivia"] / max(1, n), 3),
            "planted_found": found, "planted_found_n": sum(found.values()),
            "dropped_by_filter": dropped, "rejected_other": [x for x in rejected_all if x not in dropped],
            "seconds_per_job": {"median": sorted(times)[len(times) // 2] if times else None,
                                "max": max(times) if times else None},
            "memories": mems}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--settings", choices=("both", "off", "on", "filter_only", "all"), default="both",
                    help="on = filter + strict prompt; filter_only = filter with the normal prompt; all = the three. "
                         "Results of settings not run this time are kept from trivia_eval.json")
    ap.add_argument("--limit", type=int, default=0, help="use only the first N exchanges (0 = all)")
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    cfg = load_config()
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, "trivia_eval_llama.log"))
    res = {"settings": {}}
    old = os.path.join(OUT, "trivia_eval.json")
    if os.path.isfile(old):
        res["settings"] = json.load(open(old, encoding="utf-8")).get("settings", {})
    try:
        if os.path.isfile(CHATS):
            chats = json.load(open(CHATS, encoding="utf-8"))
        else:
            chats = load_from_phase3() or generate(cfg, llm)
            with open(CHATS, "w", encoding="utf-8") as f:
                json.dump(chats, f, indent=1, ensure_ascii=False)
        res["input"] = {"file": os.path.relpath(CHATS, ROOT), "source": chats["source"],
                        "exchanges": len(chats["exchanges"])}
        runs = {"both": ("off", "on"), "off": ("off",), "on": ("on",), "filter_only": ("filter_only",),
                "all": ("off", "on", "filter_only")}[args.settings]
        for name in runs:
            res["settings"][name] = run_setting(name != "off", chats, cfg, llm, args.limit,
                                                strict_prompt=name == "on")
        off = res["settings"].get("off")
        for name in ("on", "filter_only"):
            on = res["settings"].get(name)
            if off and on:
                res["change" if name == "on" else "change_filter_only"] = {
                    "stored": on["stored"] - off["stored"],
                    "trivia_by_rubric": on["rubric"]["trivia"] - off["rubric"]["trivia"],
                    "lasting_by_rubric": on["rubric"]["lasting"] - off["rubric"]["lasting"],
                    "planted_found": on["planted_found_n"] - off["planted_found_n"]}
    finally:
        with open(os.path.join(OUT, "trivia_eval.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False)
        with open(os.path.join(OUT, "trivia_eval_memories.txt"), "w", encoding="utf-8") as f:
            for name, r in res["settings"].items():
                f.write(f"===== extract_filter {name}: {r['stored']} stored, rubric {r['rubric']}, planted facts "
                        f"found {r['planted_found_n']}/{len(PLANTED)}\n")
                for m in r["memories"]:
                    f.write(f"[ex {m['exchange']}] [{m['rubric']:7s}] (imp {m['importance']})"
                            f"{' (replaced)' if m['replaced'] else ''} {m['text']}\n")
                f.write("\n-- dropped by the filter:\n" + "\n".join(r["dropped_by_filter"]) + "\n\n")
        if started:
            llm.stop()
    for name, r in res["settings"].items():
        print(f"extract_filter {name}: stored {r['stored']}, rubric {r['rubric']}, "
              f"planted found {r['planted_found_n']}/{len(PLANTED)}")


if __name__ == "__main__":
    main()
