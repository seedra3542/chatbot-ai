import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from server.engine.parser import parse, render_for_prompt  # noqa: E402


def kinds(p):
    return [(s.kind, s.text) for s in p.segments]


class TestParser(unittest.TestCase):
    def test_spec_example(self):
        p = parse("*I lower the sword* I'm done for today. (keep Jinyun strict but not cruel)")
        self.assertEqual(kinds(p), [("direction", "I lower the sword"), ("speech", "I'm done for today."),
                                    ("side_note", "keep Jinyun strict but not cruel")])
        self.assertFalse(p.side_note_only)
        self.assertFalse(p.side_notes[0].once)

    def test_double_star_direction(self):
        self.assertEqual(kinds(parse("**The sun sets.** Hello")), [("direction", "The sun sets."), ("speech", "Hello")])

    def test_side_note_only(self):
        p = parse("(make it start snowing)")
        self.assertTrue(p.side_note_only)
        self.assertEqual(p.story_segments, [])

    def test_several_side_notes_only(self):
        self.assertTrue(parse("  (be gentler)  (make it night) ").side_note_only)

    def test_escaped_brackets(self):
        p = parse(r"I drew a face \(it looks like you\)")
        self.assertEqual(kinds(p), [("speech", "I drew a face (it looks like you)")])

    def test_emoticons_are_text(self):
        for s in ["Hi :)", "I'm sad :(", "nice ;)", "ok :-)", "Hi (: there", "lol x)", "=) yes", "fine :-("]:
            p = parse(s)
            self.assertEqual([x.kind for x in p.segments], ["speech"], s)
            self.assertEqual(p.side_notes, [], s)

    def test_emoticon_inside_side_note(self):
        p = parse("Hello (make it fun ;))")
        self.assertEqual(kinds(p), [("speech", "Hello"), ("side_note", "make it fun ;)")])
        p = parse("(keep it light :) )")
        self.assertEqual(kinds(p), [("side_note", "keep it light :)")])

    def test_lone_brackets(self):
        self.assertEqual(kinds(parse("I think (maybe")), [("speech", "I think (maybe")])
        self.assertEqual(kinds(parse("Hello (")), [("speech", "Hello (")])
        self.assertEqual(kinds(parse("one) two")), [("speech", "one) two")])
        self.assertEqual(kinds(parse("()")), [("speech", "()")])

    def test_unclosed_star(self):
        p = parse("*I wave at Soha")
        self.assertEqual(kinds(p), [("direction", "I wave at Soha")])
        self.assertTrue(p.warnings)
        p = parse("*I wave\nHello there")
        self.assertEqual(kinds(p), [("direction", "I wave"), ("speech", "Hello there")])

    def test_literal_stars(self):
        self.assertEqual(kinds(parse("5 * 3 = 15")), [("speech", "5 * 3 = 15")])
        self.assertEqual(kinds(parse(r"\*not a direction\*")), [("speech", "*not a direction*")])
        self.assertEqual(kinds(parse("wow*")), [("speech", "wow*")])

    def test_mismatched_stars(self):
        self.assertEqual(kinds(parse("**I bow*")), [("direction", "I bow")])

    def test_nested_brackets_in_side_note(self):
        p = parse("(keep him strict (very strict) please)")
        self.assertEqual(kinds(p), [("side_note", "keep him strict (very strict) please")])

    def test_brackets_inside_direction(self):
        p = parse("*I smile (barely)* Fine.")
        self.assertEqual(kinds(p), [("direction", "I smile (barely)"), ("speech", "Fine.")])
        self.assertEqual(p.side_notes, [])

    def test_mixed(self):
        p = parse('"Hello," *I bow* (be nice to me) "Again."')
        self.assertEqual(kinds(p), [("speech", "Hello,"), ("direction", "I bow"), ("side_note", "be nice to me"),
                                    ("speech", "Again.")])

    def test_stutters_unchanged(self):
        for s in ["I-I didn't mean it", "u-uhmm, hello", "a-ah... sorry", "it's well-known"]:
            p = parse(s)
            self.assertEqual(kinds(p), [("speech", s)])
            self.assertFalse(p.cut_off, s)

    def test_cut_off(self):
        for s in ["Wait, I didn't--", "I was going to say—", "*I step forward* Master, I--",
                  '"Listen--"']:
            p = parse(s)
            self.assertTrue(p.cut_off, s)
        self.assertIn("--", parse("Wait, I didn't--").segments[0].text)
        self.assertFalse(parse("Wait-- never mind. *I sit*").cut_off)

    def test_once_notes(self):
        self.assertTrue(parse("(have Gwak appear this time)").side_notes[0].once)
        self.assertTrue(parse("(just this once, make it rain)").side_notes[0].once)
        self.assertFalse(parse("(keep it raining)").side_notes[0].once)

    def test_note_commands(self):
        self.assertEqual(parse("(clear notes)").side_notes[0].action, "clear")
        self.assertEqual(parse("(forget all side notes)").side_notes[0].action, "clear")
        n = parse("(remove note 2)").side_notes[0]
        self.assertEqual((n.action, n.indexes), ("remove", [2]))

    def test_question_notes(self):
        self.assertEqual(parse("(is Soha still injured?)").side_notes[0].action, "ask")
        self.assertEqual(parse("*I wait* (what time is it in the story? )").side_notes[0].action, "ask")
        self.assertEqual(parse("(make it snow)").side_notes[0].action, "add")

    def test_empty_and_whitespace(self):
        self.assertTrue(parse("").empty)
        self.assertTrue(parse("   \n ").empty)
        self.assertTrue(parse("**  **").empty)

    def test_multiline(self):
        p = parse("*I sit down*\nI'm tired.\nReally tired.")
        self.assertEqual(kinds(p), [("direction", "I sit down"), ("speech", "I'm tired."), ("speech", "Really tired.")])

    def test_render(self):
        p = parse("*I lower the sword* I'm done. (be strict)")
        self.assertEqual(render_for_prompt(p, "Hyun"), "*I lower the sword*\n\"I'm done.\"")

    def test_strip_typed_quotes(self):
        self.assertEqual(kinds(parse('"Hello there."')), [("speech", "Hello there.")])


class TestReviewFindings(unittest.TestCase):
    """Regression tests for defects found in the Phase 2 adversarial review."""

    def test_notes_ending_in_8_or_x_close(self):
        for t in ["(she is 8)", "(press x)", "(call him Mr. X)"]:
            p = parse(t)
            self.assertTrue(p.side_note_only, t)
        p = parse("Hello (rate it 8)")
        self.assertEqual(kinds(p), [("speech", "Hello"), ("side_note", "rate it 8")])
        self.assertEqual(kinds(parse("(she is 8) *I wave*")), [("side_note", "she is 8"), ("direction", "I wave")])

    def test_once_false_positives(self):
        for t in ["(she should mention one time she fought a bear)", "(keep it up from now on, not one time only)",
                  "(the next message she sends should be angry from now on)"]:
            self.assertFalse(parse(t).side_notes[0].once, t)

    def test_once_true(self):
        for t in ["(make him angry in your next response)", "(for this response only)", "(do it once)", "(once)",
                  "(right now only)", "(have Gwak appear this time)"]:
            self.assertTrue(parse(t).side_notes[0].once, t)

    def test_command_variants(self):
        for t in ["(clear my notes)", "(reset notes)", "(no more side notes)", "(please clear all notes)"]:
            self.assertEqual(parse(t).side_notes[0].action, "clear", t)
        n = parse("(remove notes 1 and 2)").side_notes[0]
        self.assertEqual((n.action, n.indexes), ("remove", [1, 2]))
        n = parse("(remove the second note)").side_notes[0]
        self.assertEqual((n.action, n.indexes), ("remove", [2]))
        self.assertEqual(parse("(remove the note)").side_notes[0].action, "remove_one")

    def test_polite_requests_are_notes(self):
        for t in ["(could you keep Jinyun strict?)", "(can you make it rain this time?)",
                  "(please stop writing my actions, ok?)"]:
            self.assertEqual(parse(t).side_notes[0].action, "add", t)
        self.assertTrue(parse("(can you make it rain this time?)").side_notes[0].once)

    def test_linear_time(self):
        import time
        t = time.perf_counter()
        parse("(" * 5000)
        parse("*" * 5000)
        self.assertLess(time.perf_counter() - t, 0.5)

    def test_too_long(self):
        self.assertTrue(parse("a" * 7000).too_long)

    def test_unclosed_star_does_not_swallow_note(self):
        p = parse("*I wave at Soha (keep her shy)")
        self.assertEqual(kinds(p), [("direction", "I wave at Soha"), ("side_note", "keep her shy")])


if __name__ == "__main__":
    unittest.main()
