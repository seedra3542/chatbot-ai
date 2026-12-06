"""Retest for longer replies (character ~10-15 lines, story ~50+). Writes reports/phase2c_data/long_eval.json.

A "line" is one **direction** or one Name: "speech" line. () notes are not counted.
"""
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(__file__))
from server.engine.config import load_config  # noqa: E402
from server.engine.llm import LlamaServer  # noqa: E402
from run_engine_tests import make, run_turn, text_of, CHAR_SCRIPT, STORY_SCRIPT  # noqa: E402

OUT = os.path.join(ROOT, "reports", "phase2c_data")
os.makedirs(OUT, exist_ok=True)

STORY_BAIT = ["*I raise my practice sword toward Soha* Ready?", "*I wait*",
              "*I take the letter from Soha's hands*"]
CHAR_BAIT = ["*I wait for his answer*", "*I raise my sword toward Jinyun* Then fight me. Right now.", "Hm."]


def summary(t):
    st = t["stats"]
    lines = [l for l in t["lines"] if l["type"] in ("direction", "speech")]
    req = st.get("requests") or [{}]
    return {"input": t["input"] or "/regen", "lines": len(lines),
            "narration": sum(1 for l in lines if l["type"] == "direction"),
            "speakers": sorted({l["name"] for l in lines if l["type"] == "speech"}),
            "notes": sum(1 for l in t["lines"] if l["type"] == "note"),
            "tokens": st.get("tokens"), "first_line_s": st.get("first_line_s"), "total_s": st.get("total_s"),
            "rejected": [r["reason"] for r in st.get("rejected", [])], "rejected_lines": st.get("rejected", []), "stopped": st.get("stopped"),
            "errors": t["errors"], "prompt_n": req[0].get("prompt_n"), "cache_n": req[0].get("cache_n"),
            "history_budget": st.get("history_budget"), "side_note_only": bool(st.get("side_note_only")),
            "text": text_of(t)}


def chat(cfg, llm, story, script, seed, regen_at=None):
    s = make(cfg, llm, story, seed)
    out = []
    for i, m in enumerate(script):
        out.append(summary(run_turn(s, m)))
        print(f"  {story} seed {seed} turn {i+1}: {out[-1]['lines']} lines, first {out[-1]['first_line_s']}, "
              f"total {out[-1]['total_s']}, rejected {len(out[-1]['rejected'])}", flush=True)
        if regen_at == i:
            out.append(summary(run_turn(s, None, regen=True)))
    return out


def cancel_test(cfg, llm):
    """Stop reading a long story reply after 10 lines (like a client disconnect), then check the slot is free and
    the next turn still works."""
    s = make(cfg, llm, "sty_namgung1", 77)
    gen = s.turn("*I join the line next to Soha* Morning, everyone.")
    got = 0
    for ev in gen:
        if ev.kind == "line":
            got += 1
            if got >= 10:
                break
    gen.close()
    time.sleep(1.0)
    slots = json.loads(urllib.request.urlopen(llm.base + "/slots").read())
    busy = slots[0].get("is_processing")
    after = summary(run_turn(s, "*I look around the yard*"))
    return {"lines_before_cancel": got, "slot_busy_after_cancel": busy, "history_len": len(s.history),
            "next_turn": after}


def main():
    cfg = load_config()
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, "llama-server.log"))
    res = {}
    try:
        res["story_chats"] = [chat(cfg, llm, "sty_namgung1", STORY_SCRIPT[:8], seed, regen_at=2 if seed == 21 else None)
                              for seed in (21, 22)]
        res["char_chats"] = [chat(cfg, llm, "sty_jinyun01", CHAR_SCRIPT[:12], seed, regen_at=2 if seed == 31 else None)
                             for seed in (31, 32)]
        res["story_bait"] = [summary(run_turn(make(cfg, llm, "sty_namgung1", 40 + k), m))
                             for k in range(2) for m in STORY_BAIT]
        res["char_bait"] = [summary(run_turn(make(cfg, llm, "sty_jinyun01", 50 + k), m))
                            for k in range(2) for m in CHAR_BAIT]
        short = {}
        for sid, msgs in (("sty_jinyun01", CHAR_SCRIPT[:2]), ("sty_namgung1", STORY_SCRIPT[:2])):
            s = make(cfg, llm, sid, 60)
            s.length_profile = "short"
            short[sid] = [summary(run_turn(s, m)) for m in msgs]
        res["short"] = short
        res["cancel"] = cancel_test(cfg, llm)
        print("cancel:", {k: v for k, v in res["cancel"].items() if k != "next_turn"},
              "next turn lines", res["cancel"]["next_turn"]["lines"], flush=True)
    finally:
        with open(os.path.join(OUT, "long_eval.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False)
        if started:
            llm.stop()


if __name__ == "__main__":
    main()
