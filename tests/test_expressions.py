"""Phase 4 part B: speaker expressions for portraits (server/engine/expressions.py). The test set in
tests/fixtures/expressions.json was written and labelled by hand for testing only (not training data)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from server.engine.expressions import choose_expression, portrait  # noqa: E402
from server.engine.models import Library  # noqa: E402
from server.engine.output import LineValidator, blocks_to_text  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
with open(os.path.join(FIX, "expressions.json"), encoding="utf-8") as _f:
    ITEMS = json.load(_f)["items"]


def accuracy():
    hits = [choose_expression(i["line"], i["context"]) == i["label"] for i in ITEMS]
    return sum(hits) / len(hits)


class TestExpressions(unittest.TestCase):
    def test_test_set(self):
        self.assertGreaterEqual(len(ITEMS), 60)
        self.assertEqual({i["label"] for i in ITEMS}, {"neutral", "happy", "angry", "sad"})
        acc = accuracy()
        print(f"\nexpression accuracy: {acc:.1%} of {len(ITEMS)}", file=sys.stderr)
        self.assertGreaterEqual(acc, 0.80)

    def test_basics(self):
        self.assertEqual(choose_expression('Jinyun: "Put the swords back."'), "neutral")
        self.assertEqual(choose_expression('Gwak: "Hohoho! Wonderful!"'), "happy")
        self.assertEqual(choose_expression('"How dare you."'), "angry")
        self.assertEqual(choose_expression('"I miss you."', "**Tears roll down her cheeks.**"), "sad")
        self.assertEqual(choose_expression('"I\'m not angry."'), "neutral")             # negated cue
        self.assertEqual(choose_expression('"And another thing."', [], previous="angry"), "angry")  # carried over
        self.assertEqual(choose_expression('"And another thing."', [], previous="bogus"), "neutral")

    def test_validator_sets_it_without_changing_text(self):
        v = LineValidator(speakers={"Soha": "chr_soha0001", "Jinyun": "chr_jinyun01"}, player_name="Hyun",
                          minors_present=False)
        lines = ["**Tears roll down Soha's cheeks.**", 'Soha: "I-I\'m sorry..."', 'Soha: "It was my fault."',
                 'Jinyun: "Up. Again."', "**Jinyun glares at the gate.**", 'Jinyun: "Who is there?"']
        blocks = [v.check(l).block for l in lines]
        self.assertEqual([b.expression for b in blocks if b.type == "speech"], ["sad", "sad", "neutral", "angry"])
        self.assertEqual(blocks_to_text(blocks), "\n".join(lines))
        self.assertEqual(blocks[1].to_dict()["expression"], "sad")
        self.assertNotIn("expression", blocks[0].to_dict())

    def test_portrait_fallbacks(self):
        c = Library(os.path.join(FIX, "userdata")).character("chr_soha0001")
        c.images = {"avatar": "img_aaaaaaaaaaaa.png", "expressions": {"neutral": "img_bbbbbbbbbbbb.png",
                                                                        "happy": "img_cccccccccccc.png", "sad": ""}}
        self.assertEqual(portrait(c, "happy")["image"], "img_cccccccccccc.png")
        self.assertEqual(portrait(c, "sad"), {"image": "img_bbbbbbbbbbbb.png", "expression": "neutral",
                                              "placeholder": False})
        self.assertEqual(portrait(c, "sad", chat_avatar="img_dddddddddddd.png")["image"], "img_dddddddddddd.png")
        c.images = {"avatar": "img_aaaaaaaaaaaa.png", "expressions": {}}
        self.assertEqual(portrait(c, "angry")["image"], "img_aaaaaaaaaaaa.png")
        c.images = {}
        self.assertTrue(portrait(c, "angry")["placeholder"])
        self.assertTrue(portrait(None, "happy", speaker_kind="extra")["placeholder"])


if __name__ == "__main__":
    unittest.main()
