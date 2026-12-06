import os
import random
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from server.engine import variety  # noqa: E402
from server.engine.models import Library  # noqa: E402
from server.engine.output import LineValidator  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "userdata")
LIB = Library(FIX)
STORY = LIB.story("sty_namgung1")
CHARS = {c: LIB.character(c) for c in STORY.character_ids}
J, S, G = "chr_jinyun01", "chr_soha0001", "chr_gwak0001"


class TestAddressed(unittest.TestCase):
    def test_by_name_and_role(self):
        cases = {"Soha, how's your shoulder?": [S], "Master, can we spar?": [J], "Elder, is the family rich?": [G],
                 "*I look at Jinyun and Gwak*": [J, G], "*I sit down*": []}
        for text, want in cases.items():
            hit, _ = variety.addressed(text, CHARS, STORY)
            self.assertEqual(sorted(hit), sorted(want), text)

    def test_group(self):
        self.assertTrue(variety.addressed("Morning, everyone.", CHARS, STORY)[1])


class TestChooseSpeakers(unittest.TestCase):
    def test_one_or_two(self):
        rng = random.Random(3)
        counts = []
        for i in range(200):
            ch, _ = variety.choose_speakers(list(CHARS), CHARS, STORY, "*I sit down*", [["Jinyun", "Soha", "Gwak"]], rng)
            self.assertTrue(1 <= len(ch) <= 2)
            counts.append(len(ch))
        self.assertGreater(counts.count(1), counts.count(2))  # usually one

    def test_addressed_first(self):
        rng = random.Random(1)
        for _ in range(50):
            self.assertEqual(variety.choose_speakers(list(CHARS), CHARS, STORY, "Soha, are you hurt?", [], rng)[0][0], S)

    def test_quiet_character_preferred(self):
        rng = random.Random(2)
        recent = [["Jinyun", "Gwak"], ["Jinyun"], ["Gwak", "Jinyun"]]
        picks = [variety.choose_speakers(list(CHARS), CHARS, STORY, "*I wait*", recent, rng)[0][0] for _ in range(50)]
        self.assertEqual(set(picks), {S})


class TestFocus(unittest.TestCase):
    def test_focus_carries_over(self):
        rng = random.Random(4)
        ch, focus = variety.choose_speakers(list(CHARS), CHARS, STORY, "*I find Soha crying*", [], rng)
        self.assertEqual(focus, [S])
        for _ in range(30):
            ch, focus2 = variety.choose_speakers(list(CHARS), CHARS, STORY, "*I sit beside her* You don't have to "
                                                 "tell me.", [["Soha"]], rng, focus=focus)
            self.assertEqual(ch[0], S)
            self.assertEqual(focus2, [S])

    def test_new_address_moves_focus(self):
        rng = random.Random(4)
        ch, focus = variety.choose_speakers(list(CHARS), CHARS, STORY, "Master, what now?", [], rng, focus=[S])
        self.assertEqual((ch[0], focus), (J, [J]))


class TestOverused(unittest.TestCase):
    def test_finds_catchphrases(self):
        replies = ['**Gwak laughs.**\nGwak: "Hohoho! Good morning, little one!"',
                   'Soha: "S-senior brother..."\nGwak: "Hohoho! Coins, little one!"',
                   'Jinyun: "Focus."\nGwak: "Hohoho, little one, the ledger!"',
                   'Soha: "S-senior brother, please..."']
        got = variety.overused_phrases(replies, names=["Jinyun", "Soha", "Gwak"])
        self.assertIn("hohoho", " ".join(got))
        self.assertIn("little one", got)
        self.assertNotIn("gwak", " ".join(got))

    def test_needs_three_replies(self):
        self.assertEqual(variety.overused_phrases(["a b c", "a b c"]), [])

    def test_shape_hint(self):
        self.assertIn("spoken line", variety.shape_hint(["**a**\nX: \"b\"", "**c**", "**d**\nX: \"e\""]))
        self.assertEqual(variety.shape_hint(["**a**", 'X: "b"', "**c**"]), "")


class TestNarrationComplete(unittest.TestCase):
    def test_mid_sentence_rejected(self):
        v = LineValidator(speakers={"Jinyun": J}, player_name="Hyun", minors_present=False)
        self.assertFalse(v.check("**The rhythmic**").ok)
        for ok in ["**Silence.**", "**He waits…**", '**A voice calls, "Hyun!"**', "**The bell rings--**"]:
            self.assertTrue(v.check(ok).ok, ok)


class TestSpeakerCap(unittest.TestCase):
    def test_third_speaker_rejected(self):
        v = LineValidator(speakers={"Jinyun": J, "Soha": S, "Gwak": G}, player_name="Hyun", minors_present=False,
                          max_speakers=2)
        self.assertTrue(v.check('Jinyun: "Up."').ok)
        self.assertTrue(v.check('Soha: "S-sorry..."').ok)
        self.assertFalse(v.check('Gwak: "Hohoho!"').ok)
        self.assertEqual(set(v.speakers), {"Jinyun", "Soha"})  # the grammar is narrowed for the retry
        self.assertTrue(v.check('Jinyun: "Again."').ok)


class TestPadding(unittest.TestCase):
    def test_short_runs_rejected_in_long_replies(self):
        v = LineValidator(speakers={"Jinyun": J, "Soha": S}, player_name="Hyun", minors_present=False,
                          no_short_runs=True)
        self.assertTrue(v.check('Jinyun: "Speak."').ok)
        self.assertFalse(v.check('Jinyun: "Attend."').ok)
        self.assertTrue(v.check("**The messenger unrolls the scroll, the parchment rustling softly.**").ok)
        self.assertTrue(v.check('Soha: "Oh..."').ok)

    def test_short_runs_fine_in_short_replies(self):
        v = LineValidator(speakers={"Jinyun": J}, player_name="Hyun", minors_present=False)
        self.assertTrue(v.check('Jinyun: "Up."').ok)
        self.assertTrue(v.check('Jinyun: "Again."').ok)


class TestPronounAgency(unittest.TestCase):
    def test_sentence_initial_he_is_the_npc(self):
        from server.engine.output import writes_player
        for t in ["He glances at Hyun's trembling legs.", "He turns toward Hyun, eyes narrowing.", "He watches Hyun closely."]:
            self.assertEqual(writes_player(t, "Hyun", other_names=("Jinyun",)), "", t)

    def test_linked_pronoun_after_player_caught(self):
        from server.engine.output import writes_player
        for t in ["Hyun's stubborn endurance is tested as he attempts the movement, stumbling slightly.",
                  "Hyun's exertion is visible as he strains to hold the stance."]:
            self.assertTrue(writes_player(t, "Hyun", other_names=("Jinyun",)), t)


class TestMetaLines(unittest.TestCase):
    def test_meta_rejected(self):
        for line in ["**I need to know what Hyun's immediate reaction is to Jinyun's command to begin.**",
                     "(If the user acts, I will continue the scene)",
                     "(This is a very long scene, I need to make sure I've hit all the requirements.)",
                     "(Noted.)"]:
            v = LineValidator(speakers={"Jinyun": J}, player_name="Hyun", minors_present=False)
            self.assertFalse(v.check(line).ok, line)

    def test_normal_lines_allowed(self):
        for line in ["**Jinyun waits for Hyun's response to his challenge.**", "(Is Soha still injured?)",
                     "**The rain starts to tap softly against the eaves.**", "**The scene in the yard turns quiet.**"]:
            v = LineValidator(speakers={"Jinyun": J}, player_name="Hyun", minors_present=False)
            self.assertTrue(v.check(line).ok, line)


if __name__ == "__main__":
    unittest.main()
