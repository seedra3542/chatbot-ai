"""Improvement 1 (Phase 4 part B): less trivia stored by extraction.

The labelled examples below were written by hand FOR TESTING ONLY (they are not training data). They are in the style
of what the extraction model wrote in the Phase 3 runs: routine actions with no lasting effect (trivia) and facts with
a lasting effect (promises, injuries, secrets, decisions, relationships, possessions, places, names, plans, history).
TUNE was used while writing the scoring rules; HELD_OUT was written at the same time and only checked afterwards.

Run alone to print the filter's precision and recall:
  .venv/Scripts/python -m unittest tests.test_extract_quality -v
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
from server.memory import extract  # noqa: E402
from test_persist import LIB, J, S, G  # noqa: E402

NAMES = ["Hyun", "Jinyun", "Namgung Jinyun", "Soha", "Baek Soha", "Gwak", "Elder Gwak"]

# (text, importance the model gave, is_trivia)
TUNE = [
    ("Jinyun commanded Hyun to stand.", 3, True),
    ("Jinyun corrected Hyun's stance.", 3, True),
    ("Jinyun told Hyun to repeat the first form again.", 3, True),
    ("Soha greeted Hyun with a bow.", 2, True),
    ("Gwak nodded at Hyun.", 2, True),
    ("Soha smiled at Hyun.", 2, True),
    ("Jinyun watched Hyun practise the first form.", 3, True),
    ("Hyun swept the leaves by the gate.", 2, True),
    ("Hyun polished his practice sword.", 3, True),
    ("Soha glanced toward the well.", 2, True),
    ("Gwak laughed at Soha.", 2, True),
    ("Jinyun ordered the disciples to line up.", 3, True),
    ("Hyun sat on the steps to rest.", 2, True),
    ("Soha poured tea for Hyun.", 2, True),
    ("Jinyun adjusted Hyun's grip on the sword.", 3, True),
    ("Hyun practised the first form in the yard.", 3, True),
    ("Gwak walked across the training yard.", 2, True),
    ("Jinyun said the weather is turning cold.", 2, True),
    ("Hyun carried water from the well.", 2, True),
    ("Soha seemed tired after training.", 2, True),
    ("Jinyun asked Hyun to begin the drill again.", 3, True),
    ("Hyun stretched his sore shoulders.", 2, True),
    ("Gwak sighed and turned back to his coins.", 2, True),
    ("Jinyun demonstrated the second stance.", 3, True),
    ("Hyun's younger sister is called Mirae and lives in Hefei.", 4, False),
    ("The east gate password this month is plum rain.", 5, False),
    ("Hyun lost his jade pendant near the well.", 4, False),
    ("Hyun hid the spare vault key under the third step of the archive.", 5, False),
    ("Hyun gave Soha a hairpin shaped like a crane.", 4, False),
    ("A bandit cut Hyun's left arm on the road to the market.", 4, False),
    ("Hyun's father was a salt merchant in Yangzhou.", 4, False),
    ("Hyun promised to teach Soha the Crane Step form on the first day of winter.", 5, False),
    ("Hyun's sword belonged to his grandfather, Baek Mun.", 4, False),
    ("Hyun is allergic to plum blossoms.", 4, False),
    ("Hyun's secret dream is to open a noodle shop in Hangzhou.", 4, False),
    ("Soha's right arm is still injured.", 4, False),
    ("Jinyun decided Hyun will enter the spring tournament.", 5, False),
    ("Gwak owes the Hefei money lender forty silver taels.", 4, False),
    ("Soha revealed that she is afraid of the dark.", 4, False),
    ("Jinyun agreed to train Hyun at night.", 4, False),
    ("Gwak keeps the sect's account book in a locked chest.", 4, False),
    ("Hyun's mother is named Seo-yeon.", 4, False),
    ("Soha distrusts Elder Gwak since he lied to her.", 4, False),
    ("Jinyun survived the Black Cliff ambush years ago.", 4, False),
    ("Hyun plans to visit the market tomorrow.", 3, False),
    ("Hyun bought a new whetstone in town.", 3, False),
    ("The archive is in the north wing of the compound.", 3, False),
    ("Soha joined the Namgung Family three years ago.", 4, False),
]

HELD_OUT = [
    ("Jinyun instructed Hyun to lower his sword.", 3, True),
    ("Soha bowed to Elder Gwak.", 2, True),
    ("Hyun stood up and stepped back.", 2, True),
    ("Gwak chuckled while counting coins.", 2, True),
    ("Jinyun told Soha to try again.", 3, True),
    ("Hyun wiped his forehead and kept practising.", 2, True),
    ("Soha looked at the sky.", 2, True),
    ("Jinyun corrected Soha's footwork.", 3, True),
    ("Hyun helped stack firewood.", 2, True),
    ("Gwak frowned at the noise.", 2, True),
    ("Jinyun and Hyun sparred briefly.", 3, True),
    ("Soha hummed a tune while sweeping.", 2, True),
    ("Gwak swore an oath to protect Soha.", 5, False),
    ("Jinyun is slowly losing feeling in his sword hand.", 5, False),
    ("Hyun told Soha the vault key is hidden in the archive.", 4, False),
    ("Soha broke her wrist falling from the wall.", 4, False),
    ("Gwak refused to lend Hyun any money.", 3, False),
    ("Jinyun's own master was killed in an ambush.", 4, False),
    ("Hyun received a letter from his sister Mirae.", 4, False),
    ("Soha is betrothed to a merchant's son from Hefei.", 5, False),
    ("Hyun learned that Gwak stole from the sect treasury.", 5, False),
    ("Soha wants to become an inner disciple next spring.", 4, False),
    ("Hyun's hometown is a fishing village near Ningbo.", 3, False),
    ("Gwak gave Hyun a map of the old mine.", 4, False),
]


def scores(rows, threshold=extract.TRIVIA_THRESHOLD):
    """Precision / recall of 'dropped as trivia', and how many lasting facts are kept."""
    dropped = [(t, imp, triv) for t, imp, triv in rows if extract.is_trivia(t, imp, (), NAMES, threshold)]
    tp = sum(1 for _, _, triv in dropped if triv)
    trivia = sum(1 for _, _, triv in rows if triv)
    lasting = len(rows) - trivia
    return {"precision": tp / max(1, len(dropped)), "recall": tp / max(1, trivia),
            "lasting_kept": (lasting - (len(dropped) - tp)) / max(1, lasting),
            "dropped": len(dropped), "trivia": trivia, "lasting": lasting,
            "wrong": [t for t, imp, triv in rows if extract.is_trivia(t, imp, (), NAMES, threshold) != triv]}


class TriviaFilter(unittest.TestCase):
    def test_tune_set(self):
        r = scores(TUNE)
        print(f"\n[trivia filter] tune set: precision {r['precision']:.2f}, recall {r['recall']:.2f}, "
              f"lasting kept {r['lasting_kept']:.2f} ({r['trivia']} trivia, {r['lasting']} lasting); "
              f"wrong: {r['wrong']}")
        self.assertGreaterEqual(r["precision"], 0.95)
        self.assertGreaterEqual(r["recall"], 0.9)
        self.assertGreaterEqual(r["lasting_kept"], 0.95)

    def test_held_out_set(self):
        r = scores(HELD_OUT)
        print(f"\n[trivia filter] held-out set: precision {r['precision']:.2f}, recall {r['recall']:.2f}, "
              f"lasting kept {r['lasting_kept']:.2f} ({r['trivia']} trivia, {r['lasting']} lasting); "
              f"wrong: {r['wrong']}")
        # keeping real facts matters more than dropping every bit of trivia
        self.assertGreaterEqual(r["lasting_kept"], 0.9)
        self.assertGreaterEqual(r["precision"], 0.85)
        self.assertGreaterEqual(r["recall"], 0.75)

    def test_near_copy_of_a_known_fact_scores_down(self):
        t = "Hyun's younger sister Mirae lives in Hefei."
        self.assertGreater(extract.lasting_score(t, 3, (), NAMES), extract.lasting_score(
            t, 3, ["Hyun's younger sister Mirae lives in Hefei now."], NAMES))

    def test_importance_counts(self):
        t = "Jinyun watched Hyun practise."
        self.assertLess(extract.lasting_score(t, 1, (), NAMES), extract.lasting_score(t, 5, (), NAMES))


class InValidate(unittest.TestCase):
    def setUp(self):
        self.chars = {c: LIB.character(c) for c in (J, S, G)}
        self.player = LIB.player("ply_hyun0001")
        self.data = {"facts": [{"text": t, "known_by": ["Jinyun"], "replaces": None, "importance": imp}
                               for t, imp, _ in TUNE[:4] + TUNE[24:27]],
                     "present": ["Jinyun", "Soha"], "state": [], "relationships": []}

    def v(self, data, flag, cand=()):
        return extract.validate(json.dumps(data), chars=self.chars, player=self.player, present_before=[J, S],
                                reply_speakers={J}, candidates=list(cand), filter_trivia=flag)

    def test_flag_off_is_exactly_the_old_behaviour(self):
        res, rej = self.v(self.data, False)
        self.assertEqual([f["text"] for f in res["facts"]], [t for t, _, _ in TUNE[:4] + TUNE[24:27]])
        self.assertFalse(any("trivia" in r for r in rej))

    def test_flag_on_drops_trivia_and_says_why(self):
        res, rej = self.v(self.data, True)
        self.assertEqual([f["text"] for f in res["facts"]], [t for t, _, _ in TUNE[24:27]])
        self.assertEqual(sum(r.startswith("trivia (score") for r in rej), 4)

    def test_a_change_is_always_kept(self):
        data = {"facts": [{"text": "Jinyun now orders Hyun to stand at dawn.", "known_by": ["Jinyun"],
                           "replaces": 7, "importance": 2}], "present": ["Jinyun"], "state": [], "relationships": []}
        res, _ = self.v(data, True, cand=[{"id": 7, "text": "Jinyun orders Hyun to stand at noon."}])
        self.assertEqual(len(res["facts"]), 1)

    def test_strict_prompt_only_with_the_flag(self):
        kw = dict(chars=self.chars, player=self.player, present_ids=[J], state={}, candidates=[], player_text="hi",
                  reply_text='Jinyun: "Hm."')
        self.assertNotIn("ten exchanges from now", extract.build_prompt(**kw))
        self.assertIn("ten exchanges from now", extract.build_prompt(**kw, strict=True))


class JobUsesTheFlag(unittest.TestCase):
    def test_job_reads_improvements_extract_filter(self):
        from test_actions import make, drain, run
        trivia = {"facts": [{"text": "Jinyun commanded Hyun to stand.", "known_by": ["Jinyun"], "replaces": None,
                             "importance": 3},
                            {"text": "Hyun promised Soha a crane hairpin.", "known_by": ["Jinyun"], "replaces": None,
                             "importance": 4}],
                  "enters": [], "leaves": [], "state": [], "relationships": []}
        for flag, want in ((False, 2), (True, 1)):
            s, store, llm = make(replies=['Jinyun: "MARK_T."'], rules={"MARK_T": trivia})
            s.jr.cfg = {**s.jr.cfg, "improvements": {**s.jr.cfg.get("improvements", {}), "extract_filter": flag}}
            run(s.turn("Master?"))
            drain(s)
            self.assertEqual(len(store.memories(s.chat_id)), want, flag)
            job = store.jobs(s.chat_id, "done")[-1]
            self.assertEqual("trivia (score" in job["error"], flag)

    def test_strict_prompt_has_its_own_switch(self):
        """extract_strict_prompt = false keeps the code filter but sends the normal fact rule (Phase 4 measurement:
        the strict rule made the model skip a real fact). Missing key = strict prompt on with the filter."""
        from test_actions import make, drain, run
        trivia = {"facts": [{"text": "Jinyun commanded Hyun to stand.", "known_by": ["Jinyun"], "replaces": None,
                             "importance": 3},
                            {"text": "Hyun promised Soha a crane hairpin.", "known_by": ["Jinyun"], "replaces": None,
                             "importance": 4}],
                  "enters": [], "leaves": [], "state": [], "relationships": []}
        for imp, strict_sent, kept in (({"extract_filter": True}, True, 1),
                                       ({"extract_filter": True, "extract_strict_prompt": True}, True, 1),
                                       ({"extract_filter": True, "extract_strict_prompt": False}, False, 1),
                                       ({"extract_filter": False, "extract_strict_prompt": True}, False, 2)):
            seen = []
            s, store, llm = make(replies=['Jinyun: "MARK_T."'],
                                 rules={"MARK_T": lambda p: (seen.append(p), trivia)[1]})
            s.jr.cfg = {**s.jr.cfg, "improvements": imp}
            run(s.turn("Master?"))
            drain(s)
            self.assertTrue(seen, imp)
            self.assertEqual("ten exchanges from now" in seen[-1], strict_sent, imp)
            self.assertEqual(len(store.memories(s.chat_id)), kept, imp)


if __name__ == "__main__":
    unittest.main()
