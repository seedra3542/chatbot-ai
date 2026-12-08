"""Phase 4 part B: relationship scores and who is present (enters / leaves). Validation rules, storage, and that both
follow branches, regenerate, the trash, edits, export / import and the database migration. Fake models only."""
import dataclasses
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
from server.memory import db as dbmod, extract  # noqa: E402
from server.memory.db import Database, SCHEMA_VERSION  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402
from test_persist import LIB, J, S, G  # noqa: E402
from test_actions import make, drain, run, reply_ids, user_ids  # noqa: E402

P = "ply_hyun0001"


def rel(frm, to, change, label="Wary Respect", major=False, reason="it happened", mood="wary"):
    return {"from": frm, "to": to, "mood": mood, "label": label, "change": change, "major": major, "reason": reason}


def out(rels=(), enters=None, leaves=None, facts=(), present=None):
    d = {"facts": list(facts), "state": [], "relationships": list(rels)}
    if enters is not None or leaves is not None:
        d["enters"] = list(enters or [])
        d["leaves"] = list(leaves or [])
    if present is not None:
        d["present"] = list(present)
    return d


class Validate(unittest.TestCase):
    def setUp(self):
        self.chars = {c: LIB.character(c) for c in (J, S, G)}
        self.player = LIB.player(P)

    def v(self, data, present=(J, S), speakers=(J,), prev=None):
        return extract.validate(json.dumps(data), chars=self.chars, player=self.player, present_before=list(present),
                                reply_speakers=set(speakers), candidates=[], prev_rels=prev or {})

    # ---------------------------------------------------------------- scores
    def test_score_moves_at_most_one_a_turn(self):
        res, rej = self.v(out([rel("Jinyun", "Hyun", 3)]))
        r = res["relationships"][0]
        self.assertEqual((r["score"], r["change"]), (1, 1))
        self.assertTrue(any("limited to 1" in x for x in rej))
        res, _ = self.v(out([rel("Jinyun", "Hyun", -2)]), prev={(J, P): {"score": 2, "label": "Ally"}})
        self.assertEqual((res["relationships"][0]["score"], res["relationships"][0]["change"]), (1, -1))

    def test_major_with_reason_moves_up_to_three(self):
        res, _ = self.v(out([rel("Jinyun", "Hyun", 3, major=True, reason="Hyun saved his life")]))
        self.assertEqual(res["relationships"][0]["score"], 3)
        res, _ = self.v(out([rel("Jinyun", "Hyun", -5, major=True, reason="a betrayal")]))
        self.assertEqual(res["relationships"][0]["score"], -3)          # even major: at most 3
        res, rej = self.v(out([rel("Jinyun", "Hyun", 3, major=True, reason="   ")]))
        self.assertEqual(res["relationships"][0]["score"], 1)           # no reason: a normal change
        self.assertTrue(any("without a reason" in x for x in rej))

    def test_score_stays_within_minus_five_and_five(self):
        res, _ = self.v(out([rel("Jinyun", "Hyun", 3, major=True, reason="x")]), prev={(J, P): {"score": 4}})
        self.assertEqual((res["relationships"][0]["score"], res["relationships"][0]["change"]), (5, 1))
        res, _ = self.v(out([rel("Jinyun", "Hyun", -1)]), prev={(J, P): {"score": -5}})
        self.assertEqual((res["relationships"][0]["score"], res["relationships"][0]["change"]), (-5, 0))

    def test_bad_change_values_count_as_zero(self):
        for bad in (True, "2", 1.5, None):
            res, _ = self.v(out([rel("Jinyun", "Hyun", bad)]), prev={(J, P): {"score": 2, "label": "Ally"}})
            self.assertEqual(res["relationships"][0]["score"], 2, bad)

    def test_label_short_or_kept(self):
        res, rej = self.v(out([rel("Jinyun", "Hyun", 1, label="A very long label with many words")]),
                          prev={(J, P): {"score": 0, "label": "Student"}})
        self.assertEqual(res["relationships"][0]["label"], "Student")
        self.assertTrue(any("too long" in x for x in rej))
        res, _ = self.v(out([rel("Jinyun", "Hyun", 0, label="")]), prev={(J, P): {"score": 0, "label": "Student"}})
        self.assertEqual(res["relationships"][0]["label"], "Student")
        res, _ = self.v(out([rel("Jinyun", "Hyun", 0, label="  Wary   Respect ")]))
        self.assertEqual(res["relationships"][0]["label"], "Wary Respect")

    def test_only_witnesses_change_their_relationship(self):
        res, rej = self.v(out([rel("Gwak", "Hyun", 1), rel("Soha", "Hyun", 1)]), present=(J, S), speakers=(J,))
        self.assertEqual([r["from"] for r in res["relationships"]], [S])     # Gwak was not there
        self.assertTrue(any("was not there" in x for x in rej))
        res, rej = self.v(out([rel("Hyun", "Jinyun", 1)]))                    # never the player's feelings
        self.assertEqual(res["relationships"], [])

    def test_same_pair_twice_first_counts(self):
        res, rej = self.v(out([rel("Jinyun", "Hyun", 1), rel("Jinyun", "Hyun", -1)]))
        self.assertEqual(len(res["relationships"]), 1)
        self.assertEqual(res["relationships"][0]["change"], 1)

    def test_no_romantic_relationship_with_someone_under_18(self):
        minor = dataclasses.replace(self.chars[S], age=15)
        chars = {**self.chars, S: minor}
        res, rej = extract.validate(json.dumps(out([rel("Jinyun", "Hyun", 1, label="Sweetheart", mood="smitten",
                                                         reason="a kiss", major=True)])),
                                    chars=chars, player=self.player, present_before=[J, S], reply_speakers={J},
                                    candidates=[], prev_rels={(J, P): {"score": 0, "label": "Lover"}})
        r = res["relationships"][0]
        self.assertEqual((r["label"], r["reason"], r["score"]), ("", "", 1))   # no major step without a reason
        self.assertTrue(sum("under 18" in x for x in rej) >= 2)
        res, _ = extract.validate(json.dumps(out([rel("Jinyun", "Hyun", 1, label="Sweetheart", mood="smitten")])),
                                  chars=self.chars, player=self.player, present_before=[J, S], reply_speakers={J},
                                  candidates=[], story_minor=True)
        self.assertEqual(res["relationships"][0]["label"], "")
        res, _ = self.v(out([rel("Jinyun", "Hyun", 1, label="Sweetheart")]))           # adults only: allowed
        self.assertEqual(res["relationships"][0]["label"], "Sweetheart")

    def test_schema_asks_for_score_fields(self):
        sch = extract.schema(["Jinyun", "Soha", "Hyun"], cast_names=["Jinyun", "Soha"])
        item = sch["properties"]["relationships"]["items"]
        self.assertEqual(item["properties"]["change"], {"type": "integer", "minimum": -3, "maximum": 3})
        self.assertIn("major", item["required"])
        self.assertEqual(sch["properties"]["enters"]["items"]["enum"], ["Jinyun", "Soha"])   # never the player
        self.assertIn("enters", sch["required"])
        self.assertIn("leaves", sch["required"])

    # ---------------------------------------------------------------- enters / leaves
    def test_enters_and_leaves(self):
        res, rej = self.v(out(enters=["Gwak"], leaves=["Soha"]), present=(J, S))
        self.assertEqual(res["present"], [J, G])
        self.assertEqual(rej, [])

    def test_only_cast_can_enter_and_only_present_can_leave(self):
        res, rej = self.v(out(enters=["Hyun", "Guard", "Jinyun"], leaves=["Gwak"]), present=(J, S))
        self.assertEqual(res["present"], [J, S])
        self.assertTrue(any("'Hyun' is not a story character" in x for x in rej))
        self.assertTrue(any("'Guard' is not a story character" in x for x in rej))     # extras are not tracked
        self.assertTrue(any("Jinyun was already there" in x for x in rej))
        self.assertTrue(any("Gwak was not there" in x for x in rej))

    def test_everyone_leaving_keeps_the_last_cast(self):
        res, rej = self.v(out(leaves=["Jinyun", "Soha"]), present=(J, S))
        self.assertEqual(res["present"], [J, S])
        self.assertTrue(any("everyone would have left" in x for x in rej))

    def test_enter_and_leave_in_one_exchange(self):
        res, _ = self.v(out(enters=["Gwak"], leaves=["Gwak"]), present=(J,))
        self.assertEqual(res["present"], [J])

    def test_arrival_is_not_a_witness(self):
        res, _ = self.v(out(enters=["Gwak"], facts=[{"text": "Hyun told Jinyun the vault key is under the step.",
                                                     "known_by": ["Jinyun", "Gwak"], "replaces": None,
                                                     "importance": 4}]), present=(J,), speakers=(J,))
        self.assertEqual(res["present"], [J, G])
        self.assertEqual(res["facts"][0]["known_by"], [J])

    def test_phase3_present_list_still_works(self):
        res, _ = self.v(out(present=["Jinyun"]))
        self.assertEqual(res["present"], [J])
        res, _ = self.v(out(present=[]))
        self.assertEqual(res["present"], [J, S])                 # empty while Jinyun spoke: kept


# ======================================================================== in a chat (store, branches, trash)
def rule(rels=(), enters=None, leaves=None):
    names = {J: "Jinyun", S: "Soha", G: "Gwak", P: "Hyun"}
    return out([rel(names[a], names[b], ch, label=lab, major=mj, reason=rs) for a, b, ch, lab, mj, rs in rels],
               enters=enters if enters is not None else [], leaves=leaves if leaves is not None else [])


RULES = {
    "UP_ONE": rule([(J, P, 1, "Wary Respect", False, "Hyun trained hard")]),
    "UP_TWO": rule([(J, P, 2, "Respect", False, "Hyun won")]),                  # capped to +1
    "SAVED": rule([(J, P, 3, "Trusted Student", True, "Hyun saved his life")]),
    "DOWN": rule([(J, P, -1, "Disappointed", False, "Hyun lied")]),
    "GWAK_COMES": rule(enters=["Gwak"]),
    "SOHA_GOES": rule(leaves=["Soha"]),
    "NOTHING": rule(),
}


# Who comes and goes is checked against the text (extract.cast_evidence), so these replies say it
GWAK_COMES_TEXT = '**Elder Gwak steps into the yard.**\nJinyun: "GWAK_COMES."'
SOHA_GOES_TEXT = '**Soha bows and walks out of the yard.**\nJinyun: "SOHA_GOES."'


def score(s, frm=J, to=P):
    for r in s.store.relationships(s.chat_id):
        if (r["from_id"], r["to_id"]) == (frm, to):
            return r["score"], r["label"]
    return 0, ""


def chat(replies):
    s, store, llm = make(replies=replies, rules=RULES)
    return s, store, llm


class ScoresInAChat(unittest.TestCase):
    def test_scores_add_up_turn_by_turn(self):
        s, store, _ = chat(['Jinyun: "UP_ONE."', 'Jinyun: "UP_TWO."', 'Jinyun: "SAVED."', 'Jinyun: "DOWN."'])
        expect = [(1, "Wary Respect"), (2, "Respect"), (5, "Trusted Student"), (4, "Disappointed")]
        for want in expect:
            run(s.turn("Master?"))
            drain(s)
            self.assertEqual(score(s), want)
        rows = store.db.query("SELECT score, score_change FROM relationships WHERE chat_id=? ORDER BY id",
                              (s.chat_id,))
        self.assertEqual([tuple(r) for r in rows], [(1, 1), (2, 1), (5, 3), (4, -1)])

    def test_regenerate_and_switch_branch(self):
        s, store, _ = chat(['Jinyun: "UP_ONE."', 'Jinyun: "SAVED."', 'Jinyun: "DOWN."'])
        run(s.turn("Master?"))
        run(s.turn("Again?"))
        drain(s)
        self.assertEqual(score(s)[0], 4)                     # 1 + 3
        first = reply_ids(s)[-1]
        run(s.regenerate())                                  # the new version: DOWN
        drain(s)
        self.assertEqual(score(s), (0, "Disappointed"))      # 1 - 1 on this branch
        s.switch_to(first)
        self.assertEqual(score(s), (4, "Trusted Student"))

    def test_trash_in_the_middle_takes_back_its_change(self):
        s, store, _ = chat(['Jinyun: "UP_ONE."', 'Jinyun: "SAVED."', 'Jinyun: "UP_ONE."'])
        for _ in range(3):
            run(s.turn("Master?"))
        drain(s)
        self.assertEqual(score(s)[0], 5)                     # 1 + 3 + 1
        middle = user_ids(s)[2]
        res = s.delete_one(middle, confirmed=True)
        self.assertEqual(score(s)[0], 2)                     # 1 + 1: the deleted exchange no longer counts
        s.restore(res["trash_root"])
        drain(s)
        self.assertEqual(score(s)[0], 5)
        s.delete_after(user_ids(s)[2], confirmed=True)
        self.assertEqual(score(s)[0], 1)

    def test_hand_made_row_sets_the_score_then_changes_add(self):
        s, store, _ = chat(['Jinyun: "UP_ONE."'])
        store.add_relationship(s.chat_id, J, P, label="Rival", score=-3)            # by hand: sets -3
        run(s.turn("Master?"))
        drain(s)
        self.assertEqual(score(s), (-2, "Wary Respect"))

    def test_edit_older_message_re_extracts_its_change(self):
        s, store, _ = chat(['Jinyun: "UP_ONE."', 'Jinyun: "NOTHING."'])
        run(s.turn("Master?"))
        run(s.turn("Hm."))
        drain(s)
        self.assertEqual(score(s)[0], 1)
        rid = reply_ids(s)[1]
        run(s.edit_message(rid, 'Jinyun: "DOWN."'))
        drain(s)
        self.assertEqual(score(s), (-1, "Disappointed"))

    def test_extraction_prompt_sees_the_score_through_prev(self):
        # the job passes the branch's current scores to validate: a third +1 needs the earlier two
        s, store, _ = chat(['Jinyun: "UP_ONE."', 'Jinyun: "UP_ONE."', 'Jinyun: "UP_TWO."'])
        for _ in range(3):
            run(s.turn("Master?"))
            drain(s)
        self.assertEqual(score(s)[0], 3)

    def test_export_import_keeps_scores(self):
        s, store, _ = chat(['Jinyun: "UP_ONE."', 'Jinyun: "SAVED."'])
        run(s.turn("Master?"))
        run(s.turn("Again?"))
        drain(s)
        data = json.loads(json.dumps(store.export_chat(s.chat_id)))
        c2 = store.import_chat(data)
        self.assertEqual([r["score"] for r in store.relationships(c2) if r["from_id"] == J], [4])
        self.assertEqual(sorted(r["score_change"] for r in data["relationships"]), [1, 3])

    def test_part4_shows_the_score(self):
        s, store, llm = chat(['Jinyun: "UP_ONE."', 'Jinyun: "x"'])
        run(s.turn("Master?"))
        drain(s)
        run(s.turn("Hm."))
        self.assertIn("Jinyun toward Hyun: wary (+1)", llm.prompts[-1])


class PresentInAChat(unittest.TestCase):
    def present(self, s):
        return s.store.state(s.chat_id).get("present")

    def test_enters_and_leaves_follow_branches(self):
        s, store, _ = chat([GWAK_COMES_TEXT, SOHA_GOES_TEXT, 'Jinyun: "NOTHING."'])
        run(s.turn("Hello."))
        drain(s)
        self.assertEqual(self.present(s), [J, S, G])
        run(s.turn("Soha?"))
        drain(s)
        self.assertEqual(self.present(s), [J, G])
        s._refresh()
        self.assertEqual(s.present, [J, G])
        second = reply_ids(s)[-1]
        run(s.regenerate())                                   # NOTHING: Soha stays on this branch
        drain(s)
        self.assertEqual(self.present(s), [J, S, G])
        s.switch_to(second)
        self.assertEqual(self.present(s), [J, G])
        res = s.delete_one(user_ids(s)[-1], confirmed=True)   # the exchange where Soha left
        self.assertEqual(self.present(s), [J, S, G])
        s.restore(res["trash_root"])
        drain(s)
        self.assertEqual(self.present(s), [J, G])

    def test_present_set_by_hand_on_the_same_exchange_wins(self):
        s, store, _ = chat([GWAK_COMES_TEXT])
        store.add_state(s.chat_id, "present", [J], source_message_id=None)
        s._refresh()
        run(s.turn("Master, alone?"))
        # the player sets the cast after the reply, before its extraction ran: recorded on this exchange's message
        s.set_present([J, S])
        drain(s)                                               # the extraction says Gwak came in
        self.assertEqual(self.present(s), [J, S])
        rid = reply_ids(s)[-1]
        store.add_job(s.chat_id, "extract", rid)               # extracting it again does not change that either
        drain(s)
        self.assertEqual(self.present(s), [J, S])
        self.assertEqual(json.loads(store.db.one("SELECT value FROM state_changes WHERE source_message_id=? AND "
                                                 "key='present'", (rid,))[0]), [J, S])

    def test_extraction_without_a_hand_choice_is_used(self):
        s, store, _ = chat([SOHA_GOES_TEXT])
        run(s.turn("Bye, Soha."))
        drain(s)
        self.assertEqual(self.present(s), [J, G])


class Migration(unittest.TestCase):
    def test_2_to_3_keeps_scores(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "mimir.db")
        conn = sqlite3.connect(path, isolation_level=None)
        for stmt in dbmod._split(dbmod.SCHEMA_V1) + dbmod._split(dbmod.SCHEMA_V2):
            conn.execute(stmt)
        conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '2')")
        conn.execute("INSERT INTO chats(story_id, player_id, title, created, updated) VALUES ('s','p','t',0,0)")
        conn.execute("INSERT INTO messages(chat_id, role, raw_text, created) VALUES (1,'model','x',0)")
        conn.execute("INSERT INTO relationships(chat_id, source_message_id, from_id, to_id, label, score) "
                     "VALUES (1,1,'a','b','Wary',-2)")
        conn.close()
        db = Database(path)
        self.assertEqual(db.version(), SCHEMA_VERSION)
        self.assertGreaterEqual(SCHEMA_VERSION, 3)      # later migrations (schema 4: Phase 5 API) run too
        st = ChatStore(db)
        r = st.relationships(1, active={1})[0]
        self.assertEqual((r["score"], r["label"], r["score_change"]), (-2, "Wary", None))
        db.close()


if __name__ == "__main__":
    unittest.main()
