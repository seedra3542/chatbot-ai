"""Measure llama-server RAM under different load flags (Phase 1 investigation)."""
import sys, os, time, json, subprocess, shlex
sys.path.insert(0, os.path.dirname(__file__))
import bench as B
import psutil
v0 = psutil.virtual_memory().available
model, flags = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ""
p, _ = B.start_server(model, 16384, flags, os.path.join(B.ROOT, "reports", "phase1_data", "memprobe.log"))
try:
    time.sleep(3); a = B.mem_snapshot(p)
    B.chat_stream([{"role": "user", "content": "Tell me a two line story."}], max_tokens=40)
    time.sleep(1); b = B.mem_snapshot(p)
    print(json.dumps({"flags": flags, "loaded": a, "after_req": b, "system_avail_drop_mib": (v0 - psutil.virtual_memory().available) // 2**20}))
finally:
    p.terminate(); p.wait(20)
