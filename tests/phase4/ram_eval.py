"""Peak RAM of the whole Mimir stack during a long chat (CLAUDE.md target: 10 GB for all Mimir processes; VRAM is
reported separately).

Runs a long story-mode chat (default 160 exchanges, short replies, background extraction and summaries on, the
improvements as configured in config.toml) and samples memory every 0.5 s in a separate thread:
- llama-server (the process this script started, or the one listening on the configured port)
- this Python process (the chat engine, the job runner and the prewarm thread all live in it) and its children
- the total of all of them
For each process: RSS (the working set on Windows) and private bytes (psutil "private" / "vms" on Windows). VRAM
comes from nvidia-smi every 2 s (whole GPU, and llama-server's own use when the driver reports per-process use).
Run nothing else heavy at the same time: other programs do not count toward Mimir's total, but they can push
Mimir's working set out of RAM and make the numbers look smaller than they are.

  .venv/Scripts/python tests/phase4/ram_eval.py [--exchanges 160] [--length short|normal]

Writes reports/phase4_data/ram_eval.json: the top processes on the machine before the run (to show nothing else heavy
ran), peak and mean per process and for the total (MB), the time of the peak, VRAM peak and mean (MB), system RAM
available, per-turn first-line seconds and tokens/s, a growth check (RSS trend over the second half of the run, MB per
100 exchanges) and every sample (time, MB per process). Starts llama-server if it is not
running and stops it afterwards only if this script started it.
"""
import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

import psutil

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
MB = 1024 * 1024


def find_server(llm, port):
    if llm.proc is not None:
        return psutil.Process(llm.proc.pid)
    for c in psutil.net_connections(kind="tcp"):
        if c.laddr and c.laddr.port == port and c.status == psutil.CONN_LISTEN and c.pid:
            return psutil.Process(c.pid)
    raise RuntimeError("cannot find the llama-server process")


def mem(p):
    try:
        info = p.memory_info()
        private = getattr(info, "private", None) or getattr(info, "vms", 0)
        return info.rss / MB, private / MB
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0.0, 0.0


class Sampler(threading.Thread):
    def __init__(self, server, every=0.5):
        super().__init__(daemon=True, name="ram-sampler")
        self.server = server
        self.me = psutil.Process(os.getpid())
        self.every = every
        self.samples = []
        self.vram = []
        self.stop_ev = threading.Event()
        self.turn = 0

    def run(self):
        t0 = time.time()
        last_gpu = 0.0
        while not self.stop_ev.is_set():
            t = time.time() - t0
            srv = mem(self.server)
            py = mem(self.me)
            kids = [mem(k) for k in self._children()]
            kid_rss, kid_priv = sum(k[0] for k in kids), sum(k[1] for k in kids)
            self.samples.append({"t": round(t, 2), "turn": self.turn,
                                 "system_available": psutil.virtual_memory().available / MB,
                                 "server_rss": srv[0], "server_private": srv[1],
                                 "python_rss": py[0], "python_private": py[1],
                                 "children_rss": kid_rss, "children_private": kid_priv,
                                 "total_rss": srv[0] + py[0] + kid_rss, "total_private": srv[1] + py[1] + kid_priv})
            if t - last_gpu >= 2.0:
                last_gpu = t
                v = vram(self.server.pid)
                if v:
                    self.vram.append({"t": round(t, 2), **v})
            self.stop_ev.wait(self.every)

    def _children(self):
        try:
            return [k for k in self.me.children(recursive=True) if k.pid != self.server.pid]
        except psutil.Error:
            return []


def vram(server_pid):
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
        used, total = [float(x) for x in out[0].split(",")]
        res = {"gpu_used_mb": used, "gpu_total_mb": total}
        apps = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
        for line in apps:
            parts = [x.strip() for x in line.split(",")]
            if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) == server_pid and parts[1].isdigit():
                res["server_mb"] = float(parts[1])
        return res
    except Exception:
        return None


def stats(samples, key):
    xs = [s[key] for s in samples]
    if not xs:
        return None
    i = max(range(len(xs)), key=lambda k: xs[k])
    return {"peak_mb": round(xs[i], 1), "mean_mb": round(statistics.mean(xs), 1), "peak_at_s": samples[i]["t"],
            "peak_turn": samples[i]["turn"]}


def top_processes(n=15):
    rows = []
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            rows.append({"pid": p.info["pid"], "name": p.info["name"], "rss_mb": round(p.info["memory_info"].rss / MB)})
        except (psutil.Error, TypeError, AttributeError):
            pass
    rows.sort(key=lambda r: -r["rss_mb"])
    vm = psutil.virtual_memory()
    return {"top": rows[:n], "cpu_percent_2s": psutil.cpu_percent(interval=2),
            "system_total_mb": round(vm.total / MB), "system_available_mb": round(vm.available / MB)}


def trend(samples, key, start_turn):
    """Least-squares slope of the per-exchange mean of `key` from start_turn on, in MB per 100 exchanges."""
    by = {}
    for s in samples:
        if s["turn"] >= start_turn:
            by.setdefault(s["turn"], []).append(s[key])
    xs = sorted(by)
    if len(xs) < 3:
        return None
    ys = [statistics.mean(by[x]) for x in xs]
    mx, my = statistics.mean(xs), statistics.mean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return round(100 * sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den, 1) if den else None


def mark_window_moves(turns):
    """A trim prepared by prewarm_trim does not set stats["trimmed"] in the turn itself, so a turn also counts as a
    trim turn when the cached prefix shrank by more than 1000 tokens against the previous chat request."""
    last = None
    for t in turns:
        c = t.get("cache_n")
        t["window_moved"] = bool(t["trimmed"]) or (c is not None and last is not None and c < last - 1000)
        if c is not None:
            last = c + (t.get("prompt_n") or 0)


def summary(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return {"n": len(xs), "median": round(statistics.median(xs), 2), "mean": round(statistics.mean(xs), 2),
            "p90": round(xs[min(len(xs) - 1, int(0.9 * len(xs)))], 2), "max": round(xs[-1], 2),
            "min": round(xs[0], 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exchanges", type=int, default=160)
    ap.add_argument("--length", choices=("short", "normal"), default="short")
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    before = top_processes()
    print("top processes before the run:", json.dumps(before["top"][:8]), "cpu", before["cpu_percent_2s"], flush=True)
    cfg = load_config()
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, "ram_eval_llama.log"))
    server = find_server(llm, cfg["server"]["port"])
    sampler = Sampler(server)
    sampler.start()
    d = tempfile.mkdtemp()
    shutil.copytree(p3.FIX, os.path.join(d, "u"))
    lib = Library(os.path.join(d, "u"))
    st = lib.story("sty_namgung1")
    chars = {c: lib.character(c) for c in st.character_ids}
    player = lib.player("ply_hyun0001")
    db = Database(os.path.join(d, "mimir.db"))
    store = ChatStore(db)
    runner = JobRunner(store, llm, cfg, lambda cid: {"story": st, "chars": chars, "player": player})
    runner.start()
    res = {"args": vars(args), "model": cfg["server"]["model"], "improvements": cfg.get("improvements"),
           "started_server": started, "processes_before": before}
    turns = []
    t0 = time.time()
    try:
        sess = PersistentSession.create(llm, cfg, st, chars, player, store, runner=runner, rng=random.Random(11))
        sess.length_profile = args.length
        rng = random.Random(13)
        msgs = p3.FILLER + [p[2] for p in p3.PLANTS]
        for ex in range(1, args.exchanges + 1):
            sampler.turn = ex
            st_turn = {}
            tt = time.perf_counter()
            for ev in sess.turn(rng.choice(msgs)):
                if ev.kind == "done":
                    st_turn = ev.stats or {}
            reqs = st_turn.get("requests") or []
            tps = [r.get("predicted_per_second") for r in reqs if r.get("predicted_per_second")]
            turns.append({"turn": ex, "first_line_s": st_turn.get("first_line_s"), "turn_s": round(time.perf_counter() - tt, 2),
                          "tokens": st_turn.get("tokens"), "tok_per_s": round(statistics.mean(tps), 1) if tps else None,
                          "prompt_n": (reqs[0].get("prompt_n") if reqs else None),
                          "cache_n": (reqs[0].get("cache_n") if reqs else None),
                          "trimmed": bool(st_turn.get("trimmed"))})
            runner.wait_idle(300)
            pw = getattr(sess, "_prewarm", None)
            if pw is not None and pw.thread is not None:
                pw.thread.join(120)
            print(f"ex {ex}/{args.exchanges} total RSS now {sampler.samples[-1]['total_rss']:.0f} MB", flush=True)
        res["exchanges_done"] = args.exchanges
    finally:
        try:
            _finish(res, sampler, runner, db, t0, turns, args)
        finally:
            if started:
                llm.stop()
    print(json.dumps({k: res.get(k) for k in ("ram", "vram", "minutes", "system_available_min_mb",
                                               "growth_mb_per_100_exchanges_second_half", "first_line_s",
                                               "first_line_s_trim_turns", "tok_per_s")}, indent=1))


def _finish(res, sampler, runner, db, t0, turns, args):
    if True:
        sampler.stop_ev.set()
        sampler.join(5)
        runner.stop()
        db.close()
        res["minutes"] = round((time.time() - t0) / 60, 1)
        res["ram"] = {k: stats(sampler.samples, k) for k in (
            "total_rss", "total_private", "server_rss", "server_private", "python_rss", "python_private",
            "children_rss", "children_private")}
        res["vram"] = {k: {"peak_mb": max(v[k] for v in sampler.vram if k in v),
                           "mean_mb": round(statistics.mean(v[k] for v in sampler.vram if k in v), 1)}
                       for k in ("gpu_used_mb", "server_mb") if any(k in v for v in sampler.vram)}
        res["system_available_min_mb"] = round(min(x["system_available"] for x in sampler.samples), 1)             if sampler.samples else None
        half = max(1, args.exchanges // 2)
        res["growth_mb_per_100_exchanges_second_half"] = {k: trend(sampler.samples, k, half) for k in (
            "total_rss", "server_rss", "server_private", "python_rss", "python_private")}
        res["first_line_s"] = summary(t["first_line_s"] for t in turns)
        mark_window_moves(turns)
        res["first_line_s_trim_turns"] = summary(t["first_line_s"] for t in turns if t["window_moved"])
        res["tok_per_s"] = summary(t["tok_per_s"] for t in turns)
        res["turns"] = turns
        res["target_mb"] = 10 * 1024
        res["samples"] = sampler.samples
        res["vram_samples"] = sampler.vram
        with open(os.path.join(OUT, "ram_eval.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)


if __name__ == "__main__":
    main()
