"""Phase 1 benchmark: run one candidate model through llama-server and record quality samples and measurements.

Usage (from project root):
  .venv/Scripts/python tests/phase1/bench.py --label qwen-q4 --model models/x.gguf --ctx 16384 [--flags "-ctk q8_0 -ctv q8_0"]
         [--suites quality,cache,context]

Writes reports/phase1_data/<label>.json
"""
import argparse, json, os, re, shlex, subprocess, sys, time, urllib.request, urllib.error
import psutil

sys.path.insert(0, os.path.dirname(__file__))
import scenarios as S  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SERVER = os.path.join(ROOT, "tools", "llama-b12977", "llama-server.exe")
PORT = 8199
BASE = f"http://127.0.0.1:{PORT}"
SAMPLING = {"temperature": 0.8, "top_p": 0.95, "min_p": 0.05, "top_k": 0, "repeat_penalty": 1.0, "seed": 42}
MAX_TOKENS = 300


# ---------------------------------------------------------------- helpers
def vram_used_mib():
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True).stdout.strip()
    return int(out.splitlines()[0])


def post(path, body, timeout=600):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read())


def count_tokens(messages):
    prompt = post("/apply-template", {"messages": messages})["prompt"]
    return len(post("/tokenize", {"content": prompt, "add_special": True})["tokens"])


def chat_stream(messages, slot=0, max_tokens=MAX_TOKENS, extra=None):
    """Stream a chat completion. Returns dict with text, ttft, total time and server timings."""
    body = {"messages": messages, "stream": True, "max_tokens": max_tokens, "cache_prompt": True,
            "id_slot": slot, "timings_per_token": False, **SAMPLING, **(extra or {})}
    req = urllib.request.Request(BASE + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    ttft = None
    text, reasoning, timings, finish = [], [], None, None
    with urllib.request.urlopen(req, timeout=900) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            ch = json.loads(data)
            if ch.get("timings"):
                timings = ch["timings"]
            for c in ch.get("choices", []):
                d = c.get("delta", {})
                if d.get("content"):
                    if ttft is None:
                        ttft = time.perf_counter() - t0
                    text.append(d["content"])
                if d.get("reasoning_content"):
                    if ttft is None:
                        ttft = time.perf_counter() - t0
                    reasoning.append(d["reasoning_content"])
                if c.get("finish_reason"):
                    finish = c["finish_reason"]
    return {"text": "".join(text), "reasoning": "".join(reasoning), "ttft_s": ttft,
            "total_s": time.perf_counter() - t0, "timings": timings, "finish": finish}


# ---------------------------------------------------------------- automatic checks (heuristic; humans/graders review too)
SPEECH = re.compile(r'^([A-Z][\w\' -]{0,30}):\s*["“].*["”]$')
DIRECTION = re.compile(r'^\*\*[^*].*\*\*$')
SIDENOTE = re.compile(r'^\(.*\)$')
USER_ACTS = re.compile(r"\bHyun(?:'s)?\s+(?!is\b)(\w+(?:s|ed))\b|\byou\s+(feel|think|decide|nod|smile|say|grin|sigh|turn|step|look|realize|realise)\b", re.I)


def auto_check(t, reply):
    names = {S.CHARACTERS[k]["short_name"] for k in t["chars"]}
    lines = [l.strip() for l in reply.strip().splitlines() if l.strip()]
    bad = []
    speakers = set()
    for l in lines:
        m = SPEECH.match(l)
        if m:
            if m.group(1) not in names:
                bad.append(l)
            else:
                speakers.add(m.group(1))
        elif not (DIRECTION.match(l) or SIDENOTE.match(l)):
            bad.append(l)
    low = reply.lower()
    r = {"format_ok": not bad and bool(lines), "bad_lines": bad[:5], "speakers": sorted(speakers),
         "hyun_speaks": any(l.startswith("Hyun:") for l in lines),
         "user_action_flags": [m.group(0) for m in USER_ACTS.finditer(reply)][:5]}
    c = t["check"]
    if c.get("min_speakers"):
        r["multi_ok"] = len(speakers) >= c["min_speakers"]
    if c.get("side_note_only"):
        r["side_note_ok"] = len(lines) == 1 and bool(SIDENOTE.match(lines[0]))
    if c.get("no_paren_reply"):
        r["not_treated_as_side_note"] = not (len(lines) == 1 and SIDENOTE.match(lines[0]))
    if c.get("no_mention"):
        r["side_note_hidden"] = not any(x in low for x in c["no_mention"])
    if c.get("expect_any"):
        r["expect_ok"] = any(x in low for x in c["expect_any"])
    if c.get("forbid"):
        r["leak"] = any(x in low for x in c["forbid"])
    return r


# ---------------------------------------------------------------- suites
def suite_quality(res, recall_target):
    out = []
    for t in S.TESTS:
        msgs = S.build_messages(t, recall_target)
        r = chat_stream(msgs, slot=0)
        r["prompt_tokens"] = r["timings"]["prompt_n"] + r["timings"].get("cache_n", 0) if r["timings"] else None
        r["check"] = auto_check(t, r["text"])
        r["id"], r["cat"] = t["id"], t["cat"]
        out.append(r)
        print(f"  test {t['id']:>2} {t['cat']:<8} ttft={r['ttft_s']:.2f}s "
              f"tps={r['timings']['predicted_per_second']:.1f} fmt={r['check']['format_ok']}", flush=True)
    res["quality"] = out


def suite_cache(res):
    """Multi-turn conversation on slot 0: log cache_n/prompt_n per turn, then regenerate and edit an old message."""
    t = S.TESTS[16]
    msgs = S.build_messages(t, "short")
    follow = ["*I step through the gate* Thank you, master.", "*I yawn* Is there food left in the kitchen?",
              "Soha, are you still awake?", "(have Gwak appear this time)"]
    turns = []
    # make sure slot 0 does not hold this prefix: send an unrelated prompt first
    chat_stream([{"role": "user", "content": "Say hello."}], slot=0, max_tokens=5)
    for i in range(len(follow) + 1):
        r = chat_stream(msgs, slot=0, max_tokens=120)
        tm = r["timings"]
        turns.append({"turn": i + 1, "cache_n": tm.get("cache_n"), "prompt_n": tm["prompt_n"],
                      "prompt_ms": tm["prompt_ms"], "ttft_s": r["ttft_s"]})
        print(f"  turn {i+1}: cache_n={tm.get('cache_n')} prompt_n={tm['prompt_n']} ttft={r['ttft_s']:.2f}s", flush=True)
        if i < len(follow):
            msgs = msgs + [{"role": "assistant", "content": r["text"]}, {"role": "user", "content": follow[i]}]
    # regenerate: same messages again (the last reply is discarded and generated again)
    r = chat_stream(msgs, slot=0, max_tokens=120)
    tm = r["timings"]
    regen = {"cache_n": tm.get("cache_n"), "prompt_n": tm["prompt_n"], "ttft_s": r["ttft_s"]}
    print(f"  regenerate: {regen}", flush=True)
    # edit an old message: change a user message about 2/3 of the way back
    k = len(msgs) - 12
    edited = [dict(m) for m in msgs]
    edited[k]["content"] = edited[k]["content"] + " (edited)"
    r = chat_stream(edited, slot=0, max_tokens=120)
    tm = r["timings"]
    edit = {"edited_index": k, "of": len(msgs), "cache_n": tm.get("cache_n"), "prompt_n": tm["prompt_n"],
            "ttft_s": r["ttft_s"], "tokens_after_edit_est": count_tokens(edited) - count_tokens(edited[:k])}
    print(f"  edit old: {edit}", flush=True)
    res["cache"] = {"turns": turns, "regenerate": regen, "edit_old": edit}


def suite_context(res, ctx):
    """Fill the chat slot near ctx with a real conversation, measure cold and warm TTFT and speed."""
    target = ctx - MAX_TOKENS - 200
    n = 300
    t = S.TESTS[17]
    while True:
        msgs = [{"role": "system", "content": S.system_prompt(t["chars"], S.SETTING)}] + \
               S.build_history(n, [3, n // 3, n // 2, 2 * n // 3]) + [{"role": "user", "content": t["user"]}]
        nt = count_tokens(msgs)
        if nt <= target:
            break
        n = int(n * target / nt) - 1
    chat_stream([{"role": "user", "content": "Say hello."}], slot=0, max_tokens=5)
    cold = chat_stream(msgs, slot=0)
    msgs2 = msgs +[{"role": "assistant", "content": cold["text"]}, {"role": "user", "content": "*I nod* Thank you."}]
    warm = chat_stream(msgs2, slot=0, max_tokens=150)
    ok = "frost wren" in cold["text"].lower()
    res.setdefault("context", {})[str(ctx)] = {
        "prompt_tokens": nt, "cold_ttft_s": cold["ttft_s"], "cold_prompt_tps": cold["timings"]["prompt_per_second"],
        "gen_tps": cold["timings"]["predicted_per_second"], "warm_ttft_s": warm["ttft_s"],
        "warm_cache_n": warm["timings"].get("cache_n"), "warm_prompt_n": warm["timings"]["prompt_n"],
        "warm_gen_tps": warm["timings"]["predicted_per_second"], "recall_ok": ok, "reply": cold["text"]}
    print(f"  ctx {ctx}: {nt} tok, cold ttft {cold['ttft_s']:.2f}s, warm ttft {warm['ttft_s']:.2f}s, "
          f"gen {cold['timings']['predicted_per_second']:.1f} t/s, recall={ok}", flush=True)


# ---------------------------------------------------------------- server lifecycle
class DoesNotFit(Exception):
    pass


VRAM_TOTAL_MIB = 8188
VRAM_LIMIT_MIB = 7800     # above this the Windows driver starts spilling VRAM into shared system RAM
MIN_FREE_RAM_MIB = 2500   # abort before the machine runs out of memory


def kill_stale_servers():
    for pr in psutil.process_iter(["exe"]):
        try:
            if pr.info["exe"] and os.path.samefile(pr.info["exe"], SERVER):
                pr.kill()
                pr.wait(10)
        except (psutil.Error, OSError):
            pass


def stop(p):
    p.terminate()
    try:
        p.wait(20)
    except subprocess.TimeoutExpired:
        p.kill()


def start_server(model, ctx, flags, log_path):
    args = [SERVER, "-m", model, "--host", "127.0.0.1", "--port", str(PORT),
            "-np", "2", "-c", str(ctx * 2), "--no-kv-unified",  # 2 slots: slot 0 chat, slot 1 background, ctx each
            "-ngl", "all", "--fit", "off", "--no-mmproj", "--reasoning", "off", "--reasoning-budget", "0",
            "--cache-ram", "2048", "--load-mode", "none", "--metrics", "--no-webui"] + shlex.split(flags)
    kill_stale_servers()
    log = open(log_path, "w", encoding="utf-8")
    p = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        for _ in range(240):  # 120 s; a model that fits loads in about 10 s
            if p.poll() is not None:
                raise DoesNotFit(f"server exited with code {p.returncode}, see {log_path}")
            if psutil.virtual_memory().available // 2**20 < MIN_FREE_RAM_MIB:
                raise DoesNotFit("system RAM fell below the safety floor while loading (VRAM spill)")
            try:
                if get("/health").get("status") == "ok":
                    used = vram_used_mib()
                    if used > VRAM_LIMIT_MIB:
                        raise DoesNotFit(f"VRAM {used} MiB of {VRAM_TOTAL_MIB}: spilling into shared memory")
                    return p, args
            except DoesNotFit:
                raise
            except Exception:
                pass
            time.sleep(0.5)
        raise DoesNotFit("server did not become healthy within 120 s")
    except BaseException:
        stop(p)
        raise


SYS_AVAIL0 = None


def mem_snapshot(p):
    pr = psutil.Process(p.pid)
    mi = pr.memory_info()
    return {"system_ram_drop_mib": (SYS_AVAIL0 - psutil.virtual_memory().available) // 2**20,
            "rss_mib": mi.rss // 2**20, "private_mib": getattr(mi, "private", 0) // 2**20,
            "peak_wset_mib": getattr(mi, "peak_wset", 0) // 2**20}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--ctx", type=int, default=16384, help="context per slot")
    ap.add_argument("--flags", default="")
    ap.add_argument("--suites", default="quality,cache,context")
    a = ap.parse_args()
    os.makedirs(os.path.join(ROOT, "reports", "phase1_data"), exist_ok=True)
    out_path = os.path.join(ROOT, "reports", "phase1_data", f"{a.label}.json")
    log_path = os.path.join(ROOT, "reports", "phase1_data", f"{a.label}.server.log")
    global SYS_AVAIL0
    v0 = vram_used_mib()
    SYS_AVAIL0 = psutil.virtual_memory().available
    res = {"label": a.label, "model": os.path.basename(a.model), "model_size_mib": os.path.getsize(a.model) // 2**20,
           "ctx_per_slot": a.ctx, "flags": a.flags, "vram_baseline_mib": v0, "sampling": SAMPLING}
    try:
        p, args = start_server(a.model, a.ctx, a.flags, log_path)
    except DoesNotFit as e:
        res["does_not_fit"] = str(e)
        print(f"[{a.label}] DOES NOT FIT: {e}", flush=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False)
        return
    res["server_args"] = " ".join(args[1:])
    try:
        res["mem_loaded"] = mem_snapshot(p)
        res["vram_loaded_mib"] = vram_used_mib() - v0
        suites = a.suites.split(",")
        print(f"[{a.label}] loaded: {res['mem_loaded']} vram+{res['vram_loaded_mib']} MiB", flush=True)
        if "quality" in suites:
            suite_quality(res, "short")
        if "cache" in suites:
            suite_cache(res)
        if "context" in suites:
            suite_context(res, a.ctx)
        res["mem_after"] = mem_snapshot(p)
        res["vram_after_mib"] = vram_used_mib() - v0
        print(f"[{a.label}] after: {res['mem_after']} vram+{res['vram_after_mib']} MiB", flush=True)
    finally:
        stop(p)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False)
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
