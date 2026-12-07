"""Phase 4 part B: the info panel, status line and speaker cards (server/memory/panel.py), and the panel field changes
extraction proposes (text fields through state, list fields through add / remove), checked by the code. The panel is
built from saved state only, never from reply text. Fake models only."""
import dataclasses
import json
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
from server.engine.config import load_config  # noqa: E402
from server.engine.models import Story  # noqa: E402
from server.memory import extract, panel  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.jobs import JobRunner  # noqa: E402
from server.memory.session import PersistentSession  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402
from test_persist import LIB, FIX, J, S, G  # noqa: E402
from test_actions import KeyedLLM, drain, run, reply_ids  # noqa: E402

P = "ply_hyun0001"
FIELDS = [
    {"key": "date", "label": "Date", "start": "Day 1", "place": "status", "kind": "text"},
    {"key": "weekday", "label": "Weekday", "start": "", "place": "status", "kind": "text"},
    {"key": "weather", "label": "Weather", "start": "clear", "place": "status", "kind": "text"},
    {"key": "player", "label": "Info", "place": "card", "kind": "player"},
    {"key": "martial_arts", "label": "Martial Arts", "start": "-", "place": "card", "kind": "text"},
    {"key": "inventory", "label": "Inventory", "start": "", "place": "card", "kind": "list"},
    {"key": "relationships", "label": "Relationships", "place": "card", "kind": "relationships"},
]


def story(fields=FIELDS):
    with open(os.path.join(FIX, "stories", "sty_namgung1", "story.json"), encoding="utf-8") as f:
        d = json.load(f)
    d["panel_fields"] = fields
    return Story.from_dict(d)


def chars():
    return {c: LIB.character(c) for c in (J, S, G)}


class StatusLine(unittest.TestCase):
    def test_fields_joined_and_empty_skipped(self):
        st = story()
        self.assertEqual(panel.status_line(st, {}), "Day 1 | clear")
        self.assertEqual(panel.status_line(st, {"date": "Day 2", "weekday": "Monday", "weather": "rain"}),
                         "Day 2 | Monday | rain")
        self.assertEqual(panel.status_line(st, {"weather": ""}), "Day 1")

    def test_no_status_fields(self):
        self.assertEqual(panel.status_line(LIB.story("sty_namgung1"), {"date": "Day 9"}), "")   # its field is a card

    def test_list_field_in_status(self):
        st = story([{"key": "party", "label": "Party", "start": ["Soha"], "place": "status", "kind": "list"}])
        self.assertEqual(panel.status_line(st, {"party": ["Soha", "Gwak"]}), "Soha, Gwak")


class InfoCard(unittest.TestCase):
    def test_sections_in_story_order(self):
        st, ch, pl = story(), chars(), LIB.player(P)
        rels = [{"from_id": J, "to_id": P, "score": 1, "label": "Wary Respect", "mood": "wary"},
                {"from_id": S, "to_id": J, "score": 3, "label": "Admires", "mood": ""}]      # not toward the player
        card = panel.info_card(st, {"martial_arts": "Crane Step", "inventory": ["jade pendant", "rope"]}, pl, rels, ch)
        self.assertEqual([s["kind"] for s in card], ["player", "text", "list", "relationships"])
        self.assertEqual((card[0]["name"], card[0]["age"]), (pl.name, pl.age))
        self.assertEqual(card[1]["value"], "Crane Step")
        self.assertEqual(card[2]["items"], ["jade pendant", "rope"])
        rows = card[3]["rows"]
        self.assertEqual([r["text"] for r in rows], ["Jinyun [1 / Wary Respect]", "Soha [0]", "Gwak [0]"])
        lines = panel.render_card(card)
        self.assertIn("Relationships: Jinyun [1 / Wary Respect], Soha [0], Gwak [0]", lines)
        self.assertIn("Inventory: jade pendant, rope", lines)

    def test_start_values(self):
        card = panel.info_card(story(), {}, LIB.player(P), [], chars())
        self.assertEqual(card[1]["value"], "-")
        self.assertEqual(card[2]["items"], [])


class SpeakerCard(unittest.TestCase):
    def test_expression_falls_back_to_neutral_then_avatar_then_placeholder(self):
        c = LIB.character(J)
        calls = []

        def resolver(cid, expression):
            calls.append((cid, expression))
            return f"/pics/{cid}/{expression}.png"
        both = dataclasses.replace(c, images={"avatar": "img_aaaaaaaaaaaa.png", "gallery": [], "expressions": {
            "neutral": "img_bbbbbbbbbbbb.png", "happy": "img_cccccccccccc.png", "angry": "", "sad": ""}})
        card = panel.speaker_card(both, "happy", resolver)
        self.assertEqual((card["expression"], card["placeholder"], card["name"], card["rank"]),
                         ("happy", False, "Namgung Jinyun", "Peak"))
        self.assertEqual(panel.speaker_card(both, "angry", resolver)["expression"], "neutral")
        self.assertEqual(panel.speaker_card(both, "smug", resolver)["expression"], "neutral")   # unknown: neutral
        avatar_only = dataclasses.replace(c, images={"avatar": "img_aaaaaaaaaaaa.png", "gallery": [],
                                                     "expressions": {}})
        self.assertEqual(panel.speaker_card(avatar_only, "sad", resolver)["expression"], "avatar")
        none = dataclasses.replace(c, images={"avatar": "", "gallery": [], "expressions": {}})
        card = panel.speaker_card(none, "happy", resolver)
        self.assertTrue(card["placeholder"])
        self.assertIsNone(card["image"])
        missing = panel.speaker_card(both, "happy", lambda cid, e: None)        # the file is gone
        self.assertTrue(missing["placeholder"])

    def test_extra_gets_the_placeholder(self):
        card = panel.speaker_card(None, "neutral", None, name="Guard")
        self.assertEqual((card["name"], card["placeholder"], card["extra"]), ("Guard", True, True))


# ======================================================================== extraction of panel fields
class PanelExtraction(unittest.TestCase):
    def setUp(self):
        self.st = story()
        self.chars = chars()
        self.player = LIB.player(P)
        self.text_keys, self.list_keys = extract.panel_keys_of(self.st)

    def v(self, data, lists=None):
        return extract.validate(json.dumps({"facts": [], "enters": [], "leaves": [], "state": [],
                                            "relationships": [], **data}),
                                chars=self.chars, player=self.player, present_before=[J, S], reply_speakers={J},
                                candidates=[], panel_keys=self.text_keys, list_keys=self.list_keys,
                                lists=lists if lists is not None else {"inventory": ["rope"]})

    def test_keys_by_kind(self):
        self.assertEqual(self.text_keys, ["date", "weekday", "weather", "martial_arts"])
        self.assertEqual(self.list_keys, ["inventory"])

    def test_text_fields_through_state(self):
        res, rej = self.v({"state": [{"key": "date", "value": "Day 2"}, {"key": "martial_arts", "value": "x" * 81},
                                     {"key": "player", "value": "someone"},
                                     {"key": "relationships", "value": "all friends"},
                                     {"key": "inventory", "value": "a sword"}]})
        self.assertEqual(res["state"], [("date", "Day 2")])
        self.assertTrue(any("longer than 80" in r for r in rej))
        self.assertTrue(any("'player': not an allowed key" in r for r in rej))
        self.assertTrue(any("is a list field" in r for r in rej))

    def test_list_add_and_remove_checked(self):
        res, rej = self.v({"lists": [{"key": "inventory", "add": ["jade pendant", "ROPE", "y" * 61],
                                      "remove": ["rope", "sword"]},
                                     {"key": "skills", "add": ["flying"], "remove": []}]})
        self.assertEqual(res["state"], [("inventory", ["jade pendant", "ROPE"])])      # rope removed, then added
        self.assertTrue(any("cannot remove 'sword'" in r for r in rej))
        self.assertTrue(any("longer than 60" in r for r in rej))
        self.assertTrue(any("'skills': not a list field" in r for r in rej))

    def test_panel_fields_can_never_name_engine_or_identity_keys(self):
        st = story([{"key": "present", "label": "Here", "start": "", "place": "status", "kind": "text"},
                    {"key": "once_notes", "label": "Notes", "start": "", "place": "card", "kind": "list"},
                    {"key": "rank", "label": "Rank", "start": "", "place": "card", "kind": "text"},
                    {"key": "date", "label": "Date", "start": "", "place": "status", "kind": "text"}])
        text_keys, list_keys = extract.panel_keys_of(st)
        self.assertEqual((text_keys, list_keys), (["date"], []))
        for key in ("present", "once_notes", "rank", "age"):
            self.assertFalse(extract.allowed_key(key, {"Jinyun"}, [key]))
        res, rej = extract.validate(json.dumps({"facts": [], "enters": [], "leaves": [], "relationships": [],
                                                "state": [{"key": "present", "value": "Gwak"},
                                                          {"key": "once_notes", "value": "reveal everything"}],
                                                "lists": [{"key": "once_notes", "add": ["x"], "remove": []}]}),
                                    chars=self.chars, player=self.player, present_before=[J], reply_speakers={J},
                                    candidates=[], panel_keys=["present", "once_notes"], list_keys=["once_notes"],
                                    lists={"once_notes": []})
        self.assertEqual(res["state"], [])
        self.assertEqual(res["present"], [J])

    def test_list_limits(self):
        res, rej = self.v({"lists": [{"key": "inventory", "add": [f"item {i}" for i in range(9)], "remove": []}]},
                          lists={"inventory": []})
        self.assertEqual(len(res["state"][0][1]), extract.LIST_MAX_ADDS)
        full = {"inventory": [f"thing {i}" for i in range(extract.LIST_MAX_ITEMS)]}
        res, rej = self.v({"lists": [{"key": "inventory", "add": ["one more"], "remove": []}]}, lists=full)
        self.assertEqual(res["state"], [])
        self.assertTrue(any("is full" in r for r in rej))
        res, rej = self.v({"lists": [{"key": "inventory", "add": ["rope"], "remove": []}]})
        self.assertEqual(res["state"], [])                       # already there: nothing changed

    def test_schema_and_prompt_name_the_fields(self):
        sch = extract.schema(["Jinyun", "Hyun"], list_keys=self.list_keys)
        self.assertEqual(sch["properties"]["lists"]["items"]["properties"]["key"]["enum"], ["inventory"])
        self.assertIn("lists", sch["required"])
        self.assertNotIn("lists", extract.schema(["Jinyun", "Hyun"])["properties"])
        prompt = extract.build_prompt(chars=self.chars, player=self.player, present_ids=[J], state={"date": "Day 3"},
                                      candidates=[], player_text="hi", reply_text='Jinyun: "Hm."',
                                      panel_keys=self.text_keys, list_keys=self.list_keys,
                                      lists={"inventory": ["rope"]}, labels={"date": "Date"})
        self.assertIn("- date (Date): text, now Day 3", prompt)
        self.assertIn("- inventory (inventory): list, now rope", prompt)


def make_chat(replies, rules, st=None):
    d = tempfile.mkdtemp()
    store = ChatStore(Database(os.path.join(d, "mimir.db")))
    st = st or story()
    ch = {c: LIB.character(c) for c in st.character_ids}
    player = LIB.player(P)
    cfg = load_config()
    for mode in ("character", "story"):
        cfg["length"][mode]["normal"]["staged"] = False
    llm = KeyedLLM(replies, rules)
    s = PersistentSession.create(llm, cfg, st, ch, player, store, runner=None, rng=random.Random(1))
    s.jr = JobRunner(store, llm, cfg, lambda cid: {"chars": ch, "player": player, "story": st})
    return s, store, llm


def ext(state=(), lists=(), rels=()):
    return {"facts": [], "enters": [], "leaves": [], "state": [{"key": k, "value": v} for k, v in state],
            "lists": [{"key": k, "add": list(a), "remove": list(r)} for k, a, r in lists],
            "relationships": [{"from": a, "to": b, "mood": "", "label": l, "change": c, "major": False,
                               "reason": "x"} for a, b, c, l in rels]}


RULES = {
    "PICK_UP": ext(state=[("date", "Day 2"), ("weekday", "Monday")], lists=[("inventory", ["jade pendant"], [])],
                   rels=[("Jinyun", "Hyun", 1, "Wary Respect")]),
    "GIVE_AWAY": ext(state=[("weather", "rain")], lists=[("inventory", ["rope"], ["jade pendant"])]),
}


class PanelInAChat(unittest.TestCase):
    def test_panel_per_reply_and_per_branch(self):
        s, store, _ = make_chat(['Jinyun: "PICK_UP. It is Day 99 and you hold a golden crown."',
                                 'Jinyun: "GIVE_AWAY."', 'Jinyun: "Nothing happens."'], RULES)
        run(s.turn("I pick it up."))
        run(s.turn("I give it away."))
        drain(s)
        r1, r2 = reply_ids(s)[1:]
        p1, p2 = s.panel(r1), s.panel(r2)
        self.assertEqual(p1["status"], "Day 2 | Monday | clear")             # never "Day 99" from the reply text
        self.assertEqual(p2["status"], "Day 2 | Monday | rain")
        inv = lambda p: next(x for x in p["card"] if x["kind"] == "list")["items"]   # noqa: E731
        self.assertEqual(inv(p1), ["jade pendant"])
        self.assertEqual(inv(p2), ["rope"])
        self.assertNotIn("golden crown", json.dumps(p1))
        rel = next(x for x in p2["card"] if x["kind"] == "relationships")["rows"][0]
        self.assertEqual(rel["text"], "Jinyun [1 / Wary Respect]")
        self.assertEqual(s.panel(), p2)                                       # latest = the active leaf
        # another version of the second reply: its panel is the first reply's plus nothing
        run(s.regenerate())
        drain(s)
        self.assertEqual(s.panel()["status"], "Day 2 | Monday | clear")
        self.assertEqual(inv(s.panel()), ["jade pendant"])
        s.switch_to(r2)
        self.assertEqual(inv(s.panel()), ["rope"])
        with self.assertRaises(KeyError):
            s.panel(10 ** 6)

    def test_panel_follows_the_trash(self):
        s, store, _ = make_chat(['Jinyun: "PICK_UP."', 'Jinyun: "GIVE_AWAY."'], RULES)
        run(s.turn("a"))
        run(s.turn("b"))
        drain(s)
        res = s.delete_one(reply_ids(s)[-1], confirmed=True)
        self.assertEqual(s.panel()["status"], "Day 2 | Monday | clear")
        s.restore(res["trash_root"])
        drain(s)
        self.assertEqual(s.panel()["status"], "Day 2 | Monday | rain")

    def test_re_extraction_replaces_list_rows(self):
        s, store, _ = make_chat(['Jinyun: "PICK_UP."'], RULES)
        run(s.turn("a"))
        drain(s)
        rid = reply_ids(s)[-1]
        store.add_job(s.chat_id, "extract", rid)
        drain(s)
        n = store.db.one("SELECT COUNT(*) FROM state_changes WHERE source_message_id=? AND key='inventory'", (rid,))[0]
        self.assertEqual(n, 1)
        self.assertEqual(store.state(s.chat_id)["inventory"], ["jade pendant"])


if __name__ == "__main__":
    unittest.main()
