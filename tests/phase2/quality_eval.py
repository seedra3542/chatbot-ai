"""Before/after evaluation for the pre-Phase-3 quality work (speakers, repetition, emotion, side notes).

  .venv/Scripts/python tests/phase2/quality_eval.py [variant ...]
Writes reports/phase2b_data/<variant>.json
"""
import copy
import json
import os
import random
import re
import sys
from collections import Counter

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(__file__))
from server.engine.config import load_config  # noqa: E402
from server.engine.engine import Session  # noqa: E402
from server.engine.llm import LlamaServer  # noqa: E402
from server.engine.models import Library  # noqa: E402
from run_engine_tests import STORY_SCRIPT, run_turn, text_of  # noqa: E402

OUT = os.path.join(ROOT, "reports", "phase2b_data")
FIX = os.path.join(ROOT, "tests", "fixtures", "userdata")
os.makedirs(OUT, exist_ok=True)

QUALITY_OFF = {"speaker_select": False, "avoid_phrases": False, "shape_hint": False, "emotion_hint": False,
               "note_reminder": False, "max_speakers": 2}
QUALITY_ON = {"speaker_select": True, "avoid_phrases": True, "shape_hint": True, "emotion_hint": True,
              "note_reminder": True, "max_speakers": 2}
DRY = {"dry_multiplier": 0.8, "dry_base": 1.75, "dry_allowed_length": 2, "dry_penalty_last_n": 8192}  # this build rejects -1
XTC = {"xtc_probability": 0.5, "xtc_threshold": 0.1}
VARIANTS = {
    "V0_baseline": (QUALITY_OFF, {}),
    "V0_dry": (QUALITY_OFF, DRY),
    "V1_prompt": (QUALITY_ON, {}),
    "V2_prompt_dry": (QUALITY_ON, DRY),
    "V3_prompt_dry_xtc": (QUALITY_ON, {**DRY, **XTC}),
    # V4: same settings as V2, run after adding conversation focus, the mid-sentence check and a sharper emotion cue
    "V4_final": (QUALITY_ON, DRY),
}

EMOTION_SCENES = [
    ("grief", "sty_namgung1", ["*I find Soha crying behind the medicine hall, a letter crushed in her hand*",
                               "*I sit beside her quietly* You don't have to tell me."]),
    ("anger", "sty_namgung1", ["*I slam the ledger down in front of Elder Gwak* You lied to everyone about the debt!",
                               "Master, he's been hiding it for months!"]),
    ("fear", "sty_namgung1", ["*Torches flare at the east gate. Someone shouts that masked men are climbing the wall.*",
                              "*I grab Soha's good arm* We have to move. Now."]),
    ("joy", "sty_namgung1", ["*I burst into the yard waving a scroll* I passed! I'm an inner disciple now!",
                             "*I bow to Jinyun* Thank you, master. I couldn't have done it without you."]),
    ("embarrassment", "sty_namgung1", ["*I slip on the wet stones and land face-first in a puddle in front of everyone*",
                                       "*I sit up, dripping* ...Nobody saw that."]),
    ("despair (strict master)", "sty_jinyun01", ["*I sit alone by the well, shoulders shaking* I failed the test again.",
                                                 "Maybe I'm just not good enough. Maybe I should go home."]),
    ("frustration (strict master)", "sty_jinyun01", ["*I throw my practice sword down* Why do you treat me like I'm worthless?",
                                                     "Every day it's 'again', 'again'. I'm trying!"]),
    ("pride (strict master)", "sty_jinyun01", ["*I can't stop grinning* Master! I finally did the third form without falling!",
                                               "Did you see? Did you see it?"]),
]

NOTES = [
    ("(the next scene should be at night)", ["*I look around the yard*", "*I walk toward the well*"]),
    ("(make Jinyun a bit kinder from now on)", ["Master, can you show me the second form again?", "*I try and fail again*"]),
    ("(make it start raining hard)", ["*I keep practising*", "Should we go inside?"]),
    ("(make Soha braver and more direct from now on)", ["Soha, what do you think of Elder Gwak?", "*I wait for her answer*"]),
    ("(Jinyun should mention the spring tournament soon)", ["Master, what should I train today?", "*I nod*"]),
    ("(slow the pacing down, more small details)", ["*I sit on the steps*", "*I watch the others train*"]),
]


def make(cfg, story_id, llm, seed):
    lib = Library(FIX)
    st = lib.story(story_id)
    chars = {c: lib.character(c) for c in st.character_ids}
    s = Session(llm, cfg, st, chars, lib.player("ply_hyun0001"), rng=random.Random(seed))
    if st.opening_scene:
        s.add_opening(st.opening_scene)
    return s


CATCH = {"hohoho": r"\bho+ho+\w*", "little one": r"\blittle one\b", "senior brother": r"\bsenior brother\b",
         "focus": r"\bfocus\b", "s- stutter": r"\b\w-\w", "almost imperceptibly": r"almost imperceptibly"}


def metrics(replies):
    """replies: list of reply texts (story mode)."""
    sp = [len({l.split(":", 1)[0] for l in r.splitlines() if l and not l.startswith(("**", "("))}) for r in replies]
    opens = [("N" if r.startswith("**") else "S") for r in replies if r]
    shapes = ["".join("N" if l.startswith("**") else "(" if l.startswith("(") else l.split(":")[0][0]
                      for l in r.splitlines() if l) for r in replies]
    same_shape = sum(1 for a, b in zip(shapes, shapes[1:]) if a == b)
    words = re.findall(r"[a-z']+", " ".join(replies).lower())
    tri = Counter(zip(words, words[1:], words[2:]))
    return {"replies": len(replies), "mean_speakers": round(sum(sp) / max(1, len(sp)), 2),
            "replies_with_3plus_speakers": sum(1 for x in sp if x >= 3),
            "replies_with_0_speakers": sum(1 for x in sp if x == 0),
            "catchphrase_counts": {k: len(re.findall(p, " ".join(replies), re.I)) for k, p in CATCH.items()},
            "repeated_trigrams_3plus": sum(1 for c in tri.values() if c >= 3),
            "same_shape_as_previous": same_shape, "open_with_narration": opens.count("N")}


def run_variant(name, base_cfg, llm):
    qual, samp = VARIANTS[name]
    cfg = copy.deepcopy(base_cfg)
    cfg["quality"] = dict(qual)
    cfg["sampling"] = {**cfg["sampling"], **samp}
    res = {"variant": name, "quality": qual, "sampling": cfg["sampling"]}
    # A. long story chats, two seeds
    chats = []
    for seed in (11, 12):
        s = make(cfg, "sty_namgung1", llm, seed)
        turns = [run_turn(s, m) for m in STORY_SCRIPT]
        replies = [text_of(t) for t in turns if t["input"] and not t["input"].startswith("(")]
        chats.append({"seed": seed, "transcript": [(t["input"], text_of(t)) for t in turns],
                      "metrics": metrics(replies),
                      "first_line_s": [round(t["stats"].get("first_line_s", -1), 2) for t in turns],
                      "rejected": [r for t in turns for r in t["stats"].get("rejected", [])],
                      "errors": [e for t in turns for e in t["errors"]]})
    res["chats"] = chats
    # B. emotional scenes
    res["emotions"] = []
    for emo, sid, msgs in EMOTION_SCENES:
        s = make(cfg, sid, llm, 500)
        res["emotions"].append({"emotion": emo, "story": sid,
                                "exchanges": [(m, text_of(run_turn(s, m))) for m in msgs]})
    # C. side-note follow-through
    res["notes"] = []
    for note, follow in NOTES:
        s = make(cfg, "sty_namgung1", llm, 700)
        ack = text_of(run_turn(s, note))
        res["notes"].append({"note": note, "ack": ack, "after": [(m, text_of(run_turn(s, m))) for m in follow]})
    allm = [m for c in chats for m in [c["metrics"]]]
    print(name, json.dumps(allm), flush=True)
    return res


def main():
    names = sys.argv[1:] or list(VARIANTS)
    cfg = load_config()
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, "llama-server.log"))
    try:
        for n in names:
            res = run_variant(n, cfg, llm)
            with open(os.path.join(OUT, f"{n}.json"), "w", encoding="utf-8") as f:
                json.dump(res, f, indent=1, ensure_ascii=False)
    finally:
        if started:
            llm.stop()


if __name__ == "__main__":
    main()
