"""Phase 4 part B, live: replay the extraction on the saved story turns of an earlier story_eval run (fixed texts),
to compare the cast tracking and relationship proposals of the current extraction against what was stored then.

  .venv/Scripts/python tests/phase4/extract_replay.py [--src reports/phase4_data/story_eval_run1.json] [--tag _new]

Truth used for the cast: --truth all (default) = every cast member present the whole time. That is what the first
run's texts say (read by hand: no cast member walks out or arrives in the replies; the player's "I watch Elder Gwak
waddle off" and "I watch Teacher Jinyun leave" are each followed by that character speaking in the reply).

For each turn: the extraction prompt is built with the true cast at the start, the model output (raw) is validated
twice, without the text check (old rule) and with it (current rule). Counts wrong cast changes and relationship
entries. Writes reports/phase4_data/extract_replay<tag>.json. Starts llama-server if needed (and stops it after).
"""
import argparse
import copy
import json
import os
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from server.engine.config import load_config  # noqa: E402
from server.engine.llm import LlamaServer  # noqa: E402
from server.engine.models import Library  # noqa: E402
from server.memory import extract  # noqa: E402

OUT = os.path.join(ROOT, "reports", "phase4_data")
FIX = os.path.join(ROOT, "tests", "fixtures", "userdata")
ALL = ["chr_jinyun01", "chr_soha0001", "chr_gwak0001"]
sys.path.insert(0, os.path.dirname(__file__))
from story_eval import PANEL  # noqa: E402


def generate(llm, cfg, prompt, schema):
    out, final = [], None
    for piece, fin in llm.stream(prompt, slot=cfg["server"]["background_slot"], n_predict=900,
                                 sampling={"temperature": 0.2, "top_p": 0.9, "min_p": 0.05}, json_schema=schema):
        out.append(piece)
        if fin is not None:
            final = fin
            break
    return "".join(out), final


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=os.path.join(OUT, "story_eval_run1.json"))
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    cfg = copy.deepcopy(load_config())
    lib = Library(FIX)
    story = lib.story("sty_namgung1")
    story.panel_fields = PANEL
    chars = {c: lib.character(c) for c in story.character_ids}
    player = lib.player("ply_hyun0001")
    text_keys, list_keys = extract.panel_keys_of(story)
    src = json.load(open(args.src, encoding="utf-8"))
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, f"extract_replay{args.tag}_llama.log"))
    rows = []
    try:
        state = {}
        for t in src["turns"]:
            player_text = "\n".join(
                (f"*{p.strip('*').strip()}*" if p.startswith("*") else f'"{p.strip()}"')
                for p in _split_player(t["input"]))
            blocks = t["blocks"]
            reply_text = "\n".join(_line(b) for b in blocks if b["type"] in ("direction", "speech"))
            lists = extract.list_values(story, state)
            prompt = extract.build_prompt(chars=chars, player=player, present_ids=ALL, state=state, candidates=[],
                                          player_text=player_text, reply_text=reply_text, panel_keys=text_keys,
                                          list_keys=list_keys, lists=lists,
                                          labels={f["key"]: f["label"] for f in PANEL})
            names = [c.short_name for c in chars.values()] + [player.name]
            sch = extract.schema(names, list_keys=list_keys, cast_names=[c.short_name for c in chars.values()],
                                 min_relationships=len(ALL))
            t0 = time.perf_counter()
            raw, final = generate(llm, cfg, prompt, sch)
            secs = time.perf_counter() - t0
            speakers = {b["character_id"] for b in blocks if b["type"] == "speech" and b.get("character_id") in chars}
            common = dict(chars=chars, player=player, present_before=list(ALL), reply_speakers=speakers,
                          candidates=[], panel_keys=text_keys, list_keys=list_keys, lists=lists, prev_rels={},
                          filter_trivia=True)
            old, rej_old = extract.validate(raw, **common)
            new, rej_new = extract.validate(raw, **common, evidence={"player": player_text, "blocks": blocks})
            data = json.loads(raw)
            for k, v in new["state"]:
                state[k] = v
            rows.append({"turn": t["turn"], "input": t["input"], "raw": data, "seconds": round(secs, 1),
                         "predicted_n": (final or {}).get("timings", {}).get("predicted_n"),
                         "cast_old_rule": [chars[c].short_name for c in old["present"]],
                         "cast_new_rule": [chars[c].short_name for c in new["present"]],
                         "rejected_new": rej_new, "relationships": new["relationships"],
                         "state": new["state"]})
            print(f"turn {t['turn']:2d}: old {rows[-1]['cast_old_rule']} new {rows[-1]['cast_new_rule']} "
                  f"rels {[(chars[r['from']].short_name if r['from'] in chars else r['from'], r['change'], r['label']) for r in new['relationships']]} "
                  f"state {new['state']} {secs:.1f}s", flush=True)
    finally:
        if started:
            llm.stop()
    n = len(rows)
    summ = {
        "turns": n,
        "truth": "all three present every turn",
        "wrong_cast_old_rule": sum(1 for r in rows if sorted(r["cast_old_rule"]) != sorted(["Jinyun", "Soha", "Gwak"])),
        "wrong_cast_new_rule": sum(1 for r in rows if sorted(r["cast_new_rule"]) != sorted(["Jinyun", "Soha", "Gwak"])),
        "raw_enters_nonempty": sum(1 for r in rows if r["raw"].get("enters")),
        "raw_leaves_nonempty": sum(1 for r in rows if r["raw"].get("leaves")),
        "relationship_entries": sum(len(r["relationships"]) for r in rows),
        "nonzero_changes": sum(1 for r in rows for x in r["relationships"] if x["change"]),
        "changes": [x["change"] for r in rows for x in r["relationships"]],
        "seconds_median": sorted(r["seconds"] for r in rows)[n // 2] if rows else None,
        "state_keys_written": sorted({k for r in rows for k, _ in r["state"]}),
    }
    with open(os.path.join(OUT, f"extract_replay{args.tag}.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summ, "rows": rows}, f, indent=1, ensure_ascii=False, default=str)
    print(json.dumps(summ, indent=1))


def _split_player(text):
    """'*act* speech' -> ['*act*', 'speech'] (the order kept)."""
    import re
    parts = [p for p in re.split(r"(\*[^*]+\*)", text) if p.strip()]
    return [p.strip() for p in parts]


def _line(b):
    return f"**{b['text']}**" if b["type"] == "direction" else f'{b["name"]}: "{b["text"]}"'


if __name__ == "__main__":
    main()
