"""Phase 4 part B (live run fix): who enters and leaves is checked against the text of the exchange.

In the live story run (reports/phase4_data/story_eval.json, first run) the model listed every cast member under
"enters" again and again and named people under "leaves" who stayed and kept talking, so the saved cast flipped 14
times in 24 turns while the text had everyone present. Now a proposal counts only when the text agrees
(extract.cast_evidence). Also: the schema allows each name once, and asks for one relationship entry per cast member
present at the start (the model gave none in 24 turns). Fake models only."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
from server.memory import extract  # noqa: E402
from test_persist import LIB, J, S, G  # noqa: E402
from test_actions import make, drain, run, reply_ids  # noqa: E402

P = "ply_hyun0001"


def D(t):
    return {"type": "direction", "text": t, "character_id": "", "name": ""}


def Sp(cid, t):
    return {"type": "speech", "text": t, "character_id": cid, "name": ""}


class Evidence(unittest.TestCase):
    def setUp(self):
        self.chars = {c: LIB.character(c) for c in (J, S, G)}

    def ev(self, blocks, player=""):
        return extract.cast_evidence({"player": player, "blocks": blocks}, self.chars)

    def test_leave_cues(self):
        self.assertEqual(self.ev([D("Gwak gathers his ledgers and strides out of the hall.")])["left"], {G})
        self.assertEqual(self.ev([D("Soha, still pale, slips out of the room.")])["left"], {S})
        self.assertEqual(self.ev([D("Elder Gwak bows."), D("He turns and hurries off toward the treasury.")])["left"],
                         {G})
        self.assertEqual(self.ev([], player="*I watch Teacher Jinyun leave the hall*\n\"Soha?\"")["left"], {J})

    def test_not_leave_cues(self):
        for text in ("Jinyun nods, and the servant leaves.", "Jinyun clenches his left hand.",
                     "Soha's gaze leaves the floor.", "Gwak waddles toward the entrance, eager.",
                     "Jinyun watches as his student walks away.", "The autumn leaves fall around Soha."):
            self.assertEqual(self.ev([D(text)])["left"], set(), text)

    def test_speaking_after_leaving_means_still_there(self):
        e = self.ev([Sp(G, "Hmph.")], player="*I watch Elder Gwak waddle off toward the treasury*")
        self.assertEqual(e["left"], set())
        self.assertEqual(e["left_then_spoke"], {G})
        # speaking BEFORE leaving is fine
        e = self.ev([Sp(G, "I must go."), D("Gwak hurries off toward the treasury.")])
        self.assertEqual(e["left"], {G})

    def test_arrive_cues(self):
        self.assertEqual(self.ev([D("The door slides open and Elder Gwak steps inside.")])["arrived"], {G})
        self.assertEqual(self.ev([], player="*It's Elder Gwak, back from the treasury.*")["arrived"], {G})
        self.assertEqual(self.ev([D("Soha's alarm returns in full force.")])["arrived"], set())
        self.assertEqual(self.ev([D("Jinyun returns his attention to the yard.")])["arrived"], set())

    def test_only_cast_members_and_never_speech_text(self):
        e = self.ev([Sp(J, "Gwak left an hour ago.")])     # what a character says is not narration
        self.assertEqual(e["left"], set())
        self.assertEqual(e["spoke"], {J})


class ValidateWithEvidence(unittest.TestCase):
    def setUp(self):
        self.chars = {c: LIB.character(c) for c in (J, S, G)}
        self.player = LIB.player(P)

    def v(self, enters=(), leaves=(), blocks=(), player="", present=(J, S, G)):
        data = {"facts": [], "enters": list(enters), "leaves": list(leaves), "state": [], "relationships": []}
        speakers = {b["character_id"] for b in blocks if b["type"] == "speech"}
        return extract.validate(json.dumps(data), chars=self.chars, player=self.player, present_before=list(present),
                                reply_speakers=speakers, candidates=[],
                                evidence={"player": player, "blocks": list(blocks)})

    def test_leave_without_text_is_refused(self):
        res, rej = self.v(leaves=["Gwak", "Soha", "Jinyun"], blocks=[Sp(J, "Again."), D("Soha nods.")])
        self.assertEqual(res["present"], [J, S, G])
        self.assertTrue(any("does not say they leave" in r for r in rej))

    def test_leave_with_text_is_kept(self):
        res, _ = self.v(leaves=["Gwak"], blocks=[Sp(G, "The treasury calls."), D("Gwak waddles off.")])
        self.assertEqual(res["present"], [J, S])

    def test_leave_then_speak_is_refused(self):
        res, rej = self.v(leaves=["Gwak"], blocks=[Sp(J, "Go.")] + [Sp(G, "Hmph.")],
                          player="*I watch Elder Gwak waddle off toward the treasury*")
        self.assertEqual(res["present"], [J, S, G])
        self.assertTrue(any("they speak after it" in r for r in rej))

    def test_enter_needs_speech_or_arrival(self):
        res, rej = self.v(enters=["Gwak"], blocks=[Sp(J, "Again.")], present=(J, S))
        self.assertEqual(res["present"], [J, S])
        res, _ = self.v(enters=["Gwak"], blocks=[D("Elder Gwak stamps back in, dripping.")], present=(J, S))
        self.assertEqual(res["present"], [J, S, G])

    def test_absent_speaker_counts_as_present(self):
        res, rej = self.v(blocks=[Sp(G, "I'm back!")], present=(J, S))
        self.assertEqual(res["present"], [J, S, G])
        self.assertTrue(any("spoke in the reply" in r for r in rej))

    def test_without_evidence_the_old_rules_apply(self):
        data = {"facts": [], "enters": [], "leaves": ["Gwak"], "state": [], "relationships": []}
        res, _ = extract.validate(json.dumps(data), chars=self.chars, player=self.player, present_before=[J, S, G],
                                  reply_speakers={J}, candidates=[])
        self.assertEqual(res["present"], [J, S])

    def test_extras_never_count(self):
        res, rej = self.v(enters=["Guard"], blocks=[{"type": "speech", "text": "Halt!", "character_id": "",
                                                       "name": "Guard", "speaker_kind": "extra"}], present=(J, S))
        self.assertEqual(res["present"], [J, S])


class Schema(unittest.TestCase):
    def test_each_name_once_and_one_feeling_per_present_member(self):
        sch = extract.schema(["Jinyun", "Soha", "Gwak", "Hyun"], cast_names=["Jinyun", "Soha", "Gwak"],
                             min_relationships=3)
        self.assertEqual(sch["properties"]["enters"]["maxItems"], 3)
        self.assertEqual(sch["properties"]["leaves"]["maxItems"], 3)
        self.assertEqual(sch["properties"]["relationships"]["minItems"], 3)
        self.assertGreaterEqual(sch["properties"]["relationships"]["maxItems"], 5)
        self.assertEqual(extract.schema(["Jinyun", "Hyun"])["properties"]["relationships"]["minItems"], 0)

    def test_prompt_asks_for_one_entry_per_present_member(self):
        self.assertIn("one entry for EACH cast member present at the start", extract.SYSTEM)


class Labels(unittest.TestCase):
    def setUp(self):
        self.chars = {c: LIB.character(c) for c in (J, S, G)}
        self.player = LIB.player(P)

    def rel(self, change, label, prev):
        data = {"facts": [], "enters": [], "leaves": [], "state": [], "relationships": [
            {"from": "Jinyun", "to": "Hyun", "mood": "calm", "label": label, "change": change, "major": False,
             "reason": "nothing new"}]}
        res, _ = extract.validate(json.dumps(data), chars=self.chars, player=self.player, present_before=[J, S, G],
                                  reply_speakers={J}, candidates=[], prev_rels={(J, P): prev} if prev else {})
        return res["relationships"][0]

    def test_label_changes_only_with_the_score(self):
        self.assertEqual(self.rel(0, "Commanding", None)["label"], "Commanding")          # first label: taken
        self.assertEqual(self.rel(0, "Observant", {"score": 1, "label": "Strict Mentor"})["label"], "Strict Mentor")
        r = self.rel(1, "Trusted Student", {"score": 1, "label": "Strict Mentor"})
        self.assertEqual((r["score"], r["label"]), (2, "Trusted Student"))
        r = self.rel(1, "Trusted Student", {"score": 5, "label": "Strict Mentor"})     # at the top: no change
        self.assertEqual((r["score"], r["label"]), (5, "Strict Mentor"))

    def test_prompt_shows_feelings_toward_the_player(self):
        p = extract.build_prompt(chars=self.chars, player=self.player, present_ids=[J, S], state={}, candidates=[],
                                 player_text="Hi.", reply_text='Jinyun: "Hm."',
                                 relations={(J, P): {"score": -2, "label": "Wary"}, (S, J): {"score": 3, "label": "X"}})
        self.assertIn("Feelings toward Hyun now:\n- Jinyun: -2, Wary", p)
        self.assertNotIn("X", p.split("Feelings toward Hyun now:")[1].split("Known facts")[0])
        self.assertNotIn("Feelings toward", extract.build_prompt(
            chars=self.chars, player=self.player, present_ids=[J], state={}, candidates=[], player_text="Hi.",
            reply_text='Jinyun: "Hm."'))


# ------------------------------------------------------------------ in a chat
def _out(leaves=(), enters=()):
    return {"facts": [], "enters": list(enters), "leaves": list(leaves), "state": [], "relationships": []}


RULES = {"SOHA_GOES": _out(leaves=["Soha"]), "GWAK_COMES": _out(enters=["Gwak"])}


class InAChat(unittest.TestCase):
    def present(self, s):
        return s.store.state(s.chat_id).get("present")

    def test_model_says_soha_left_but_she_did_not(self):
        s, store, _ = make(replies=['Jinyun: "SOHA_GOES."\nSoha: "I am still here, Teacher."'], rules=RULES)
        run(s.turn("Soha?"))
        drain(s)
        self.assertNotEqual(self.present(s), [J, G])
        self.assertIn(S, self.present(s) or [J, S, G])
        job = [j for j in store.jobs(s.chat_id) if j["message_id"] == reply_ids(s)[-1]][-1]
        self.assertIn("leaves: Soha", job["error"])

    def test_jobs_ask_for_one_relationship_per_present_member(self):
        s, store, llm = make(replies=['Jinyun: "Again."'], rules={})
        seen = []
        orig = s.jr._generate

        def spy(prompt, n, json_schema=None):
            seen.append(json_schema)
            return orig(prompt, n, json_schema=json_schema)
        s.jr._generate = spy
        run(s.turn("Teacher?"))
        drain(s)
        schemas = [x for x in seen if x and "relationships" in x.get("properties", {})]
        self.assertTrue(schemas)
        self.assertEqual(schemas[0]["properties"]["relationships"]["minItems"], len(s.present))


if __name__ == "__main__":
    unittest.main()
