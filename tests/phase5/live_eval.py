"""Phase 5 live test: the real Mimir server with the real model (Gemma 4 E4B Q5_K_M from config.toml), driven only
over HTTP, the way the phone and the /test page use it. Uses the GPU.

Never touches the real userdata/ or .env: it runs a throwaway copy of the project made by make_root.py (code, start
and stop scripts, a copy of tests/fixtures/userdata, its own test token in its own .env).

    .venv/Scripts/python tests/phase5/live_eval.py --run main     items 1-7, 9, 10 (about 15 minutes)
    .venv/Scripts/python tests/phase5/live_eval.py --run idle     item 8: idle unload with a 0.5 minute idle time

Results (JSON, may contain reply text; the server logs never do) go to reports/phase5_data/live_<run>.json.
What it measures:
 1. start with scripts/start_mimir.bat: time until the API answers and until /v1/status says ready; stop with
    scripts/stop_mimir.bat: time, every process gone, nothing listening
 2. netstat: the API and llama-server listen on 127.0.0.1 only
 3. a full chat: 10 messages, streamed; first event, first words (first line), tokens/s, format
 4. drop the connection mid-reply and resume with Last-Event-ID; drop and never come back
 5. the same client_message_id twice (also after a dropped POST); two chats sending at the same moment
 6. stop and regenerate (and swipe back)
 7. kill llama-server while idle and while writing a reply: what the client sees, time to ready again
 8. (--run idle) idle unload and reload: reload time and first words after a reload
 9. peak RAM of every Mimir process (working set and private bytes); VRAM of the whole GPU separately
10. GET /test: every fetch path is /v1/, no 18+ or level text; a headless run of the page's own script (node)
"""
import argparse
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time
import urllib.request

import psutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
from client import Client, new_cmid  # noqa: E402
import make_root  # noqa: E402

OUT_DIR = os.path.join(ROOT, "reports", "phase5_data")
MB = 1024 * 1024
API_PORT = 8780
LLAMA_PORT = 8080
_KEY_ROOT = [ROOT]                 # the project copy whose .llama-server.key the running llama-server uses
STORY = "sty_jinyun01"          # character mode: one AI character (Jinyun) plus narration
PERSONA = "ply_hyun0001"
PLAYER_NAME = "Hyun"

MESSAGES = [
    "*I hurry into the yard, breath steaming* Sorry, Master. The well rope froze and I had to break the ice.",
    "*I take the first stance and hold it, arms trembling* How long do I hold this?",
    "*My left foot slips on the frost and I catch myself* ...I'm fine. Again?",
    "I saw a cobaltfinch on the east wall this morning. Is that a good omen?",
    "*I notice him flexing his sword hand* Master, is your hand cold? You keep rubbing it.",
    "*I lower the practice sword* Why did you choose to teach me? I'm the weakest disciple here.",
    "*I attack with the second form, aiming at his shoulder*",
    "Elder Gwak said the Black Cliff ambush was the worst day of the sect. Were you there?",
    "*I set two cups of hot tea on the bench* Drink something warm before we continue. (keep Jinyun strict but not cruel)",
    "*I bow low* Thank you for today, Master. Same time tomorrow?",
]
EXTRA_MESSAGES = [
    "*I pick up the wooden sword again* Show me the third form. Slowly, please.",
    "*I wipe the sweat from my eyes* My grip keeps slipping. What am I doing wrong?",
    "*I glance at the gate as the bell rings* Is that the call for the evening meal already?",
    "*I sit on the cold steps to tie my sandal* Do you ever rest, Master?",
    "*I hold the blade level, the way he showed me* Like this?",
    "*I point at the frozen pond* Did you train out here in winter when you were my age?",
    "*I hand him the practice sword hilt first* Your turn. Show me how it should look.",
    "*I rub my sore shoulder* Tomorrow I will come before dawn. I promise.",
]
# words that only appear in chat text: they must never reach a server log
LOG_PROBES = ["cobaltfinch", "well rope froze", "weakest disciple", "Black Cliff ambush was", "two cups of hot tea",
              "third form. Slowly", "frozen pond", "water bucket"]

DIRECTION_RE = re.compile(r"^\*\*[^*](?:.*[^*])?\*\*$")
SPEECH_RE = re.compile(r"^([A-Z][A-Za-z'\- ]{0,40}): \"(.+)\"$")
NOTE_RE = re.compile(r"^\(.+\)$")


def err_code(d):
    """The error code of an error answer, or None."""
    if isinstance(d, dict) and isinstance(d.get("error"), dict):
        return d["error"].get("code")
    return None


def now():
    return time.perf_counter()


# ---------------------------------------------------------------------- memory and VRAM monitor
class Monitor:
    """Samples every Mimir process (the start script's cmd.exe and everything below it) every 0.5 s, and the whole
    GPU's memory every 2 s."""

    def __init__(self, root_pid_getter):
        self.root_pid_getter = root_pid_getter
        self.samples = []
        self.vram = []
        self.events = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._v = threading.Thread(target=self._vloop, daemon=True)
        self.t0 = now()

    def start(self):
        self._t.start()
        self._v.start()

    def stop(self):
        self._stop.set()
        self._t.join(5)
        self._v.join(10)

    def mark(self, label):
        self.events.append({"t": round(now() - self.t0, 2), "label": label})

    def tree(self):
        pid = self.root_pid_getter()
        if not pid:
            return []
        try:
            p = psutil.Process(pid)
            return [p] + p.children(recursive=True)
        except psutil.Error:
            return []

    def _loop(self):
        while not self._stop.wait(0.5):
            procs = {}
            for p in self.tree():
                try:
                    mi = p.memory_info()
                    name = p.name()
                    key = f"{name}:{p.pid}"
                    procs[key] = {"rss": mi.rss / MB, "private": getattr(mi, "private", mi.vms) / MB}
                except psutil.Error:
                    pass
            if procs:
                self.samples.append({"t": round(now() - self.t0, 2),
                                     "rss": round(sum(v["rss"] for v in procs.values()), 1),
                                     "private": round(sum(v["private"] for v in procs.values()), 1),
                                     "avail_mb": round(psutil.virtual_memory().available / MB),
                                     "procs": {k: {kk: round(vv, 1) for kk, vv in v.items()} for k, v in procs.items()}})

    def _vloop(self):
        while not self._stop.wait(2.0):
            v = vram_used()
            if v is not None:
                self.vram.append({"t": round(now() - self.t0, 2), "mb": v})

    def summary(self):
        out = {}
        if self.samples:
            peak = max(self.samples, key=lambda s: s["rss"])
            peakp = max(self.samples, key=lambda s: s["private"])
            by_name = {}
            for s in self.samples:
                for k, v in s["procs"].items():
                    name = k.split(":")[0]
                    b = by_name.setdefault(name, {"rss_peak_mb": 0, "private_peak_mb": 0})
                    b["rss_peak_mb"] = max(b["rss_peak_mb"], v["rss"])
                    b["private_peak_mb"] = max(b["private_peak_mb"], v["private"])
            out = {"rss_peak_mb": peak["rss"], "rss_peak_at_s": peak["t"], "rss_peak_procs": peak["procs"],
                   "private_peak_mb": peakp["private"], "private_peak_at_s": peakp["t"],
                   "rss_mean_mb": round(statistics.mean(s["rss"] for s in self.samples), 1),
                   "min_available_system_mb": min(s["avail_mb"] for s in self.samples),
                   "per_process_name": by_name, "samples": len(self.samples)}
        if self.vram:
            out["vram_peak_mb"] = max(v["mb"] for v in self.vram)
            out["vram_min_mb"] = min(v["mb"] for v in self.vram)
        return out


def vram_used():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10)
        return int(r.stdout.strip().splitlines()[0])
    except Exception:
        return None


def top_processes(n=8):
    rows = []
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            rows.append((p.info["memory_info"].rss / MB, p.info["name"], p.pid))
        except Exception:
            pass
    rows.sort(reverse=True)
    return [{"name": nm, "pid": pid, "rss_mb": round(r)} for r, nm, pid in rows[:n]]


# ---------------------------------------------------------------------- the stack (start and stop scripts)
class Stack:
    def __init__(self, root, log_path):
        self.root = root
        self.proc = None
        self.log_path = log_path
        self.client = None
        self.token = None
        self.pids_seen = {}

    def start(self, timeout=420):
        """Run scripts/start_mimir.bat like a double-click (no console window; output to a file)."""
        res = {"script": "scripts/start_mimir.bat"}
        log = open(self.log_path, "w", encoding="utf-8")
        t0 = now()
        _KEY_ROOT[0] = self.root
        # llama-server's /metrics is off by default; this measurement run turns it on through llama-server's own
        # environment variable (it still needs Mimir's llama-server key)
        env = {**os.environ, "LLAMA_ARG_ENDPOINT_METRICS": "1"}
        self.proc = subprocess.Popen(["cmd.exe", "/c", os.path.join(self.root, "scripts", "start_mimir.bat")],
                                     cwd=self.root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                     env=env)
        # the API answers /v1/ping before the model is ready
        while now() - t0 < 60:
            if self.proc.poll() is not None:
                raise RuntimeError("the start script ended early; see " + self.log_path)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{API_PORT}/v1/ping", timeout=1) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        res["api_answering_s"] = round(now() - t0, 2)
        self.token = self.read_token()
        self.client = Client(API_PORT, self.token)
        states = []
        while now() - t0 < timeout:
            st, body, _ = self.client.call("GET", "/v1/status")
            s = body.get("state") if isinstance(body, dict) else None
            if not states or states[-1]["state"] != s:
                states.append({"t": round(now() - t0, 2), "state": s, "model": (body or {}).get("model", {}).get("state")})
            if s == "ready":
                break
            time.sleep(0.2)
        res["ready_s"] = round(now() - t0, 2)
        res["states"] = states
        st, body, _ = self.client.call("GET", "/v1/status")
        res["status_at_ready"] = body
        self.remember_pids()
        return res

    def read_token(self):
        py = os.path.join(self.root, ".venv", "Scripts", "python.exe")
        r = subprocess.run([py, "-m", "server.api.admin", "token", "--show"], cwd=self.root, capture_output=True,
                           text=True, timeout=60)
        tok = r.stdout.strip().splitlines()[-1].strip()
        if len(tok) < 32:
            raise RuntimeError("no token from admin --show: " + r.stdout[-200:])
        return tok

    def tree(self):
        if self.proc is None:
            return []
        try:
            p = psutil.Process(self.proc.pid)
            return [p] + p.children(recursive=True)
        except psutil.Error:
            return []

    def remember_pids(self):
        for p in self.tree():
            try:
                self.pids_seen[p.pid] = p.name()
            except psutil.Error:
                pass

    def llama_pid(self):
        for p in self.tree():
            try:
                if p.name().lower().startswith("llama-server"):
                    return p.pid
            except psutil.Error:
                pass
        return None

    def stop(self):
        self.remember_pids()
        res = {"script": "scripts/stop_mimir.bat"}
        t0 = now()
        r = subprocess.run(["cmd.exe", "/c", os.path.join(self.root, "scripts", "stop_mimir.bat")], cwd=self.root,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        res["stop_script_s"] = round(now() - t0, 2)
        res["stop_script_exit"] = r.returncode
        res["stop_script_output"] = r.stdout.strip()
        try:
            res["start_script_exit"] = self.proc.wait(60)
        except subprocess.TimeoutExpired:
            res["start_script_exit"] = None
        res["all_exited_s"] = round(now() - t0, 2)
        time.sleep(1.0)
        alive = []
        for pid, name in self.pids_seen.items():
            if psutil.pid_exists(pid):
                try:
                    if psutil.Process(pid).name() == name:
                        alive.append({"pid": pid, "name": name})
                except psutil.Error:
                    pass
        res["processes_seen"] = sorted(set(self.pids_seen.values()))
        res["still_running"] = alive
        res["listening_after"] = listening([API_PORT, LLAMA_PORT])
        return res


def listening(ports):
    """Every LISTENING socket on these ports (IPv4 and IPv6), from netstat, with the owning process name."""
    rows = []
    for proto in ("TCP", "TCPv6"):
        out = subprocess.run(["netstat", "-ano", "-p", proto], capture_output=True, text=True).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[3] == "LISTENING":
                local = parts[1]
                port = int(local.rsplit(":", 1)[1])
                if port in ports:
                    pid = int(parts[4])
                    try:
                        name = psutil.Process(pid).name()
                    except psutil.Error:
                        name = "?"
                    rows.append({"proto": proto, "local": local, "pid": pid, "name": name, "line": line.strip()})
    return rows


# ---------------------------------------------------------------------- llama-server helpers (read only)
def llama_headers():
    """llama-server needs Mimir's key for everything but /health (server/engine/llm.py)."""
    from server.engine.llm import DEFAULT_KEY_FILE, read_key
    key = read_key(os.path.join(_KEY_ROOT[0], DEFAULT_KEY_FILE))
    return {"Authorization": f"Bearer {key}"} if key else {}


def llama_metrics():
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{LLAMA_PORT}/metrics", headers=llama_headers())
        with urllib.request.urlopen(req, timeout=3) as r:
            text = r.read().decode()
    except Exception:
        return {}
    out = {}
    for line in text.splitlines():
        if line.startswith("llamacpp:"):
            k, _, v = line.partition(" ")
            try:
                out[k[len("llamacpp:"):]] = float(v)
            except ValueError:
                pass
    return out


def wait_llama_idle(max_s=90):
    """Wait until llama-server is doing nothing (background memory jobs done), like a person typing their next
    message. Returns seconds waited."""
    t0 = now()
    quiet = 0
    while now() - t0 < max_s:
        m = llama_metrics()
        if m.get("requests_processing", 1) == 0 and m.get("requests_deferred", 0) == 0:
            quiet += 1
            if quiet >= 4:
                break
        else:
            quiet = 0
        time.sleep(0.5)
    return round(now() - t0, 1)


def count_tokens(text):
    body = json.dumps({"content": text, "add_special": False}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{LLAMA_PORT}/tokenize", data=body,
                                 headers={"Content-Type": "application/json", **llama_headers()})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return len(json.loads(r.read())["tokens"])
    except Exception:
        return None


# ---------------------------------------------------------------------- format checks
def check_format(text, blocks):
    lines = [ln for ln in text.split("\n") if ln.strip()]
    bad = []
    player_lines = []
    kinds = {"direction": 0, "speech": 0, "note": 0}
    for ln in lines:
        m = SPEECH_RE.match(ln)
        if DIRECTION_RE.match(ln):
            kinds["direction"] += 1
        elif m:
            kinds["speech"] += 1
            if m.group(1).strip() in (PLAYER_NAME, "You"):
                player_lines.append(ln)
        elif NOTE_RE.match(ln):
            kinds["note"] += 1
        else:
            bad.append(ln)
    block_bad = [b for b in blocks if b.get("type") not in ("direction", "speech", "note") or not b.get("text")
                 or (b.get("type") == "speech" and not b.get("name"))]
    return {"lines": len(lines), "kinds": kinds, "bad_lines": bad, "bad_blocks": len(block_bad),
            "player_speech": player_lines, "blocks": len(blocks), "blocks_match_lines": len(blocks) == len(lines)}


# ---------------------------------------------------------------------- one streamed request
def timed_send(c, chat_id, text, path=None, body=None, label=None):
    """POST a reply action and read its stream to the end. Times are seconds from just before the POST."""
    cmid = new_cmid()
    path = path or f"/v1/chats/{chat_id}/messages"
    body = body if body is not None else {"text": text, "client_message_id": cmid}
    m0 = llama_metrics()
    t0 = now()
    st, data, _ = c.call("POST", path, body)
    t_post = now() - t0
    if st not in (200, 202):
        return {"label": label, "http": st, "error": data, "ok": False}
    stream = data["stream"]
    reader = c.events(stream["stream_id"])
    evs = reader.read_all()
    reader.close()
    m1 = llama_metrics()
    r = summarize_events(evs, t0)
    r.update({"label": label, "http": st, "post_s": round(t_post, 3), "stream_id": stream["stream_id"],
              "position_at_post": stream.get("position"), "status_at_post": stream.get("status"),
              "retry_ms": reader.retry})
    pt = m1.get("tokens_predicted_total", 0) - m0.get("tokens_predicted_total", 0)
    ps = m1.get("tokens_predicted_seconds_total", 0) - m0.get("tokens_predicted_seconds_total", 0)
    r["llama_tokens_predicted"] = pt
    r["llama_tok_per_s"] = round(pt / ps, 1) if ps > 0 else None
    return r


def summarize_events(evs, t0):
    names = [e.name for e in evs]
    first = evs[0] if evs else None
    started = next((e for e in evs if e.name == "started"), None)
    first_line = next((e for e in evs if e.name == "line"), None)
    done = next((e for e in evs if e.name == "done"), None)
    ids = [e.id for e in evs]
    return {
        "events": len(evs), "event_names": names,
        "ids_ok": ids == list(range(1, len(ids) + 1)),
        "stream_id_on_every_event": all("stream_id" in e.data for e in evs),
        "first_event_s": round(first.at - t0, 3) if first else None,
        "started_s": round(started.at - t0, 3) if started else None,
        "first_words_s": round(first_line.at - t0, 3) if first_line else None,
        "done_s": round(done.at - t0, 3) if done else None,
        "done": done.data if done else None,
        "lines": [e.data["block"] for e in evs if e.name == "line"],
        "line_times": [round(e.at - t0, 3) for e in evs if e.name == "line"],
        "notices": [e.data.get("message") for e in evs if e.name == "notice"],
        "loading": [e.data for e in evs if e.name == "loading"],
        "queued": [e.data.get("position") for e in evs if e.name == "queued"],
    }


def block_line(b):
    if b["type"] == "speech":
        return f'{b["name"]}: "{b["text"]}"'
    if b["type"] == "direction":
        return f'**{b["text"]}**'
    return f'({b["text"]})'


def get_message(c, chat_id, mid):
    st, d, _ = c.call("GET", f"/v1/chats/{chat_id}/messages/{mid}")
    return d.get("message") if st == 200 else {"http": st, "error": d}


def history(c, chat_id):
    st, d, _ = c.call("GET", f"/v1/chats/{chat_id}/messages?limit=100")
    return d


def new_chat(c, title):
    cmid = new_cmid()
    st, d, _ = c.call("POST", "/v1/chats", {"story_id": STORY, "persona_id": PERSONA, "title": title,
                                            "client_message_id": cmid})
    assert st == 201, (st, d)
    st2, d2, _ = c.call("POST", "/v1/chats", {"story_id": STORY, "persona_id": PERSONA, "title": title,
                                              "client_message_id": cmid})
    return d["chat"], {"first": st, "repeat": st2, "same_chat": (d2 or {}).get("chat", {}).get("id") == d["chat"]["id"]}


# ---------------------------------------------------------------------- the parts
def part_chat(c, results):
    chat, rep = new_chat(c, "Live test chat")
    results["chat_create"] = {"chat_id": chat["id"], "client_message_id_repeat": rep}
    turns = []
    for i, text in enumerate(MESSAGES):
        waited = wait_llama_idle()
        r = timed_send(c, chat["id"], text, label=f"turn {i + 1}")
        msg = get_message(c, chat["id"], r["done"]["reply_message_id"]) if r.get("done") else {}
        fmt = check_format(msg.get("text", ""), msg.get("blocks", []))
        toks = count_tokens(msg.get("text", "")) if msg.get("text") else None
        streamed = [block_line(b) for b in r["lines"]]
        gen_s = (r["done_s"] - r["started_s"]) if r.get("done_s") and r.get("started_s") else None
        after_first = (r["done_s"] - r["first_words_s"]) if r.get("done_s") and r.get("first_words_s") else None
        first_tok = count_tokens(streamed[0] + "\n") if streamed else 0
        turns.append({
            "turn": i + 1, "player": text, "waited_for_jobs_s": waited,
            **{k: r.get(k) for k in ("http", "post_s", "first_event_s", "started_s", "first_words_s", "done_s",
                                      "ids_ok", "stream_id_on_every_event", "llama_tok_per_s", "retry_ms")},
            "status": (r.get("done") or {}).get("status"), "saved_status": msg.get("status"),
            "streamed_equals_saved": streamed == [ln for ln in msg.get("text", "").split("\n") if ln.strip()],
            "format": fmt, "reply_tokens": toks,
            "tok_per_s_wall": round(toks / gen_s, 1) if toks and gen_s else None,
            "tok_per_s_after_first_line": round((toks - first_tok) / after_first, 1) if toks and after_first else None,
            "reply": msg.get("text"),
        })
        print(f"turn {i + 1}: first words {r.get('first_words_s')} s, {fmt['lines']} lines, "
              f"{turns[-1]['tok_per_s_wall']} tok/s, bad {len(fmt['bad_lines'])}", flush=True)
    fw = [t["first_words_s"] for t in turns if t["first_words_s"] is not None]
    tps = [t["tok_per_s_wall"] for t in turns if t["tok_per_s_wall"]]
    tps2 = [t["llama_tok_per_s"] for t in turns if t["llama_tok_per_s"]]
    total_lines = sum(t["format"]["lines"] for t in turns)
    bad = sum(len(t["format"]["bad_lines"]) for t in turns)
    results["chat"] = {
        "chat_id": chat["id"], "turns": turns,
        "summary": {
            "first_event_s_median": statistics.median(t["first_event_s"] for t in turns),
            "first_words_s_median": statistics.median(fw), "first_words_s_max": max(fw),
            "first_words_over_3s": sum(1 for x in fw if x >= 3.0),
            "tok_per_s_wall_median": statistics.median(tps) if tps else None,
            "llama_gen_tok_per_s_median": statistics.median(tps2) if tps2 else None,
            "lines_total": total_lines, "bad_lines": bad,
            "format_correct_pct": round(100 * (total_lines - bad) / total_lines, 2) if total_lines else None,
            "lines_per_reply": [t["format"]["lines"] for t in turns],
            "player_speech_lines": sum(len(t["format"]["player_speech"]) for t in turns),
            "all_done": all(t["status"] == "done" for t in turns),
            "all_saved_complete": all(t["saved_status"] == "complete" for t in turns),
            "streamed_equals_saved": all(t["streamed_equals_saved"] for t in turns),
            "ids_ok": all(t["ids_ok"] for t in turns),
        }}
    return chat["id"]


def part_disconnect(c, chat_id, results):
    out = {}
    # 4a. drop after two lines, wait, resume with Last-Event-ID
    wait_llama_idle()
    st, d, _ = c.call("POST", f"/v1/chats/{chat_id}/messages", {"text": EXTRA_MESSAGES[0], "client_message_id": new_cmid()})
    sid = d["stream"]["stream_id"]
    rd = c.events(sid)
    first_part = rd.read_until(lambda e: e.name == "line" and e.data["index"] >= 1)
    last_id = first_part[-1].id
    rd.drop()
    t_drop = now()
    time.sleep(5.0)
    rd2 = c.events(sid, last_event_id=last_id)
    second_part = rd2.read_all()
    rd2.close()
    rd3 = c.events(sid, after=last_id)            # the same with ?after=
    after_part = rd3.read_all()
    rd3.close()
    full = c.events(sid)                          # a full replay from the start
    replay = full.read_all()
    full.close()
    ids = [e.id for e in first_part] + [e.id for e in second_part]
    lines = [block_line(e.data["block"]) for e in first_part + second_part if e.name == "line"]
    done = second_part[-1].data if second_part and second_part[-1].name == "done" else None
    msg = get_message(c, chat_id, done["reply_message_id"]) if done else {}
    saved = [ln for ln in msg.get("text", "").split("\n") if ln.strip()]
    out["resume_last_event_id"] = {
        "dropped_after_event_id": last_id, "lines_before_drop": sum(1 for e in first_part if e.name == "line"),
        "reconnect_after_s": 5.0, "events_after_resume": len(second_part),
        "first_id_after_resume": second_part[0].id if second_part else None,
        "ids_continuous_no_repeat": ids == list(range(1, len(ids) + 1)),
        "done_status": done and done["status"],
        "received_lines_equal_saved": lines == saved, "saved_status": msg.get("status"),
        "lines": len(lines),
        "after_query_same_as_header": [e.id for e in after_part] == [e.id for e in second_part],
        "full_replay_ids": [e.id for e in replay] == list(range(1, len(replay) + 1)) and len(replay) == len(ids),
    }
    # 4b. drop after one line and never come back
    wait_llama_idle()
    st, d, _ = c.call("POST", f"/v1/chats/{chat_id}/messages", {"text": EXTRA_MESSAGES[1], "client_message_id": new_cmid()})
    sid = d["stream"]["stream_id"]
    rd = c.events(sid)
    got = rd.read_until(lambda e: e.name == "line")
    rd.drop()
    t0 = now()
    info = None
    while now() - t0 < 300:
        st, info, _ = c.call("GET", f"/v1/streams/{sid}")
        if info["stream"]["status"] not in ("queued", "running"):
            break
        time.sleep(0.5)
    s = info["stream"]
    msg = get_message(c, chat_id, s["reply_message_id"]) if s.get("reply_message_id") else {}
    hist = history(c, chat_id)
    out["drop_never_return"] = {
        "lines_seen_before_drop": sum(1 for e in got if e.name == "line"),
        "stream_status": s["status"], "finished_s_after_drop": round(now() - t0, 1),
        "saved_status": msg.get("status"), "saved_lines": len([ln for ln in msg.get("text", "").split("\n") if ln.strip()]),
        "is_active_leaf": hist.get("active_message_id") == s.get("reply_message_id"),
    }
    results["disconnect"] = out


def raw_post_and_drop(port, token, path, body):
    """Send a POST and close the socket without reading the answer (a phone losing signal right after Send)."""
    payload = json.dumps(body).encode()
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    req = (f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {token}\r\n"
           f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n").encode() + payload
    s.sendall(req)
    s.close()


def part_duplicates_and_queue(c, chat_id, results, token):
    out = {}
    wait_llama_idle()
    before = len(history(c, chat_id)["items"])
    # 5a. the same client_message_id twice
    cmid = new_cmid()
    body = {"text": EXTRA_MESSAGES[2], "client_message_id": cmid}
    st1, d1, _ = c.call("POST", f"/v1/chats/{chat_id}/messages", body)
    st2, d2, _ = c.call("POST", f"/v1/chats/{chat_id}/messages", body)
    st3, d3, _ = c.call("POST", f"/v1/chats/{chat_id}/messages", {"text": "something else", "client_message_id": cmid})
    sid = d1["stream"]["stream_id"]
    evs = c.events(sid).read_all()
    after = history(c, chat_id)
    items = after["items"]
    out["same_id_twice"] = {
        "first_http": st1, "second_http": st2, "second_duplicate": d2["stream"]["duplicate"],
        "same_stream": d2["stream"]["stream_id"] == sid,
        "different_body_same_id": {"http": st3, "code": err_code(d3)},
        "messages_added": len(items) - before,
        "user_messages_with_text": sum(1 for m in items if m["role"] == "user" and m["text"] == EXTRA_MESSAGES[2]),
        "done": evs[-1].data["status"] if evs else None,
    }
    # 5b. a POST whose answer never arrived, sent again with the same id
    wait_llama_idle()
    cmid = new_cmid()
    body = {"text": EXTRA_MESSAGES[3], "client_message_id": cmid}
    raw_post_and_drop(API_PORT, token, f"/v1/chats/{chat_id}/messages", body)
    time.sleep(0.5)
    st, d, _ = c.call("POST", f"/v1/chats/{chat_id}/messages", body)
    evs = c.events(d["stream"]["stream_id"]).read_all()
    items = history(c, chat_id)["items"]
    out["resend_after_lost_answer"] = {
        "http": st, "duplicate": d["stream"]["duplicate"], "done": evs[-1].data["status"] if evs else None,
        "user_messages_with_text": sum(1 for m in items if m["role"] == "user" and m["text"] == EXTRA_MESSAGES[3]),
    }
    # 5c. two chats send at the same moment
    wait_llama_idle()
    chat2, _ = new_chat(c, "Live test chat 2")
    barrier = threading.Barrier(2)
    posts = {}

    def send(key, cid, text):
        barrier.wait()
        t = now()
        st, d, _ = c.call("POST", f"/v1/chats/{cid}/messages", {"text": text, "client_message_id": new_cmid()})
        posts[key] = {"http": st, "stream": d.get("stream"), "t": t, "answered": now()}

    th = [threading.Thread(target=send, args=("A", chat_id, EXTRA_MESSAGES[4])),
          threading.Thread(target=send, args=("B", chat2["id"], EXTRA_MESSAGES[5]))]
    for t in th:
        t.start()
    for t in th:
        t.join()
    time.sleep(0.3)
    _, q, _ = c.call("GET", "/v1/queue")
    _, status, _ = c.call("GET", "/v1/status")
    st_busy, busy, _ = c.call("POST", f"/v1/chats/{chat_id}/messages", {"text": "and again", "client_message_id": new_cmid()})
    readers = {}
    evs = {}

    def read(key):
        rd = c.events(posts[key]["stream"]["stream_id"])
        evs[key] = rd.read_all()

    th = [threading.Thread(target=read, args=(k,)) for k in ("A", "B")]
    for t in th:
        t.start()
    for t in th:
        t.join()
    info = {}
    for k in ("A", "B"):
        e = evs[k]
        started = next(x.at for x in e if x.name == "started")
        done = next(x.at for x in e if x.name == "done")
        info[k] = {"http": posts[k]["http"], "position_at_post": posts[k]["stream"]["position"],
                   "status_at_post": posts[k]["stream"]["status"], "queued_events": [x.data["position"] for x in e if x.name == "queued"],
                   "started": started, "done": done, "status": e[-1].data["status"],
                   "lines": sum(1 for x in e if x.name == "line")}
    first, second = sorted(("A", "B"), key=lambda k: info[k]["started"])
    out["two_at_once"] = {
        "A": {k: v for k, v in info["A"].items() if k not in ("started", "done")},
        "B": {k: v for k, v in info["B"].items() if k not in ("started", "done")},
        "ran_first": first, "queued_one_was_second": info[second]["position_at_post"] == 1 or bool(info[second]["queued_events"]),
        "no_overlap": info[second]["started"] >= info[first]["done"] - 0.05,
        "gap_s": round(info[second]["started"] - info[first]["done"], 3),
        "queue_during": {"running": bool(q.get("running")), "waiting": len(q.get("waiting", []))},
        "status_during": status.get("state"),
        "same_chat_while_busy": {"http": st_busy, "code": err_code(busy)},
        "both_done": info["A"]["status"] == "done" and info["B"]["status"] == "done",
    }
    # order inside each chat: my message, then its reply
    for key, cid in (("A", chat_id), ("B", chat2["id"])):
        items = history(c, cid)["items"]
        out["two_at_once"][key]["last_two_roles"] = [m["role"] for m in items[-2:]]
    results["duplicates_queue"] = out
    return chat2["id"]


def part_stop_regen(c, chat_id, results, chat2_id=None):
    out = {}
    wait_llama_idle()
    st, d, _ = c.call("POST", f"/v1/chats/{chat_id}/messages", {"text": EXTRA_MESSAGES[6], "client_message_id": new_cmid()})
    sid = d["stream"]["stream_id"]
    rd = c.events(sid)
    evs = rd.read_until(lambda e: e.name == "line" and e.data["index"] >= 1)
    t0 = now()
    st_stop, sd, _ = c.call("POST", f"/v1/chats/{chat_id}/stop")
    evs += rd.read_all()
    rd.close()
    done = evs[-1].data
    msg = get_message(c, chat_id, done["reply_message_id"]) if done.get("reply_message_id") else {}
    shown = [block_line(e.data["block"]) for e in evs if e.name == "line"]
    saved = [ln for ln in msg.get("text", "").split("\n") if ln.strip()]
    out["stop"] = {"http": st_stop, "done_status": done["status"], "stop_to_done_s": round(evs[-1].at - t0, 2),
                   "lines_before_stop": 2, "lines_shown": len(shown), "lines_saved": len(saved),
                   "shown_equals_saved": shown == saved, "flags": msg.get("flags"), "saved_status": msg.get("status")}
    # regenerate the stopped reply
    wait_llama_idle()
    r = timed_send(c, chat_id, None, path=f"/v1/chats/{chat_id}/regenerate", body={"client_message_id": new_cmid()},
                   label="regenerate")
    new_id = r["done"]["reply_message_id"]
    msg2 = get_message(c, chat_id, new_id)
    st_sw, sw, _ = c.call("POST", f"/v1/chats/{chat_id}/swipe", {"direction": "prev"})
    st_sw2, sw2, _ = c.call("POST", f"/v1/chats/{chat_id}/swipe", {"direction": "next"})
    out["regenerate"] = {"status": r["done"]["status"], "first_words_s": r["first_words_s"], "done_s": r["done_s"],
                         "new_reply_id": new_id, "old_reply_id": done["reply_message_id"],
                         "versions": msg2.get("versions"), "format": check_format(msg2.get("text", ""), msg2.get("blocks", [])),
                         "swipe_prev": {"http": st_sw, "index": sw.get("index"), "count": sw.get("count"),
                                        "message_id": sw.get("message_id")},
                         "swipe_next": {"http": st_sw2, "index": sw2.get("index"), "message_id": sw2.get("message_id")}}
    # stopping a queued reply: chat 2 writes, chat 1 waits behind it and is stopped while waiting
    if chat2_id is not None:
        wait_llama_idle()
        st2, d2, _ = c.call("POST", f"/v1/chats/{chat2_id}/messages",
                            {"text": EXTRA_MESSAGES[7], "client_message_id": new_cmid()})
        st1, d1, _ = c.call("POST", f"/v1/chats/{chat_id}/messages",
                            {"text": "*I wait for my turn by the wall*", "client_message_id": new_cmid()})
        st_q, dq, _ = c.call("POST", f"/v1/chats/{chat_id}/stop")
        e1 = c.events(d1["stream"]["stream_id"]).read_all()
        e2 = c.events(d2["stream"]["stream_id"]).read_all()
        hist = history(c, chat_id)
        out["stop_queued"] = {"queued_position_at_post": d1["stream"]["position"], "stop_http": st_q,
                              "queued_done_status": e1[-1].data["status"] if e1 else None,
                              "queued_started": any(e.name == "started" for e in e1),
                              "other_chat_done": e2[-1].data["status"] if e2 else None,
                              "last_role_in_chat": hist["items"][-1]["role"],
                              "dangling_user_message_id": c.call("GET", f"/v1/chats/{chat_id}")[1]["chat"].get("dangling_user_message_id")}
    results["stop_regen"] = out


def part_kill(stack, c, chat_id, results, mon):
    out = {}
    # 7a. kill llama-server while idle
    wait_llama_idle()
    pid = stack.llama_pid()
    mon.mark("kill llama-server (idle)")
    t0 = now()
    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    seen = []
    while now() - t0 < 300:
        _, s, _ = c.call("GET", "/v1/status")
        key = (s["state"], s["model"]["state"], s["model"]["restarts"])
        if not seen or seen[-1]["key"] != list(key):
            seen.append({"t": round(now() - t0, 2), "key": list(key), "error": s.get("error")})
        if s["state"] == "ready" and s["model"]["restarts"] >= 1 and stack.llama_pid() not in (None, pid):
            break
        time.sleep(0.2)
    stack.remember_pids()
    out["idle_kill"] = {"killed_pid": pid, "new_pid": stack.llama_pid(), "ready_again_s": round(now() - t0, 2),
                        "status_seen": seen}
    r = timed_send(c, chat_id, EXTRA_MESSAGES[7], label="after idle kill")
    out["idle_kill"]["next_message"] = {"status": r["done"]["status"], "first_words_s": r["first_words_s"],
                                        "done_s": r["done_s"]}
    # 7b. kill llama-server while a reply is being written
    wait_llama_idle()
    st, d, _ = c.call("POST", f"/v1/chats/{chat_id}/messages",
                      {"text": "*I raise my sword for one last try* Watch this one, Master.", "client_message_id": new_cmid()})
    sid = d["stream"]["stream_id"]
    rd = c.events(sid)
    evs = rd.read_until(lambda e: e.name == "line" and e.data["index"] >= 1)
    pid = stack.llama_pid()
    mon.mark("kill llama-server (mid-reply)")
    t0 = now()
    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    more = rd.read_all()
    rd.close()
    t_done = now() - t0
    seen = []
    while now() - t0 < 300:
        _, s, _ = c.call("GET", "/v1/status")
        key = (s["state"], s["model"]["state"], s["model"]["restarts"])
        if not seen or seen[-1]["key"] != list(key):
            seen.append({"t": round(now() - t0, 2), "key": list(key), "error": s.get("error")})
        if s["state"] == "ready" and stack.llama_pid() not in (None, pid):
            break
        time.sleep(0.2)
    stack.remember_pids()
    done = more[-1].data if more and more[-1].name == "done" else None
    msg = get_message(c, chat_id, done["reply_message_id"]) if done and done.get("reply_message_id") else {}
    _, chat, _ = c.call("GET", f"/v1/chats/{chat_id}")
    out["mid_reply_kill"] = {
        "lines_before_kill": sum(1 for e in evs if e.name == "line"),
        "events_after_kill": [{"name": e.name, "data": e.data if e.name != "line" else "(line)"} for e in more],
        "done_after_s": round(t_done, 2), "ready_again_s": round(now() - t0, 2), "status_seen": seen,
        "saved_status": msg.get("status"), "saved_lines": len([ln for ln in msg.get("text", "").split("\n") if ln.strip()]),
        "dangling_user_message_id": chat["chat"].get("dangling_user_message_id"),
    }
    # recover: regenerate the broken reply (what the phone's Regenerate button does)
    r = timed_send(c, chat_id, None, path=f"/v1/chats/{chat_id}/regenerate", body={"client_message_id": new_cmid()},
                   label="regenerate after crash")
    out["mid_reply_kill"]["regenerate_after"] = {"status": r["done"]["status"] if r.get("done") else r,
                                                 "first_words_s": r.get("first_words_s"), "done_s": r.get("done_s")}
    results["kill"] = out


def part_test_page(c, results, page_copy):
    out = {}
    st, body, hdr = c.call("GET", "/test", auth=False)
    html = body.decode("utf-8") if isinstance(body, bytes) else str(body)
    with open(page_copy, "w", encoding="utf-8") as f:
        f.write(html)
    st2, _, _ = c.call("GET", "/test/", auth=False)
    script = re.search(r"<script>([\s\S]*?)</script>", html).group(1)
    paths = sorted(set(re.findall(r"[\"'](/[^\"' ]*)[\"']", script)))
    fetch_calls = re.findall(r"fetch\(([^,)]+)", script)
    forbidden = {}
    for word in ("adult", "18+", "level", "explicit", "mature", "nsfw", "content_level", "adult_confirmed"):
        hits = [m.start() for m in re.finditer(re.escape(word), html, flags=re.I)]
        if hits:
            forbidden[word] = [html[max(0, h - 40):h + 40].replace("\n", " ") for h in hits]
    out["static"] = {
        "http": st, "http_slash": st2, "content_type": hdr.get("Content-Type"),
        "csp": hdr.get("Content-Security-Policy"), "bytes": len(html),
        "temporary_marked": "TEMPORARY" in html,
        "string_paths": paths, "all_paths_v1": all(p.startswith("/v1/") for p in paths),
        "fetch_calls": fetch_calls, "inner_html": "innerHTML" in script, "event_source": "EventSource(" in script,
        "outside_urls": re.findall(r"https?://[^\s\"'<>]+", html),
        "forbidden_words": forbidden,
    }
    # headless run of the page's script with node
    node = shutil.which("node")
    if node:
        env = dict(os.environ, MIMIR_TEST_TOKEN=c.token)
        res_path = os.path.join(OUT_DIR, "page_check.json")
        r = subprocess.run([node, os.path.join(HERE, "page_check.mjs"), "--port", str(API_PORT), "--html", page_copy,
                            "--out", res_path], env=env, capture_output=True, text=True, timeout=600)
        try:
            with open(res_path, encoding="utf-8") as f:
                out["headless"] = json.load(f)
        except Exception:
            out["headless"] = {"error": r.stdout[-2000:] + r.stderr[-2000:]}
    else:
        out["headless"] = "node not found"
    results["test_page"] = out


def part_host_and_auth(c, results):
    out = {}
    for host in ("127.0.0.1:8780", "localhost:8780", "mypc.tail1234.ts.net", "evil.example.com", "mypc"):
        st, d, _ = c.call("GET", "/v1/status", headers={"Host": host})
        out[host] = {"http": st, "code": err_code(d)}
    st, d, _ = c.call("GET", "/v1/status", auth=False)
    out["no_token"] = st
    st, d, _ = c.call("GET", "/v1/settings")
    out["settings_keys"] = sorted((d or {}).get("settings", {}).keys())
    out["settings_has_adult"] = "adult" in json.dumps(d).lower()
    st, d, _ = c.call("PATCH", "/v1/settings", {"adult_confirmed": True})
    out["patch_adult"] = {"http": st, "code": err_code(d)}
    results["host_auth"] = out


def scan_logs(userdata, results, key="log_scan"):
    found = {}
    files = []
    for dirpath, _, names in os.walk(os.path.join(userdata, "logs")):
        for n in names:
            p = os.path.join(dirpath, n)
            files.append(os.path.relpath(p, userdata))
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    text = f.read().lower()
            except OSError:
                continue
            for probe in LOG_PROBES:
                if probe.lower() in text:
                    found.setdefault(os.path.relpath(p, userdata), []).append(probe)
    results[key] = {"files": sorted(files), "chat_text_found": found}


def backups_check(userdata):
    d = os.path.join(userdata, "backups")
    out = []
    if os.path.isdir(d):
        for n in sorted(os.listdir(d)):
            out.append({"name": n, "files": sorted(os.listdir(os.path.join(d, n)))})
    return out


# ---------------------------------------------------------------------- runs
def run_main(test_root, results):
    make_root.build(test_root, idle_minutes=None, keep_venv=True)
    userdata = os.path.join(test_root, "userdata")
    stack = Stack(test_root, os.path.join(OUT_DIR, "start_main.log"))
    mon = Monitor(lambda: stack.proc.pid if stack.proc else None)
    results["before"] = {"vram_mb": vram_used(), "top_processes": top_processes(),
                         "listening_before": listening([API_PORT, LLAMA_PORT])}
    mon.start()
    try:
        results["start"] = stack.start()
        mon.mark("ready")
        results["after_ready_vram_mb"] = vram_used()
        print("ready in", results["start"]["ready_s"], "s", flush=True)
        results["netstat"] = listening([API_PORT, LLAMA_PORT])
        c = stack.client
        part_host_and_auth(c, results)
        part_test_page(c, results, os.path.join(OUT_DIR, "test_page_served.html"))
        print("test page done", flush=True)
        chat_id = part_chat(c, results)
        save(results, "main")
        part_disconnect(c, chat_id, results)
        print("disconnect done", flush=True)
        chat2 = part_duplicates_and_queue(c, chat_id, results, stack.token)
        print("queue done", flush=True)
        part_stop_regen(c, chat_id, results, chat2)
        print("stop/regen done", flush=True)
        save(results, "main")
        part_kill(stack, c, chat_id, results, mon)
        print("kill done", flush=True)
        results["netstat_end"] = listening([API_PORT, LLAMA_PORT])
    finally:
        mon.mark("stopping")
        try:
            results["stop"] = stack.stop()
        except Exception as e:
            results["stop"] = {"error": repr(e)}
        mon.stop()
        results["memory"] = mon.summary()
        results["memory"]["marks"] = mon.events
        results["memory"]["vram_baseline_before_start_mb"] = results["before"]["vram_mb"]
        scan_logs(userdata, results)
        results["backups"] = backups_check(userdata)
        with open(os.path.join(OUT_DIR, "start_main.log"), encoding="utf-8", errors="replace") as f:
            results["start_script_output"] = f.read()
        save(results, "main")


def run_idle(test_root, results, cycles=3, idle_minutes=0.5):
    make_root.build(test_root, idle_minutes=idle_minutes, keep_venv=True)
    userdata = os.path.join(test_root, "userdata")
    stack = Stack(test_root, os.path.join(OUT_DIR, "start_idle.log"))
    mon = Monitor(lambda: stack.proc.pid if stack.proc else None)
    results["before"] = {"vram_mb": vram_used(), "top_processes": top_processes()}
    mon.start()
    try:
        results["start"] = stack.start()
        c = stack.client
        chat, _ = new_chat(c, "Idle test chat")
        r = timed_send(c, chat["id"], MESSAGES[0], label="warm")
        results["warm_turn"] = {k: r.get(k) for k in ("first_words_s", "done_s")} | {"status": r["done"]["status"]}
        cycles_out = []
        for i in range(cycles):
            t0 = now()
            seen = []
            vram_loaded = vram_used()
            while now() - t0 < idle_minutes * 60 + 120:
                _, s, _ = c.call("GET", "/v1/status")
                if not seen or seen[-1]["model"] != s["model"]["state"]:
                    seen.append({"t": round(now() - t0, 1), "state": s["state"], "model": s["model"]["state"]})
                if s["model"]["state"] == "unloaded":
                    break
                time.sleep(1.0)
            unloaded_after = round(now() - t0, 1)
            time.sleep(3)
            vram_unloaded = vram_used()
            llama_alive = stack.llama_pid()
            mon.mark(f"unloaded {i + 1}")
            r = timed_send(c, chat["id"], MESSAGES[i + 1], label=f"after unload {i + 1}")
            mon.mark(f"reloaded {i + 1}")
            stack.remember_pids()
            _, s, _ = c.call("GET", "/v1/status")
            cycles_out.append({
                "cycle": i + 1, "unloaded_after_s": unloaded_after, "status_seen": seen,
                "vram_loaded_mb": vram_loaded, "vram_unloaded_mb": vram_unloaded,
                "llama_server_running_while_unloaded": llama_alive is not None,
                "loading_events": r["loading"], "started_s": r["started_s"], "first_event_s": r["first_event_s"],
                "first_words_s": r["first_words_s"], "done_s": r["done_s"], "status": r["done"]["status"],
                "last_load_s_after": s["model"]["last_load_s"],
            })
            print(f"cycle {i + 1}: unloaded after {unloaded_after}s, first words {r['first_words_s']}s, "
                  f"load {s['model']['last_load_s']}s", flush=True)
        results["idle_cycles"] = cycles_out
    finally:
        try:
            results["stop"] = stack.stop()
        except Exception as e:
            results["stop"] = {"error": repr(e)}
        mon.stop()
        results["memory"] = mon.summary()
        results["memory"]["marks"] = mon.events
        scan_logs(userdata, results)
        results["backups"] = backups_check(userdata)
        save(results, "idle")


def save(results, name):
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, f"live_{name}.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", choices=("main", "idle"), required=True)
    ap.add_argument("--root", required=True, help="folder for the throwaway project copy (outside the project)")
    a = ap.parse_args()
    if listening([API_PORT, LLAMA_PORT]):
        raise SystemExit("something already listens on 8780 or 8080; stop it first")
    results = {"run": a.run, "date": time.strftime("%Y-%m-%d %H:%M:%S"), "model": "config.toml [server] model"}
    if a.run == "main":
        run_main(a.root, results)
    else:
        run_idle(a.root, results)
    print("saved", os.path.join(OUT_DIR, f"live_{a.run}.json"))


if __name__ == "__main__":
    main()
