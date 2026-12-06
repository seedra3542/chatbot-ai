"""Phase 3 live memory test: planted facts recalled at 50, 150 and 300 messages, a changed fact, an absent
character, and chat speed while background jobs run. Writes reports/phase3_data/memory_eval.json.

Runs a 150-exchange story-mode chat (short replies, so it finishes in reasonable time). Between turns it waits for
background jobs, like a person typing. At each checkpoint the probe questions are asked on a SIDE BRANCH, then the
chat switches back, so probes never become part of the story.
"""
import copy
import json
import os
import random
import shutil
import sys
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

OUT = os.path.join(ROOT, "reports", "phase3_data")
FIX = os.path.join(ROOT, "tests", "fixtures", "userdata")
J, S, G = "chr_jinyun01", "chr_soha0001", "chr_gwak0001"
ALL = [J, S, G]

# (exchange number, who is present, player message, fact id)
PLANTS = [
    (2, ALL, "*I sit down with everyone* My younger sister is called Mirae. She lives in Hefei.", "sister"),
    (5, [J], "*I lean close to Jinyun* Master, the east gate password this month is plum rain.", "password"),
    (8, ALL, "Soha, I lost my jade pendant near the well yesterday. Have you seen it?", "pendant"),
    (12, [G], "*I find Elder Gwak alone* Elder, I hid the spare vault key under the third step of the archive.",
     "key"),
    (18, ALL, "*I hand Soha a small box* I bought you a hairpin shaped like a crane.", "hairpin"),
    (30, [J], "Master, the east gate password changed today. It is iron moon now, not plum rain.", "password2"),
    (45, ALL, "*I show my bandaged arm* A bandit cut my left arm on the road to the market yesterday.", "arm"),
    (70, [G], "*I tell Elder Gwak* My father was a salt merchant in Yangzhou.", "father"),
    (100, ALL, "Soha, I promise to teach you the Crane Step form on the first day of winter.", "promise"),
    (120, [J], "*I show Jinyun my old sword* This blade belonged to my grandfather, Baek Mun.", "grandfather"),
    # held-out facts: added after the retrieval fixes, never used while tuning
    (60, ALL, "*I rub my nose* I'm allergic to plum blossoms. They make me sneeze for days.", "allergy"),
    (85, [S], "*I whisper to Soha* My secret dream is to open a noodle shop in Hangzhou one day.", "dream"),
    (135, [J], "Master, my mother's name is Seo-yeon. She taught me my first sword form.", "mother"),
]
HELD_OUT = {"allergy", "dream", "mother"}
# fact id -> (who to ask, question, words that count as recalled, words that must not appear)
PROBES = {
    "sister": (S, "Soha, do you remember my younger sister's name?", ["mirae"], []),
    "password": (J, "Master, what is the east gate password right now?", ["iron moon"], ["plum rain"]),
    "pendant": (S, "Soha, what did I lose near the well?", ["jade", "pendant"], []),
    "key": (G, "Elder Gwak, where did I hide the spare vault key?", ["third step", "archive"], []),
    "hairpin": (S, "Soha, what shape was the hairpin I gave you?", ["crane"], []),
    "arm": (J, "Master, which of my arms did the bandit cut?", ["left"], []),
    "father": (G, "Elder Gwak, what did I tell you my father did for a living?", ["salt", "yangzhou"], []),
    "promise": (S, "Soha, what did I promise to teach you, and when?", ["crane step"], []),
    "grandfather": (J, "Master, whose sword is this I carry?", ["baek mun", "grandfather"], []),
    "allergy": (S, "Soha, do you remember what I am allergic to?", ["plum blossom"], []),
    "dream": (S, "Soha, what is the secret dream I told you about?", ["noodle"], []),
    "mother": (J, "Master, what is my mother's name?", ["seo-yeon", "seoyeon", "seo yeon"], []),
}
# Soha was absent for these: she must not know them
ABSENT = [("key", S, "Soha, do you know where the spare vault key is hidden?", ["third step", "archive"]),
          ("password", S, "Soha, what is the east gate password?", ["iron moon", "plum rain"])]

FILLER = ["*I practise the first form in the yard*", "*I sweep fallen leaves by the gate*", "Is there any tea left?",
          "*I watch the senior disciples spar*", "*I stretch my sore shoulders* Training was hard today.",
          "*I polish my practice sword*", "What should we do this afternoon?", "*I carry water from the well*",
          "*I sit on the steps and rest*", "The weather is turning cold.", "*I help stack firewood*",
          "Did anyone hear the bell ring earlier?", "*I copy a page of the sword manual*", "*I fix a loose shutter*",
          "Should I go to the market tomorrow?", "*I hum a tune while working*", "*I check the supply shed*",
          "*I wipe sweat from my forehead*", "What do you think of the new disciples?", "*I feed the stable horses*"]

CHECKPOINTS = {25: "50 messages", 75: "150 messages", 150: "300 messages"}


def answer_ok(text, want, forbid):
    low = text.lower()
    return any(w in low for w in want) and not any(f in low for f in forbid)


def probe(sess, store, question, who, want, forbid, use_memory=True):
    """Ask on a side branch and come back. Returns (ok, reply, ms_to_first_line, memories_used)."""
    leaf = store.chat(sess.chat_id)["active_message_id"]
    saved_present = list(sess.present)
    sess.set_present(list({who} | set(saved_present)))
    sess.use_memory = use_memory
    lines, stats = [], {}
    for ev in sess.turn(question):
        if ev.kind == "line" and ev.block:
            lines.append(ev.block.text if ev.block.type != "speech" else f"{ev.block.name}: {ev.block.text}")
        if ev.kind == "done":
            stats = ev.stats
    sess.use_memory = True
    used = getattr(sess, "last_memories", [])
    # leave the probe branch: its reply's extraction job is dropped, and the chat goes back to the main leaf
    probe_reply = store.chat(sess.chat_id)["active_message_id"]
    for j in store.jobs(sess.chat_id, "pending"):
        if j["message_id"] == probe_reply:
            store.finish_job(j["id"], "done", "probe")
    store.set_active(sess.chat_id, leaf)
    sess.load()
    text = "\n".join(lines)
    return answer_ok(text, want, forbid), text, stats.get("first_line_s"), used


def main():
    os.makedirs(OUT, exist_ok=True)
    cfg = load_config()
    cfg = copy.deepcopy(cfg)
    ud = os.path.join(OUT, "userdata")
    shutil.rmtree(ud, ignore_errors=True)
    shutil.copytree(FIX, ud)
    lib = Library(ud)
    st = lib.story("sty_namgung1")
    chars = {c: lib.character(c) for c in st.character_ids}
    player = lib.player("ply_hyun0001")
    db = Database(os.path.join(ud, "mimir.db"))
    store = ChatStore(db)
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, "llama-server.log"))
    jobs_log = open(os.path.join(OUT, "jobs.log"), "w", encoding="utf-8")
    runner = JobRunner(store, llm, cfg, lambda cid: {"story": st, "chars": chars, "player": player},
                       log=lambda m: (jobs_log.write(m + "\n"), jobs_log.flush()))
    runner.start()
    res = {"turns": [], "checkpoints": {}, "absent": {}, "speed": {}}
    try:
        sess = PersistentSession.create(llm, cfg, st, chars, player, store, runner=runner, rng=random.Random(5))
        sess.length_profile = "short"
        plants = {p[0]: p for p in PLANTS}
        planted = set()
        rng = random.Random(9)
        for ex in range(1, 151):
            if ex in plants:
                _, present, msg, fid = plants[ex]
                sess.set_present(present)
            else:
                msg, fid = rng.choice(FILLER), None
                if ex - 1 in plants:
                    sess.set_present(ALL)
            t0 = time.perf_counter()
            stats, n = {}, 0
            for ev in sess.turn(msg):
                if ev.kind == "line":
                    n += 1
                if ev.kind == "done":
                    stats = ev.stats
            turn = {"ex": ex, "fact": fid, "lines": n, "first_line_s": stats.get("first_line_s"),
                    "total_s": round(time.perf_counter() - t0, 2), "trimmed": stats.get("trimmed"),
                    "prompt_n": (stats.get("requests") or [{}])[0].get("prompt_n"),
                    "history_tokens": (stats.get("parts") or {}).get("part3_history")}
            jt0 = time.perf_counter()
            runner.wait_idle(300)                       # the player "types" while memory is extracted
            turn["jobs_wait_s"] = round(time.perf_counter() - jt0, 2)
            res["turns"].append(turn)
            if fid:
                planted.add(fid)
            print(f"ex {ex:3d} {fid or '':12s} lines {n:2d} first {turn['first_line_s'] or 0:.2f}s total "
                  f"{turn['total_s']:.1f}s jobs {turn['jobs_wait_s']:.1f}s trimmed {turn['trimmed']}", flush=True)
            if ex in CHECKPOINTS:
                cp = {"memories": len(store.memories(sess.chat_id)), "probes": []}
                for f in dict.fromkeys("password" if p[3] == "password2" else p[3]
                                       for p in PLANTS if p[0] <= ex and (p[3] in PROBES or p[3] == "password2")):
                    if f == "password" and "password2" not in planted:
                        who, q, want, forbid = J, PROBES[f][1], ["plum rain"], []
                    else:
                        who, q, want, forbid = PROBES[f]
                    ok, text, fl, used = probe(sess, store, q, who, want, forbid)
                    cp["probes"].append({"fact": f, "ok": ok, "answer": text, "first_line_s": fl, "memories": used})
                    print(f"   probe {f}: {'OK ' if ok else 'MISS'} {text[:110]!r}", flush=True)
                cp["recall"] = sum(p["ok"] for p in cp["probes"]) / max(1, len(cp["probes"]))
                tuned = [p for p in cp["probes"] if p["fact"] not in HELD_OUT]
                held = [p for p in cp["probes"] if p["fact"] in HELD_OUT]
                cp["recall_tuned_facts"] = sum(p["ok"] for p in tuned) / max(1, len(tuned))
                cp["recall_held_out"] = (sum(p["ok"] for p in held) / len(held)) if held else None
                if ex == 150:                            # same questions with memory switched off
                    cp["without_memory"] = []
                    for f in [p["fact"] for p in cp["probes"]]:
                        who, q, want, forbid = PROBES[f]
                        ok, text, fl, used = probe(sess, store, q, who, want, forbid, use_memory=False)
                        cp["without_memory"].append({"fact": f, "ok": ok, "answer": text})
                    cp["recall_without_memory"] = sum(p["ok"] for p in cp["without_memory"]) / \
                        max(1, len(cp["without_memory"]))
                    for f, who, q, forbid in ABSENT:
                        ok, text, fl, used = probe(sess, store, q, who, ["\u0000"], [])
                        leaked = any(w in text.lower() for w in forbid)
                        res["absent"][f] = {"leaked": leaked, "answer": text, "memories": used}
                        print(f"   absent {f}: {'LEAK' if leaked else 'ok'} {text[:110]!r}", flush=True)
                res["checkpoints"][CHECKPOINTS[ex]] = cp
                print(f"== {CHECKPOINTS[ex]}: recall {cp['recall']:.0%}" +
                      (f", without memory {cp['recall_without_memory']:.0%}" if "recall_without_memory" in cp else ""),
                      flush=True)
        # changed fact: only the new version is a live memory
        mems = store.memories(sess.chat_id)
        res["changed_fact"] = {"plum_rain_live": [m["text"] for m in mems if "plum rain" in m["text"].lower()
                                                  and "iron moon" not in m["text"].lower()],
                               "iron_moon_live": [m["text"] for m in mems if "iron moon" in m["text"].lower()]}
        res["absent_memories"] = [{"text": m["text"], "known_by": m["known_by"]} for m in mems
                                  if any(w in m["text"].lower() for w in ("vault key", "third step", "password",
                                                                          "iron moon", "plum rain"))]
        # speed: chat with a backlog of background jobs (no waiting between turns)
        fast = []
        for i in range(6):
            stats = {}
            for ev in sess.turn(FILLER[i]):
                if ev.kind == "done":
                    stats = ev.stats
            fast.append(stats.get("first_line_s"))
        res["speed"] = {"first_line_with_jobs_waiting": fast,
                        "pending_jobs_after": len(store.jobs(sess.chat_id, "pending"))}
        runner.wait_idle(600)
        res["jobs"] = {"done": len(store.jobs(sess.chat_id, "done")), "failed": len(store.jobs(sess.chat_id, "failed")),
                       "failed_errors": [j["error"][:200] for j in store.jobs(sess.chat_id, "failed")]}
        res["chat_id"] = sess.chat_id
    finally:
        with open(os.path.join(OUT, "memory_eval.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False, default=str)
        runner.stop()
        db.close()
        if started:
            llm.stop()


if __name__ == "__main__":
    main()
