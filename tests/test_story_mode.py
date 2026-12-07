"""Phase 4 part B, story mode: speaker choice in one generation, extras ("Guard"), secrets only while present, and the
two hooks for the memory side (recall next to the newest message, preparing the next trim). Fake models only."""
import dataclasses
import json
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
from server.engine import content  # noqa: E402
from server.engine.config import load_config  # noqa: E402
from server.engine.engine import Session  # noqa: E402
from server.engine.models import Library, Story  # noqa: E402
from server.engine.output import LineValidator, build_grammar, blocks_to_text  # noqa: E402
from server.engine.prompt import BuiltPrompt  # noqa: E402
from test_engine import FakeLLM, EOS, FIX  # noqa: E402

LIB = Library(FIX)
J, S, G = "chr_jinyun01", "chr_soha0001", "chr_gwak0001"


def session(story_id="sty_namgung1", replies=(), cls=Session, length="normal", story=None):
    st = story or LIB.story(story_id)
    llm = FakeLLM([[(r, EOS)] for r in replies])
    s = cls(llm, load_config(), st, {c: LIB.character(c) for c in st.character_ids}, LIB.player("ply_hyun0001"),
            rng=random.Random(1))
    s.add_opening(st.opening_scene)
    s.length_profile = length
    return s, llm


def run(gen):
    evs = list(gen)
    return [e for e in evs if e.kind == "line"], evs


def story_dict(**kw):
    with open(os.path.join(FIX, "stories", "sty_namgung1", "story.json"), encoding="utf-8") as f:
        d = json.load(f)
    d.update(kw)
    return d


class TestExtrasDefinition(unittest.TestCase):
    def test_default_disable_and_custom(self):
        st = Story.from_dict(story_dict())
        self.assertIsNone(st.extras)
        self.assertEqual(st.extra_labels, list(content.DEFAULT_EXTRAS))
        self.assertNotIn("extras", st.to_dict())                 # the default is never written into the file
        off = Story.from_dict(story_dict(extras=[]))
        self.assertEqual(off.extra_labels, [])
        self.assertEqual(off.to_dict()["extras"], [])
        own = Story.from_dict(story_dict(extras=["Innkeeper", "  Old   Monk ", "Bad:Label", 7, "innkeeper", "x" * 40]))
        self.assertEqual(own.extras, ["Innkeeper", "Old Monk"])
        self.assertEqual(Story.from_dict(own.to_dict()).extras, ["Innkeeper", "Old Monk"])
        self.assertIsNone(Story.from_dict(story_dict(extras="Guard")).extras)   # not a list: the defaults

    def test_never_the_player_or_a_cast_name(self):
        st = Story.from_dict(story_dict(extras=["Guard", "Hyun", "Soha", "Namgung Guard", "Elder", "Baek", "Cook"]))
        chars = {c: LIB.character(c) for c in st.character_ids}
        labels = content.extra_labels(st, chars, LIB.player("ply_hyun0001"))
        self.assertEqual(labels, ["Guard", "Cook"])     # Gwak's full name is "Elder Gwak"; Soha is "Baek Soha"

    def test_character_mode_has_no_extras(self):
        st = LIB.story("sty_jinyun01")
        self.assertEqual(content.extra_labels(st, {J: LIB.character(J)}, LIB.player("ply_hyun0001")), [])
        s, llm = session("sty_jinyun01", replies=['Jinyun: "Again."'])
        run(s.turn("*I bow*"))
        self.assertEqual(s.last_stats["extras"], [])
        self.assertNotIn("Unnamed extras", llm.prompts[-1])


class TestExtrasOutput(unittest.TestCase):
    def v(self, **kw):
        return LineValidator(speakers={"Jinyun": J, "Soha": S}, player_name="Hyun", minors_present=False,
                             extras=["Guard", "Old Woman", "Hyun", "Soha"], **kw)

    def test_validator(self):
        v = self.v()
        self.assertEqual(v.extras, ["Guard", "Old Woman"])        # never the player or a cast name
        chk = v.check('Guard: "Halt. State your business."')
        self.assertTrue(chk.ok)
        self.assertEqual((chk.block.speaker_kind, chk.block.character_id, chk.block.name), ("extra", "", "Guard"))
        self.assertEqual(chk.block.to_dict()["speaker_kind"], "extra")
        self.assertTrue(v.check('Old Woman: "The bridge is out, dear."').ok)
        self.assertEqual(v.check('Soha: "Y-yes!"').block.speaker_kind, "character")
        self.assertFalse(v.check('Hyun: "I am the player."').ok)
        self.assertIn("unknown speaker", v.check('King: "Kneel."').reason)
        self.assertIn("speaker label", v.check('Soha: "Wait, it was the... Guard:"').reason)

    def test_extras_do_not_count_toward_the_speaker_cap(self):
        v = LineValidator(speakers={"Jinyun": J, "Soha": S, "Gwak": G}, player_name="Hyun", minors_present=False,
                          max_speakers=2, extras=["Guard"])
        for line in ('Jinyun: "Up."', 'Guard: "Visitors at the gate."', 'Soha: "I-I will go."'):
            self.assertTrue(v.check(line).ok, line)
        self.assertFalse(v.check('Gwak: "Hohoho!"').ok)

    def test_grammar(self):
        v = self.v()
        g = build_grammar(v.speaker_names(), 6)
        self.assertIn('"Old Woman"', g)
        self.assertIn('"Guard"', g)
        self.assertNotIn('"Hyun"', g)

    def test_session_reply_with_an_extra(self):
        reply = '**A guard runs into the yard.**\nGuard: "Master Jinyun! Riders at the east gate!"\nJinyun: "Go."'
        s, llm = session(replies=[reply])
        lines, _ = run(s.turn("*I bow* Morning."))
        self.assertEqual([e.block.speaker_kind for e in lines if e.block.type == "speech"], ["extra", "character"])
        self.assertEqual(blocks_to_text([e.block for e in lines]), reply)     # visible text and history unchanged
        self.assertEqual(s.history[-1].text, reply)
        self.assertIn("Guard", s.last_stats["extras"])
        self.assertIn("labelled by their role only: Guard, Servant", llm.prompts[-1])

    def test_extras_off_and_in_short_replies(self):
        st = Story.from_dict(story_dict(extras=[]))
        s, llm = session(story=st, replies=['Guard: "Halt."', 'Jinyun: "Up."'])
        lines, _ = run(s.turn("*I bow*"))
        self.assertEqual([e.block.name for e in lines], ["Jinyun"])         # the Guard line was written again
        self.assertNotIn("Unnamed extras", llm.prompts[-1])
        s2, _ = session(replies=['Jinyun: "Up."'], length="short")
        run(s2.turn("*I bow*"))
        self.assertEqual(s2.last_stats["extras"], [])              # short replies keep the 1-2 speaker limit


class TestSpeakers(unittest.TestCase):
    def test_one_generation_everyone_may_speak_addressed_lead(self):
        s, llm = session(replies=['Soha: "I-I am fine... really."\nGwak: "Hohoho! Look at her blush!"\n'
                                  'Jinyun: "Enough. Back to your stances."'])
        lines, _ = run(s.turn("*I turn to Soha* Are you hurt?"))
        self.assertEqual(len(llm.prompts), 1)                      # one request for the whole scene
        self.assertEqual(s.last_stats["allowed_speakers"], ["Gwak", "Jinyun", "Soha"])
        self.assertEqual(s.last_stats["leads"][0], "Soha")
        self.assertIn("Soha", llm.prompts[-1].split("[Now]")[-1].split("Length:")[0])
        # characters talk among themselves, then the scene ends where the player can respond
        self.assertIn("They talk and act among themselves", llm.prompts[-1])
        self.assertIn("End at a moment where Hyun can respond.", llm.prompts[-1])
        self.assertEqual(len(lines), 3)

    def test_focus_carries_over(self):
        s, llm = session(replies=['Soha: "S-sorry..."', 'Soha: "Thank you..."'])
        run(s.turn("*I turn to Soha* Are you hurt?"))
        run(s.turn("*I sit beside her* You don't have to tell me."))
        self.assertEqual(s.last_stats["leads"][0], "Soha")


class TestSecretsFollowPresent(unittest.TestCase):
    SECRET = {J: "losing feeling in his sword hand", S: "letters to her estranged mother",
              G: "340 silver taels"}

    def test_secrets_only_while_present(self):
        s, llm = session(replies=['Jinyun: "Up."', 'Soha: "Hello..."', 'Jinyun: "Again."'])
        s.present = [J]
        run(s.turn("*I bow*"))
        p = llm.prompts[-1]
        self.assertIn(self.SECRET[J], p)
        self.assertNotIn(self.SECRET[S], p)
        self.assertNotIn(self.SECRET[G], p)
        self.assertIn("- Soha: gentle, anxious junior disciple", p)       # only the short description
        s.present = [J, S]                                                # Soha enters
        run(s.turn("*I wave to Soha*"))
        self.assertIn(self.SECRET[S], llm.prompts[-1])
        self.assertNotIn(self.SECRET[G], llm.prompts[-1])
        s.present = [J]                                                   # and leaves again
        run(s.turn("*I bow*"))
        self.assertNotIn(self.SECRET[S], llm.prompts[-1])

    def test_part1_never_holds_secrets(self):
        s, _ = session()
        p1 = s.builder.part1()
        for secret in self.SECRET.values():
            self.assertNotIn(secret, p1)


class NearSession(Session):
    near = ""
    after = None

    def _near_newest(self, newest):
        self.seen_newest = newest
        return self.near

    def _after_reply(self, bp):
        self.after_calls = getattr(self, "after_calls", []) + [bp]
        if self.after:
            raise self.after


class TestHooks(unittest.TestCase):
    def test_default_adds_nothing(self):
        s, llm = session(replies=['Jinyun: "Up."'])
        run(s.turn("*I bow*"))
        self.assertNotIn("[Remember", llm.prompts[-1])
        self.assertFalse(s.last_stats["near_newest"])

    def test_near_newest_goes_after_the_message_before_the_reminder(self):
        s, llm = session(replies=['Jinyun: "Up."'], cls=NearSession)
        s.near = "Hyun has a younger sister named Mirae."
        run(s.turn("*I bow* Morning. (keep Jinyun strict)"))
        p = llm.prompts[-1]
        tail = '"Morning."\n\n[Remember: Hyun has a younger sister named Mirae.]\n\n[Reminder: follow the side notes'
        self.assertIn(tail, p)
        self.assertTrue(s.seen_newest.startswith("[Hyun]"))
        self.assertNotIn("Mirae", s.history[-2].text)              # never stored in history
        s.near = "[Remember: already bracketed.]"
        s.scripts = None
        llm.scripts.append([('Jinyun: "Again."', EOS)])
        run(s.turn("*I bow again*"))
        self.assertIn('"*I bow again*"'.strip('"') + "\n\n[Remember: already bracketed.]", llm.prompts[-1])

    def test_after_reply_called_once_with_the_built_prompt(self):
        s, _ = session(replies=['Jinyun: "Up."'], cls=NearSession)
        run(s.turn("*I bow*"))
        self.assertEqual(len(s.after_calls), 1)
        self.assertIsInstance(s.after_calls[0], BuiltPrompt)
        self.assertEqual(len(s.history), 4)

    def test_after_reply_not_called_without_a_reply_and_errors_do_not_break_the_turn(self):
        s, _ = session(replies=["garbage\n"] * 10, cls=NearSession)
        run(s.turn("*I bow*"))
        self.assertFalse(getattr(s, "after_calls", []))
        s2, _ = session(replies=['Jinyun: "Up."'], cls=NearSession)
        s2.after = RuntimeError("boom")
        lines, evs = run(s2.turn("*I bow*"))
        self.assertEqual(len(lines), 1)
        self.assertEqual(evs[-1].kind, "done")
        self.assertIn("boom", s2.last_stats["after_reply_error"])


if __name__ == "__main__":
    unittest.main()
