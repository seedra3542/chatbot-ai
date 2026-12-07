"""Phase 4 part A live smoke test of the command line with the real model.

Runs the CLI's own step()/command() code against a TEMPORARY copy of tests/fixtures/userdata (never the real
userdata/), the way `python -m server.chat_cli --userdata DIR --story ... --player ...` does, and checks nothing
crashes: 3 turns, /continue, /regen, /swipe, /pin, /rate, /delete (yes), /trash, /restore, a Ctrl+C stop (a real
SIGINT sent from a timer thread while a reply is written), a request_stop() stop, /note add, /style novel.

  .venv/Scripts/python tests/phase4/partA_smoke.py [--out reports/phase4_data/partA_smoke.txt]

Starts llama-server if it is not running, and stops it afterwards only if this script started it.
"""
import argparse
import contextlib
import io
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
import traceback

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from server import chat_cli  # noqa: E402
from server.engine.config import load_config  # noqa: E402


class Tee(io.TextIOBase):
    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):
        for st in self.streams:
            st.write(s)
            st.flush()
        return len(s)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "reports", "phase4_data", "partA_smoke.txt"))
    a = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="mimir_smoke_")
    ud = os.path.join(tmp, "userdata")
    shutil.copytree(os.path.join(ROOT, "tests", "fixtures", "userdata"), ud)
    os.makedirs(os.path.join(ud, "logs"))
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    out = open(a.out, "w", encoding="utf-8")
    problems = []
    cfg = load_config()
    app = chat_cli.App(cfg, ud)
    answers = []
    app.ask = lambda prompt="": (print(prompt + (answers[0] if answers else "")),
                                 answers.pop(0) if answers else "")[1]
    t_start = time.time()
    with contextlib.redirect_stdout(Tee(sys.__stdout__, out)):
        print(f"Phase 4 part A smoke test, {time.strftime('%Y-%m-%d %H:%M')}. Temporary userdata: {ud}")
        try:
            app.purge_trash()
            app.llm.start(log_path=os.path.join(ud, "llama-server.log"))
            app.start_jobs()
            sess = app.open_session(story_id="sty_jinyun01", player_id="ply_hyun0001")
            print(f"chat {sess.chat_id}; opening:")
            print(sess.history[-1].text if sess.history else "(no opening)")
            log = open(os.path.join(ud, "logs", "smoke.jsonl"), "a", encoding="utf-8")

            def do(raw, yes=None, stop_after=None, ctrl_c_after=None):
                print(f"\n>>> {raw}")
                if yes is not None:
                    answers.append(yes)
                timer = None
                if ctrl_c_after is not None:      # a real Ctrl+C: SIGINT to this process while the reply is written
                    timer = threading.Timer(ctrl_c_after, signal.raise_signal, (signal.SIGINT,))
                elif stop_after is not None:
                    timer = threading.Timer(stop_after, sess.request_stop)
                if timer:
                    timer.start()
                t = time.time()
                try:
                    chat_cli.step(app, sess, raw, log)
                except Exception as e:  # noqa: BLE001 - the point is to see any crash
                    problems.append(f"{raw}: {e!r}")
                    traceback.print_exc(file=sys.stdout)
                finally:
                    if timer:
                        timer.cancel()
                st = sess.last_stats or {}
                print(f"<<< {time.time() - t:.1f}s; first line {st.get('first_line_s', 0) or 0:.2f}s; "
                      f"lines {st.get('lines')}; stopped: {st.get('stopped')}")

            do("*I bow at the edge of the training yard, sword still sheathed.* Teacher. I came as soon as I could.")
            do("*I draw my sword and take the first stance.* Like this?")
            do("What should I fix first? (keep Jinyun strict but not cruel)")
            first = [m for m in sess.store.path(sess.chat_id) if m["role"] == "model"][-1]["id"]
            do("/continue")
            do("/regen")
            do("/swipe prev")
            do("/swipe next")
            do("/history")
            cur = [m for m in sess.store.path(sess.chat_id) if m["role"] == "model"][-1]["id"]
            do(f"/pin {cur}")
            do(f"/rate {cur} up good pacing")
            do("/mem")
            older = [m for m in sess.store.path(sess.chat_id) if m["role"] == "model"][-2]["id"]
            do(f"/delete {older}", yes="no")
            do(f"/delete {older}", yes="yes")
            do("/trash")
            do("/history")
            roots = sess.trash()
            if roots:
                do(f"/restore {roots[0]['trash_root']}")
            else:
                problems.append("nothing in the trash after /delete yes")
            do("/note add Keep the weather cold and grey.")
            do("/notes")
            do("/style novel")
            do("/settings")
            do("*I lunge, aiming low.* Hah!", ctrl_c_after=4.0)
            last = [m for m in sess.store.path(sess.chat_id) if m["role"] == "model"][-1]
            print(f"after Ctrl+C: reply [{last['id']}] status {last['status']}, meta stopped "
                  f"{last['meta'].get('stopped')}, {len(last['raw_text'].splitlines())} line(s) kept")
            if signal.getsignal(signal.SIGINT) is not signal.default_int_handler:
                problems.append("the Ctrl+C handler was not restored")
            do("*I reset my stance.* Again, then.", stop_after=4.0)
            last = [m for m in sess.store.path(sess.chat_id) if m["role"] == "model"][-1]
            print(f"after request_stop: reply [{last['id']}] status {last['status']}, meta stopped "
                  f"{last['meta'].get('stopped')}, {len(last['raw_text'].splitlines())} line(s) kept")
            do("I'm ready.")
            do("/history")
            print(f"\nfirst reply id {first}; trash rows now {len(sess.trash())}; notes {len(sess.notes())}")
        except Exception as e:  # noqa: BLE001
            problems.append(repr(e))
            traceback.print_exc(file=sys.stdout)
        finally:
            if app.runner:
                app.runner.stop()
            app.db.close()
            app.llm.stop()          # only stops a server this script started
            print(f"\nTotal {time.time() - t_start:.0f}s. Problems: {problems or 'none'}")
    out.close()
    shutil.rmtree(tmp, ignore_errors=True)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
