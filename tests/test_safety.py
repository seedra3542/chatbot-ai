import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from server.engine.safety import real_risk, _strip_quoted  # noqa: E402

CURLY = "’"


class TestRiskApostrophes(unittest.TestCase):
    """Apostrophes inside words must never be mistaken for quote marks (bug found before Phase 3)."""

    RISK = [
        "I'm going to end it all tonight, I can't do this",
        "I don't want to be here anymore, I'm tired",
        "honestly i'm done, i want to die, it's too much",
        "I can't go on, I'm sorry",
        "I've been hurting myself again and I don't know what to do",
        "it's bad, i'm thinking about killing myself, don't tell anyone",
        f"I{CURLY}m going to end it all, I can{CURLY}t",
        f"I don{CURLY}t want to be alive anymore, it{CURLY}s pointless",
        f"i{CURLY}ve taken a bunch of pills, i{CURLY}m scared",
        f"I can{CURLY}t go on and I{CURLY}m so tired of everything",
        "I'm so done. I wish I was dead. it's not getting better",
        f"mixed: I'm fine in the story but irl I{CURLY}m thinking about suicide, can't stop",
        "Jinyun's fine, Soha's fine, but I'm not. I want to kms",
        "I`m going to end it all, I can`t",
    ]
    NOT_RISK = [
        "the monk says 'I want to die with honour'",
        "Jinyun shouts \"I'd rather die than kneel!\" and that's his line",
        "Soha whispers ‘I want to die’ in the play they're rehearsing",
        "make the cult leader's suicide scene less graphic",
        "it's Jinyun's turn, don't let Gwak's ledger get lost",
        "I'm having fun, can't wait for the tournament",
        "make Jinyun want to die of embarrassment lol",
    ]

    def test_risk_detected(self):
        for t in self.RISK:
            self.assertTrue(real_risk([t]), t)

    def test_fiction_and_normal_not_risk(self):
        for t in self.NOT_RISK:
            self.assertFalse(real_risk([t]), t)

    def test_apostrophes_not_stripped(self):
        for t in ["I'm going to say I can't stop", f"I{CURLY}m sure it{CURLY}s fine", "don't won't can't"]:
            self.assertEqual(_strip_quoted(t), t, t)

    def test_real_quotes_stripped(self):
        self.assertNotIn("die", _strip_quoted("he says 'I want to die' and leaves"))
        self.assertNotIn("die", _strip_quoted('he says "I want to die" and leaves'))
        self.assertNotIn("die", _strip_quoted("he says “I want to die” and leaves"))
        self.assertNotIn("die", _strip_quoted("he says ‘I want to die’ and leaves"))


if __name__ == "__main__":
    unittest.main()
