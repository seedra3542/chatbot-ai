"""Phase 3 crash tests: kill the program mid-reply and mid-background-job; nothing may be lost or duplicated.
Also branch/regenerate/edit/delete with real extraction. Writes reports/phase3_data/crash_eval.json.

  parent:  .venv/Scripts/python tests/phase3/crash_eval.py
  (it starts copies of itself as child processes and kills them with taskkill /F)
"""
import json
import os
import random
import shutil
import subprocess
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
PY = sys.executable


def open_all(ud, cfg, llm, runner=False):
    lib = Library(ud)
    st = lib.story("sty_namgung1")
    chars = {c: lib.character(c) for c in st.character_ids}
    player = lib.player("ply_hyun0001")
    db = Database(os.path.join(ud, "mimir.db"))
    store = ChatStore(db)
    jr = JobRunner(store, llm, cfg, lambda cid: {"story": st, "chars": chars, "player": player}) if runner else None
    return st, chars, player, db, store, jr


# ---------------------------------------------------------------- child processes
def child_reply(ud):
    cfg = load_config()
    llm = LlamaServer(cfg)
    st, chars, player, db, store, _ = open_all(ud, cfg, llm)
    s = PersistentSession.create(llm, cfg, st, chars, player, store, rng=random.Random(1))
    print(f"CHAT {s.chat_id}", flush=True)
    for ev in s.turn("*I join the line next to Soha* Morning, everyone. Any news about the tournament?"):
        if ev.kind == "line":
            print("LINE", flush=True)
    print("DONE", flush=True)


def child_job(ud, chat_id):
    cfg = load_config()
    llm = LlamaServer(cfg)
    st, chars, player, db, store, jr = open_all(ud, cfg, llm, runner=True)
    jr.log = lambda m: print("JOB", m, flush=True)
    jr.start()
    print("RUNNER", flush=True)
    while True:
        time.sleep(0.2)
        if store.jobs(status="running"):
            print("RUNNING", flush=True)


def spawn(*args):
    return subprocess.Popen([PY, __file__, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", cwd=ROOT)


def kill(p):
    subprocess.run(["taskkill", "/F", "/PID", str(p.pid)], capture_output=True)
    p.wait(10)


# ---------------------------------------------------------------- parent
def main():
    os.makedirs(OUT, exist_ok=True)
    ud = os.path.join(OUT, "crash_userdata")
    shutil.rmtree(ud, ignore_errors=True)
    shutil.copytree(FIX, ud)
    cfg = load_config()
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, "crash-llama-server.log"))
    res = {}
    try:
        # 1. kill mid-reply after 3 lines
        p = spawn("reply", ud)
        chat_id, lines = None, 0
        for line in p.stdout:
            if line.startswith("CHAT"):
                chat_id = int(line.split()[1])
            if line.startswith("LINE"):
                lines += 1
                if lines >= 3:
                    kill(p)
                    break
        st, chars, player, db, store, jr = open_all(ud, cfg, llm)
        path = store.path(chat_id)
        before = {"user_saved": path[-2]["raw_text"] if len(path) >= 2 else None,
                  "reply_status": path[-1]["status"], "reply_lines": len(path[-1]["raw_text"].splitlines())}
        s = PersistentSession(llm, cfg, st, chars, player, store, chat_id)
        after = store.path(chat_id)[-1]
        res["mid_reply"] = {"lines_seen_before_kill": lines, **before, "status_after_restart": after["status"],
                            "partial_kept_lines": len(after["raw_text"].splitlines()),
                            "history_has_partial": s.history[-1].text == after["prompt_text"]}
        # the player can regenerate the cut reply
        n = 0
        for ev in s.regenerate():
            n += ev.kind == "line"
        res["mid_reply"]["regenerated_lines"] = n
        res["mid_reply"]["jobs_queued"] = len(store.jobs(chat_id, "pending"))
        print("mid-reply:", res["mid_reply"], flush=True)
        db.close()

        # 2. kill mid-job: a child runs the background worker; kill it while extraction is running
        p = spawn("job", ud, str(chat_id))
        state = None
        t0 = time.time()
        for line in p.stdout:
            if line.startswith("RUNNING"):
                time.sleep(0.5)
                kill(p)
                state = "killed while running"
                break
            if time.time() - t0 > 120:
                kill(p)
                state = "timeout"
                break
        st, chars, player, db, store, jr = open_all(ud, cfg, llm, runner=True)   # recover_jobs runs here
        recovered = store.jobs(chat_id, "pending")
        jr.start()
        jr.wait_idle(300)
        mems = store.memories(chat_id)
        # run the same extraction a second time: still no duplicates
        last_reply = store.path(chat_id)[-1]["id"]
        store.add_job(chat_id, "extract", last_reply)
        jr.wait_idle(300)
        mems2 = store.memories(chat_id)
        res["mid_job"] = {"kill": state, "pending_after_restart": len(recovered),
                          "done": len(store.jobs(chat_id, "done")), "failed": len(store.jobs(chat_id, "failed")),
                          "memories": len(mems), "memories_after_rerun": len(mems2),
                          "memory_texts": [m["text"] for m in mems2]}
        print("mid-job:", res["mid_job"], flush=True)

        # 3. regenerate / edit / delete / branch with real extraction
        s = PersistentSession(llm, cfg, st, chars, player, store, chat_id, runner=jr, rng=random.Random(2))
        s.length_profile = "short"
        s.set_present(["chr_jinyun01"])

        def say(msg):
            for _ in s.turn(msg):
                pass
            jr.wait_idle(300)

        say("*I lean close to Jinyun* Master, the east gate password this month is plum rain.")
        plant_reply = store.path(chat_id)[-1]["id"]
        has = lambda w: [m["text"] for m in store.memories(chat_id) if w in m["text"].lower()]  # noqa: E731
        r = {"after_plant": has("plum rain")}
        for _ in s.regenerate():
            pass
        jr.wait_idle(300)
        regen_reply = store.path(chat_id)[-1]["id"]
        r["regenerated_is_sibling"] = store.message(regen_reply)["parent_id"] == store.message(plant_reply)["parent_id"]
        r["after_regenerate"] = has("plum rain")       # re-extracted from the new reply only
        r["old_reply_memories_hidden"] = all(m["source_message_id"] != plant_reply for m in store.memories(chat_id))
        s.switch_to(plant_reply)                         # the first branch still exists, with its own memory
        r["switch_back_to_first_branch"] = has("plum rain")
        s.switch_to(regen_reply)
        say("*I nod and step back*")
        user_plant = store.message(regen_reply)["parent_id"]
        for _ in s.edit_message(user_plant, "*I lean close to Jinyun* Master, the east gate password this month is "
                                            "willow smoke."):
            pass
        jr.wait_idle(300)
        r["after_edit_plum"] = has("plum rain")
        r["after_edit_willow"] = has("willow smoke")
        r["message_versions"] = store.db.one("SELECT COUNT(*) FROM message_versions WHERE message_id=?",
                                             (user_plant,))[0]
        s.delete_from(user_plant)
        r["after_delete"] = has("willow smoke") + has("plum rain")
        res["branches"] = r
        print("branches:", r, flush=True)
        jr.stop()
        db.close()
    finally:
        with open(os.path.join(OUT, "crash_eval.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False, default=str)
        if started:
            llm.stop()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "reply":
        child_reply(sys.argv[2])
    elif len(sys.argv) > 1 and sys.argv[1] == "job":
        child_job(sys.argv[2], int(sys.argv[3]))
    else:
        main()
