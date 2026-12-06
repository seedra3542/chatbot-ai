"""Does chat-template rendering cause Gemma's slow warm turns? Compare /v1/chat/completions vs raw /completion.

Usage: .venv/Scripts/python tests/phase1/template_probe.py <model.gguf> <label>
"""
import json, os, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(__file__))
import bench as B
import scenarios as S

model, label = sys.argv[1], sys.argv[2]
B.SYS_AVAIL0 = 0
p, _ = B.start_server(model, 16384, "", os.path.join(B.ROOT, "reports", "phase1_data", f"tplprobe_{label}.log"))
out = {"label": label}
try:
    t = S.TESTS[17]
    n = 185
    msgs = [{"role": "system", "content": S.system_prompt(t["chars"], S.SETTING)}] + \
           S.build_history(n, [3, n // 3, n // 2, 2 * n // 3]) + [{"role": "user", "content": t["user"]}]
    t0 = time.perf_counter(); prompt = B.post("/apply-template", {"messages": msgs})["prompt"]
    out["apply_template_s"] = time.perf_counter() - t0
    out["messages"] = len(msgs)
    # warm the slot with the chat endpoint, then time a second identical-prefix chat turn
    r1 = B.chat_stream(msgs, max_tokens=40)
    msgs2 = msgs + [{"role": "assistant", "content": r1["text"]}, {"role": "user", "content": "*I nod* Thank you."}]
    r2 = B.chat_stream(msgs2, max_tokens=40)
    out["chat_warm_ttft_s"] = r2["ttft_s"]
    out["chat_warm_server_prompt_ms"] = r2["timings"]["prompt_ms"]
    # same turn via raw /completion with a pre-rendered prompt (what a Phase 2 engine could do)
    prompt2 = B.post("/apply-template", {"messages": msgs2})["prompt"]
    body = {"prompt": prompt2, "n_predict": 40, "cache_prompt": True, "id_slot": 0, "stream": True, **B.SAMPLING}
    req = urllib.request.Request(B.BASE + "/completion", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    t0 = time.perf_counter(); ttft = None
    with urllib.request.urlopen(req) as r:
        for raw in r:
            line = raw.decode().strip()
            if line.startswith("data:") and ttft is None and json.loads(line[5:]).get("content"):
                ttft = time.perf_counter() - t0
    out["raw_completion_warm_ttft_s"] = ttft
    print(json.dumps(out))
finally:
    B.stop(p)
