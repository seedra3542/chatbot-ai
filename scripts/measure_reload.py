"""Measure how long llama-server takes to load the model (the wait after an idle unload or a crash restart).

Uses the GPU and the real model. Stop Mimir first (scripts/stop_mimir.bat): this script starts its own llama-server
on the [server] port, the same way the Mimir server does, and stops it again.

    .venv/Scripts/python scripts/measure_reload.py                 3 loads of the main model
    .venv/Scripts/python scripts/measure_reload.py --runs 5 --fallback
    .venv/Scripts/python scripts/measure_reload.py --out reports/phase5_data/reload.json

The first load after a reboot reads the model file from disk ("cold"); later loads usually come from Windows' file
cache and are faster. After an idle unload the file is often still cached, so the warm numbers are the typical reload
time. The server reports the last load time in GET /v1/status (model.last_load_s) and sends it with the "loading"
event, so the phone can show how long to wait.
"""
import argparse
import json
import os
import platform
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server.engine.config import load_config  # noqa: E402
from server.engine.llm import LlamaServer  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--fallback", action="store_true", help="measure the fallback model")
    ap.add_argument("--pause", type=float, default=3.0, help="seconds between a stop and the next load")
    ap.add_argument("--out", help="also write the results to this JSON file")
    a = ap.parse_args(argv)

    cfg = load_config()
    llm = LlamaServer(cfg)
    if llm.healthy():
        print("A llama-server is already answering on the port (Mimir or the command-line chat?). Stop it first.")
        return 1
    model = cfg["server"]["fallback_model"] if a.fallback else cfg["server"]["model"]
    log = os.path.join(ROOT, "userdata", "logs", "measure_reload.log")
    os.makedirs(os.path.dirname(log), exist_ok=True)
    loads = []
    try:
        for i in range(a.runs):
            t0 = time.perf_counter()
            llm.start(log_path=log, model=model, timeout=600)
            took = time.perf_counter() - t0
            loads.append(round(took, 2))
            print(f"load {i + 1}: {took:.1f} s")
            llm.stop()
            time.sleep(a.pause)
    finally:
        llm.stop()
    result = {"model": os.path.basename(model), "loads_s": loads, "first_s": loads[0] if loads else None,
              "later_median_s": sorted(loads[1:])[len(loads[1:]) // 2] if len(loads) > 1 else None,
              "measured": time.strftime("%Y-%m-%d %H:%M:%S"), "machine": platform.platform()}
    print(json.dumps(result, indent=2))
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
