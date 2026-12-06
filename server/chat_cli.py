"""Mimir command-line chat (saved in userdata/mimir.db).

  .venv/Scripts/python -m server.chat_cli --story sty_jinyun01 --player ply_hyun0001          (new chat)
  .venv/Scripts/python -m server.chat_cli --chat 3                                          (continue chat 3)
  .venv/Scripts/python -m server.chat_cli --list                                            (list chats)

Story:     /regen  /resume  /notes  /present Name,Name  /length short|normal  /stats  /quit
Memory:    /mem  /mem add TEXT  /mem edit ID TEXT  /mem pin ID  /mem unpin ID  /mem del ID
History:   /history  /edit MSG_ID TEXT  /delete MSG_ID  /branches  /switch MSG_ID
Files:     /backup  /export FILE  /import FILE
Input syntax: *action*  plain speech  (side note)  \\( for a literal bracket.
"""
import argparse
import json
import os
import sys
import time

from .engine.config import ROOT, load_config
from .engine.llm import LlamaServer, LLMError
from .engine.models import Library, DefinitionError
from .memory.backup import make_backup, list_backups
from .memory.db import Database
from .memory.jobs import JobRunner
from .memory.session import PersistentSession
from .memory.store import ChatStore


def show(block):
    if block is None:
        return
    if block.type == "direction":
        print(f"**{block.text}**", flush=True)
    elif block.type == "speech":
        print(f'{block.name}: "{block.text}"', flush=True)
    else:
        print(f"({block.text})", flush=True)


class App:
    def __init__(self, cfg, userdata):
        self.cfg = cfg
        self.userdata = userdata
        self.lib = Library(userdata)
        self.db = Database(os.path.join(userdata, "mimir.db"))
        self.store = ChatStore(self.db)
        self.llm = LlamaServer(cfg)
        self.runner = None
        self.defs = {}

    def context(self, chat_id):
        if chat_id not in self.defs:
            ch = self.store.chat(chat_id)
            st = self.lib.story(ch["story_id"])
            self.defs[chat_id] = {"story": st, "chars": {c: self.lib.character(c) for c in st.character_ids},
                                  "player": self.lib.player(ch["player_id"])}
        return self.defs[chat_id]

    def start_jobs(self):
        if self.cfg["memory"]["extract"]:
            log = open(os.path.join(self.userdata, "logs", "jobs.log"), "a", encoding="utf-8")
            self.runner = JobRunner(self.store, self.llm, self.cfg, self.context,
                                    max_attempts=self.cfg["memory"]["max_job_attempts"],
                                    log=lambda msg: (log.write(time.strftime("%H:%M:%S ") + msg + "\n"), log.flush()))
            self.runner.start()

    def maybe_backup(self, label=""):
        b = list_backups(self.userdata)
        due = not b or time.time() - os.path.getmtime(os.path.join(self.userdata, "backups", b[-1], "mimir.db")) > \
            self.cfg["backup"]["every_hours"] * 3600
        if due or label:
            return make_backup(self.userdata, self.db, keep=self.cfg["backup"]["keep"], label=label)

    def open_session(self, chat_id=None, story_id=None, player_id=None):
        if chat_id is None:
            st = self.lib.story(story_id)
            chars = {c: self.lib.character(c) for c in st.character_ids}
            player = self.lib.player(player_id)
            s = PersistentSession.create(self.llm, self.cfg, st, chars, player, self.store, runner=self.runner,
                                         model_version=os.path.basename(self.cfg["server"]["model"]))
            self.defs[s.chat_id] = {"story": st, "chars": chars, "player": player}
            return s
        c = self.context(chat_id)
        return PersistentSession(self.llm, self.cfg, c["story"], c["chars"], c["player"], self.store, chat_id,
                                 runner=self.runner, model_version=os.path.basename(self.cfg["server"]["model"]))


def main():
    ap = argparse.ArgumentParser(description="Mimir command-line chat")
    ap.add_argument("--story")
    ap.add_argument("--player")
    ap.add_argument("--chat", type=int)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--userdata", default=os.path.join(ROOT, "userdata"))
    ap.add_argument("--fallback", action="store_true", help="use the smaller fallback model")
    a = ap.parse_args()
    cfg = load_config()
    os.makedirs(os.path.join(a.userdata, "logs"), exist_ok=True)
    app = App(cfg, a.userdata)
    if a.list:
        for c in app.store.chats():
            print(f"  chat {c['id']}: {c['title']} ({c['story_id']}, {c['player_id']})")
        return 0
    if a.chat is None and not (a.story and a.player):
        print("Give --chat ID to continue a chat, or --story and --player for a new one (--list shows chats).")
        return 1
    try:
        app.llm.start(log_path=os.path.join(a.userdata, "llama-server.log"),
                      model=cfg["server"]["fallback_model"] if a.fallback else None)
        app.maybe_backup()
        app.start_jobs()
        sess = app.open_session(a.chat, a.story, a.player)
        return chat(app, sess)
    except (LLMError, DefinitionError, FileNotFoundError, KeyError) as e:
        print(f"Error: {e}")
        return 1
    finally:
        if app.runner:
            app.runner.stop()
        try:
            app.maybe_backup(label="exit")
        except Exception as e:  # a failed backup must not hide the real error
            print(f"(Backup on exit failed: {e})")
        app.db.close()
        app.llm.stop()     # only stops a server this process started


def chat(app, sess):
    store = sess.store
    log = open(os.path.join(app.userdata, "logs", f"cli-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "a",
               encoding="utf-8")
    print(f"Mimir: {sess.story.title} ({sess.story.mode} mode), chat {sess.chat_id}. You are {sess.player.name}. "
          f"/quit to leave.\n")
    if sess.history:
        for line in sess.history[-1].text.splitlines():
            print(line)
    if sess.dangling_user:
        print("\n(Your last message never got a reply. Type /resume to write it.)")
    try:
        while True:
            try:
                raw = input(f"\n{sess.player.name}> ").strip()
            except EOFError:
                break
            if not raw:
                continue
            if raw == "/quit":
                break
            if raw.startswith("/") and command(app, sess, raw):
                continue
            if raw == "/regen":
                events = sess.regenerate()
            elif raw == "/resume":
                events = sess.resume_dangling()
            else:
                events = sess.turn(raw)
            print()
            for ev in events:
                if ev.kind == "line":
                    show(ev.block)
                elif ev.kind == "error":
                    print(ev.text)
                elif ev.kind == "done":
                    log.write(json.dumps({"input": raw, "stats": ev.stats}, ensure_ascii=False, default=str) + "\n")
                    log.flush()
    except KeyboardInterrupt:
        pass
    finally:
        log.close()
    return 0


def command(app, sess, raw):
    """Handle a /command. Returns True if it was one (regen/resume are handled by the caller)."""
    store = sess.store
    parts = raw.split(maxsplit=2)
    cmd = parts[0]
    try:
        if cmd in ("/regen", "/resume"):
            return False
        if cmd == "/notes":
            for i, n in enumerate(sess.side_notes, 1):
                print(f"  {i}. {n}")
            for n in sess.once_notes:
                print(f"  (next reply only) {n}")
            if not sess.side_notes and not sess.once_notes:
                print("  (no side notes)")
        elif cmd == "/stats":
            print(json.dumps(sess.last_stats, indent=1, default=str))
        elif cmd == "/present":
            names = [x.strip() for x in raw[len("/present"):].split(",") if x.strip()]
            ids = [cid for cid, c in sess.chars.items() if c.short_name in names]
            if ids:
                sess.set_present(ids)
            print("  present:", ", ".join(sess.chars[i].short_name for i in sess.present))
        elif cmd == "/length":
            arg = raw[len("/length"):].strip()
            if arg in ("short", "normal"):
                sess.length_profile = arg
            print(f"  reply length: {sess.length_profile}")
        elif cmd == "/mem":
            sub = parts[1] if len(parts) > 1 else "list"
            rest = parts[2] if len(parts) > 2 else ""
            if sub == "list":
                for m in sess.memory_list():
                    kb = m["known_by"] if m["known_by"] == "everyone" else \
                        ", ".join(sess.chars[k].short_name for k in m["known_by"] if k in sess.chars) or "nobody"
                    print(f"  [{m['id']}] {'(pinned) ' if m['pinned'] else ''}{m['text']}  <known by {kb}; "
                          f"importance {m['importance']}>")
            elif sub == "add":
                print("  added memory", sess.memory_add(rest or raw.split(maxsplit=2)[-1]))
            elif sub == "edit":
                mid, text = rest.split(maxsplit=1)
                sess.memory_edit(int(mid), text)
            elif sub in ("pin", "unpin"):
                sess.memory_pin(int(rest), sub == "pin")
            elif sub == "del":
                sess.memory_delete(int(rest))
            else:
                print("  /mem, /mem add TEXT, /mem edit ID TEXT, /mem pin ID, /mem unpin ID, /mem del ID")
        elif cmd == "/history":
            for m in store.path(sess.chat_id)[-20:]:
                first = (m["raw_text"].splitlines() or [""])[0][:90]
                print(f"  [{m['id']}] {m['role']:<5} {m['status']:<8} {first}")
        elif cmd == "/edit":
            mid, text = int(parts[1]), parts[2]
            for ev in sess.edit_message(mid, text):
                if ev.kind == "line":
                    show(ev.block)
                elif ev.kind == "error":
                    print(ev.text)
            print("  edited.")
        elif cmd == "/delete":
            ids = sess.delete_from(int(parts[1]))
            print(f"  deleted {len(ids)} message(s).")
        elif cmd == "/branches":
            last = next((m for m in reversed(store.path(sess.chat_id)) if m["role"] == "model"), None)
            if last:
                for sib in store.siblings(last["id"]):
                    mark = "*" if sib["id"] == last["id"] else " "
                    print(f" {mark}[{sib['id']}] {(sib['raw_text'].splitlines() or [''])[0][:90]}")
        elif cmd == "/switch":
            sess.switch_to(int(parts[1]))
            print("  switched.")
        elif cmd == "/backup":
            print("  backup:", app.maybe_backup(label="manual"))
        elif cmd == "/export":
            with open(parts[1], "w", encoding="utf-8") as f:
                json.dump(store.export_chat(sess.chat_id), f, ensure_ascii=False, indent=1)
            print("  exported.")
        elif cmd == "/import":
            with open(parts[1], encoding="utf-8") as f:
                print("  imported as chat", store.import_chat(json.load(f)))
        else:
            print("  unknown command")
    except (ValueError, IndexError, KeyError) as e:
        print(f"  ({e})")
    return True


if __name__ == "__main__":
    sys.exit(main())
