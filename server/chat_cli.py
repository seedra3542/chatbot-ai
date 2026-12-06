"""Mimir command-line chat (Phase 2).

  .venv/Scripts/python -m server.chat_cli --story sty_jinyun01 --player ply_hyun0001

Commands: /regen  /notes  /present Name,Name  /length short|normal  /stats  /quit
Input syntax: *action*  plain speech  (side note)  \\( for a literal bracket.
"""
import argparse
import json
import os
import sys
import time

from .engine.config import ROOT, load_config
from .engine.engine import Session
from .engine.llm import LlamaServer, LLMError
from .engine.models import Library, DefinitionError
from .engine.output import LineValidator


def show(block):
    if block is None:
        return
    if block.type == "direction":
        print(f"**{block.text}**", flush=True)
    elif block.type == "speech":
        print(f'{block.name}: "{block.text}"', flush=True)
    else:
        print(f"({block.text})", flush=True)


def load_session(cfg, llm, userdata, story_id, player_id):
    lib = Library(userdata)
    story = lib.story(story_id)
    chars = {cid: lib.character(cid) for cid in story.character_ids}
    player = lib.player(player_id)
    s = Session(llm, cfg, story, chars, player)
    if story.opening_scene:
        v = LineValidator(speakers=s.speakers(), player_name=player.name, minors_present=False)
        if all(v.check(l).ok for l in story.opening_scene.splitlines() if l.strip()):
            s.add_opening(story.opening_scene)
    return s


def main():
    ap = argparse.ArgumentParser(description="Mimir command-line chat")
    ap.add_argument("--story", required=True)
    ap.add_argument("--player", required=True)
    ap.add_argument("--userdata", default=os.path.join(ROOT, "userdata"))
    ap.add_argument("--fallback", action="store_true", help="use the smaller fallback model")
    a = ap.parse_args()
    cfg = load_config()
    llm = LlamaServer(cfg)
    try:
        llm.start(log_path=os.path.join(ROOT, "userdata", "llama-server.log"),
                  model=cfg["server"]["fallback_model"] if a.fallback else None)
        return chat(cfg, llm, a)
    except (LLMError, DefinitionError, FileNotFoundError) as e:
        print(f"Error: {e}")
        return 1
    finally:
        llm.stop()  # only stops a server this process started


def chat(cfg, llm, a):
    sess = load_session(cfg, llm, a.userdata, a.story, a.player)
    log_dir = os.path.join(a.userdata, "logs")
    os.makedirs(log_dir, exist_ok=True)
    log = open(os.path.join(log_dir, f"cli-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "a", encoding="utf-8")
    print(f"Mimir: {sess.story.title} ({sess.story.mode} mode). You are {sess.player.name}. /quit to leave.\n")
    if sess.history:
        for line in sess.history[-1].text.splitlines():
            print(line)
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
            if raw == "/notes":
                for i, n in enumerate(sess.side_notes, 1):
                    print(f"  {i}. {n}")
                for n in sess.once_notes:
                    print(f"  (next reply only) {n}")
                if not sess.side_notes and not sess.once_notes:
                    print("  (no side notes)")
                continue
            if raw.startswith("/length"):
                arg = raw[len("/length"):].strip()
                if arg in ("short", "normal"):
                    sess.length_profile = arg
                print(f"  reply length: {sess.length_profile}")
                continue
            if raw == "/stats":
                print(json.dumps(sess.last_stats, indent=1))
                continue
            if raw.startswith("/present"):
                names = [x.strip() for x in raw[len("/present"):].split(",") if x.strip()]
                ids = [cid for cid, c in sess.chars.items() if c.short_name in names]
                if ids:
                    sess.present = ids
                print("  present:", ", ".join(sess.chars[i].short_name for i in sess.present))
                continue
            events = sess.regenerate() if raw == "/regen" else sess.turn(raw)
            print()
            for ev in events:
                if ev.kind == "line":
                    show(ev.block)
                elif ev.kind == "error":
                    print(ev.text)
                elif ev.kind == "done":
                    log.write(json.dumps({"input": raw, "stats": ev.stats}, ensure_ascii=False) + "\n")
                    log.flush()
    except KeyboardInterrupt:
        pass
    finally:
        log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
