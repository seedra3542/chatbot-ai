"""Phase 4 message actions and rollback: trash (delete one / delete after / restore / purge), continue, swipe, branch,
pin, rate, resend, stop. Every test checks that memories, state, relationships (with score), side notes and summaries
are right on every branch. Fake models only (no GPU); background jobs are run synchronously with drain()."""
import json
import os
import random
import re
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
from server.engine.config import load_config  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402
from server.memory.session import PersistentSession  # noqa: E402
from server.memory.jobs import JobRunner  # noqa: E402
from test_persist import FakeLLM, LIB, EOS, J, S, G  # noqa: E402

DAY = 86400


class KeyedLLM(FakeLLM):
    """Chat requests: the next scripted reply. Extraction requests: the rule whose marker appears in the newest
    exchange (so the result does not depend on job order). Summary requests: a summary naming the markers it saw."""

    def __init__(self, replies=(), rules=None):
        super().__init__(replies)
        self.rules = rules or {}
        self.gate = None                       # threading.Event: chat streams wait on it after their first piece

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        if json_schema is not None:
            ex = prompt.split("Newest exchange:", 1)[-1]
            out = {"facts": [], "present": ["Jinyun", "Soha", "Gwak"], "state": [], "relationships": []}
            hits = sorted((ex.index(m), m) for m in self.rules if m in ex)      # the earliest marker wins
            if hits:
                rule = self.rules[hits[0][1]]
                out = rule(prompt) if callable(rule) else rule
            yield json.dumps(out), None
            yield "", EOS
            return
        if slot == 1:
            seen = sorted(m for m in self.rules if m in prompt.split("Newer events to add:", 1)[-1])
            yield "Summary: " + ", ".join(seen), None
            yield "", EOS
            return
        self.prompts.append(prompt)
        r = self.replies.pop(0) if self.replies else 'Jinyun: "Again."'
        if self.gate is None:
            yield r, EOS
            return
        lines = r.split("\n")
        yield lines[0] + "\n", None
        self.gate.wait(5)
        for ln in lines[1:]:
            yield ln + "\n", None
        yield "", EOS


def fact(text, who=("Jinyun",), importance=4, replaces=None, present=("Jinyun", "Soha", "Gwak"), state=(),
         rels=()):
    def rule(prompt):
        rep = None
        if replaces:
            for mid, t in re.findall(r"^\[(\d+)\] (.*)$", prompt.split("Known facts:", 1)[-1].split("Newest exchange:")[0],
                                     re.M):
                if replaces in t:
                    rep = int(mid)
        return {"facts": [{"text": text, "known_by": list(who), "replaces": rep, "importance": importance}],
                "present": list(present), "state": [{"key": k, "value": v} for k, v in state],
                "relationships": [{"from": a, "to": b, "mood": m, "label": l, "reason": "it happened"}
                                  for a, b, m, l in rels]}
    return rule


RULES = {
    "MARK_A": fact("The east gate password is plum rain.", state=[("location", "the yard")],
                   rels=[("Jinyun", "Hyun", "stern", "Student")]),
    "MARK_B": fact("The east gate password is now iron moon.", replaces="plum rain",
                   state=[("location", "the well")], rels=[("Soha", "Hyun", "warm", "Friend")]),
    "MARK_C": fact("The east gate password is now jade wind.", replaces="iron moon", state=[("weather", "rain")]),
    "MARK_D": fact("Gwak hides 340 silver taels under the steps.", who=("Gwak",)),
    "MARK_X": fact("Soha's sword is called Frost Wren.", who=("Soha",), state=[("location", "the gate")]),
}


def make(replies=(), rules=RULES, story="sty_namgung1", settings=None):
    d = tempfile.mkdtemp()
    db = Database(os.path.join(d, "mimir.db"))
    store = ChatStore(db)
    st = LIB.story(story)
    chars = {c: LIB.character(c) for c in st.character_ids}
    player = LIB.player("ply_hyun0001")
    cfg = load_config()
    for mode in ("character", "story"):
        cfg["length"][mode]["normal"]["staged"] = False
    llm = KeyedLLM(replies, rules)
    jr = JobRunner(store, llm, cfg, lambda cid: {"chars": chars, "player": player, "story": st})
    s = PersistentSession.create(llm, cfg, st, chars, player, store, runner=None, rng=random.Random(1),
                                 settings=settings)
    s.jr = jr
    return s, store, llm


def drain(s):
    """Run every pending background job now (extraction and summaries), in order."""
    while True:
        job = s.store.next_job()
        if not job:
            return
        s.jr._run(job)


def run(gen):
    return list(gen)


def lines(evs):
    return [e for e in evs if e.kind == "line"]


def snap(s):
    """What counts on the active branch right now."""
    st = s.store.state(s.chat_id)
    return {
        "memories": sorted(m["text"] for m in s.store.memories(s.chat_id)),
        "state": {k: st[k] for k in ("location", "weather", "present") if k in st},
        "rels": sorted((r["from_id"], r["to_id"], r["label"], r["score"]) for r in s.store.relationships(s.chat_id)),
        "notes": [n["text"] for n in s.notes()],
        "summary": (s.store.summary_for(s.chat_id) or {}).get("text"),
    }


def reply_ids(s):
    return [m["id"] for m in s.store.path(s.chat_id) if m["role"] == "model"]


def user_ids(s):
    return [m["id"] for m in s.store.path(s.chat_id) if m["role"] == "user"]


class ThreeExchanges(unittest.TestCase):
    """A chat of: opening, A (plum rain), B (iron moon, replaces A), C (jade wind, replaces B) + side note in B."""

    def setUp(self):
        self.s, self.store, self.llm = make(replies=[
            'Jinyun: "MARK_A. The password is plum rain."',
            'Jinyun: "MARK_B. The password changed to iron moon."',
            'Jinyun: "MARK_C. The password is now jade wind."',
        ])
        s = self.s
        run(s.turn("Master, the password?"))
        run(s.turn("Did it change? (keep Jinyun strict)"))
        run(s.turn("And now?"))
        drain(s)
        self.rA, self.rB, self.rC = reply_ids(s)[1:]
        self.uA, self.uB, self.uC = user_ids(s)[1:]
        # a relationship score row by hand on B's reply (score is Part B logic; storage must follow branches)
        self.store.add_relationship(s.chat_id, G, "ply_hyun0001", label="Wary", score=-2, source_message_id=self.rB)
        self.store.add_summary(s.chat_id, self.rC, "summary up to C")
        self.full = snap(s)

    def test_baseline(self):
        self.assertEqual(self.full["memories"], ["The east gate password is now jade wind."])
        self.assertEqual(self.full["state"]["location"], "the well")
        self.assertEqual(self.full["state"]["weather"], "rain")
        self.assertIn((G, "ply_hyun0001", "Wary", -2), self.full["rels"])
        self.assertEqual(self.full["notes"], ["keep Jinyun strict"])
        self.assertEqual(self.full["summary"], "summary up to C")

    # ---------------------------------------------------------------- confirmation
    def test_delete_without_confirmation_never_deletes(self):
        before = [m["id"] for m in self.store.path(self.s.chat_id)]
        for fn in (self.s.delete_one, self.s.delete_after, self.s.delete_from):
            res = fn(self.uB)
            self.assertFalse(res["done"])
            self.assertTrue(res["needs_confirmation"])
        self.assertEqual([m["id"] for m in self.store.path(self.s.chat_id)], before)
        self.assertEqual(self.s.trash(), [])
        self.assertIsNone(self.store.db.one("SELECT 1 FROM messages WHERE deleted_at IS NOT NULL"))
        self.assertEqual(snap(self.s), self.full)

    # ---------------------------------------------------------------- delete one (older exchange)
    def test_delete_one_older_exchange_and_restore(self):
        s = self.s
        path_before = [m["id"] for m in self.store.path(s.chat_id)]
        res = s.delete_one(self.rB, confirmed=True)
        self.assertTrue(res["done"])
        self.assertEqual(res["trash_root"], self.uB)
        self.assertEqual(sorted(res["ids"]), sorted([self.uB, self.rB]))
        # C was attached to A's reply: the story is A, C
        self.assertEqual(reply_ids(s)[1:], [self.rA, self.rC])
        self.assertEqual(self.store.message(self.uC)["parent_id"], self.rA)
        got = snap(s)
        # C still replaces A through the deleted B (A <- B <- C): plum rain must not come back
        self.assertEqual(got["memories"], ["The east gate password is now jade wind."])
        self.assertEqual(got["state"]["location"], "the yard")           # B's location no longer counts
        self.assertNotIn((G, "ply_hyun0001", "Wary", -2), got["rels"])    # B's relationship row (score) is gone
        self.assertEqual(got["notes"], [])                                # B's side note is gone
        self.assertIsNone(got["summary"])                                 # the summary after B was dropped ...
        self.assertTrue([j for j in self.store.jobs(s.chat_id, "pending")
                         if j["type"] == "summary" and j["message_id"] == self.rC])   # ... and queued again
        self.assertFalse([j for j in self.store.jobs(s.chat_id, "pending") if j["type"] == "extract"])  # no re-extract
        self.assertEqual(s.side_notes, [])
        # the trash lists it
        tr = s.trash()
        self.assertEqual([(t["trash_root"], t["kind"], t["count"]) for t in tr], [(self.uB, "one", 2)])
        self.assertIn("Did it change?", tr[0]["preview"])
        drain(s)                                                          # rebuild the summary without B
        self.assertEqual(snap(s)["summary"], "Summary: MARK_A, MARK_C")
        # restore: everything comes back exactly
        r = s.restore(self.uB)
        self.assertEqual(sorted(r["ids"]), sorted([self.uB, self.rB]))
        self.assertEqual([m["id"] for m in self.store.path(s.chat_id)], path_before)
        self.assertEqual(self.store.message(self.uC)["parent_id"], self.rB)
        self.assertNotIn("trash", self.store.message(self.uB)["meta"])
        got = snap(s)
        self.assertEqual(got["memories"], self.full["memories"])
        self.assertEqual(got["state"], self.full["state"])
        self.assertEqual(got["rels"], self.full["rels"])
        self.assertEqual(got["notes"], self.full["notes"])
        self.assertIsNone(got["summary"])                                 # the summary without B is wrong again
        self.assertIn(self.rC, r["summaries"])
        drain(s)
        self.assertEqual(snap(s)["summary"], "Summary: MARK_A, MARK_B, MARK_C")
        self.assertEqual(s.trash(), [])

    def test_delete_one_player_message_takes_its_reply(self):
        res = self.s.delete_one(self.uA, confirmed=True)
        self.assertEqual(sorted(res["ids"]), sorted([self.uA, self.rA]))
        got = snap(self.s)
        # B replaced A's fact, C replaced B's: only jade wind, never plum rain
        self.assertEqual(got["memories"], ["The east gate password is now jade wind."])
        self.assertNotIn((J, "ply_hyun0001", "Student", 0), got["rels"])
        self.assertEqual([m["role"] for m in self.store.path(self.s.chat_id)],
                         ["user", "model", "user", "model", "user", "model"])

    # ---------------------------------------------------------------- delete one (latest reply)
    def test_delete_latest_reply_keeps_player_message(self):
        s = self.s
        res = s.delete_one(self.rC, confirmed=True)
        self.assertEqual(res["ids"], [self.rC])
        self.assertEqual(self.store.chat(s.chat_id)["active_message_id"], self.uC)
        self.assertEqual(s.dangling_user["id"], self.uC)                  # unfinished: /resume can answer it
        got = snap(s)
        self.assertEqual(got["memories"], ["The east gate password is now iron moon."])
        self.assertNotIn("weather", got["state"])
        self.llm.replies.append('Jinyun: "MARK_X. Your sword is Frost Wren."')
        evs = run(s.resume_dangling())
        self.assertTrue(lines(evs))
        drain(s)
        self.assertIn("Soha's sword is called Frost Wren.", snap(s)["memories"])
        # the next player message never follows another player message
        roles = [m["role"] for m in self.store.path(s.chat_id)]
        self.assertFalse(any(a == b == "user" for a, b in zip(roles, roles[1:])))
        s.restore(self.rC)                       # the old reply comes back as a version beside the new one
        sibs = [x["id"] for x in self.store.siblings(self.rC)]
        self.assertEqual(len(sibs), 2)

    def test_new_message_after_deleted_latest_reply_is_not_doubled(self):
        s = self.s
        s.delete_one(self.rC, confirmed=True)
        self.llm.replies.append('Jinyun: "Fine."')
        run(s.turn("Never mind."))
        roles = [m["role"] for m in self.store.path(s.chat_id)]
        self.assertFalse(any(a == b == "user" for a, b in zip(roles, roles[1:])))

    # ---------------------------------------------------------------- delete from here on
    def test_delete_after_and_restore_on_every_branch(self):
        s = self.s
        # a second branch: regenerate C
        self.llm.replies.append('Jinyun: "MARK_D. Gwak hides silver."')
        run(s.regenerate())
        drain(s)
        rC2 = reply_ids(s)[-1]
        branch2 = snap(s)
        self.assertIn("Gwak hides 340 silver taels under the steps.", branch2["memories"])
        self.assertEqual(branch2["memories"].count("The east gate password is now iron moon."), 1)
        res = s.delete_after(self.uB, confirmed=True)
        self.assertEqual(sorted(res["ids"]), sorted([self.uB, self.rB, self.uC, self.rC, rC2]))
        self.assertEqual(self.store.chat(s.chat_id)["active_message_id"], self.rA)
        got = snap(s)
        self.assertEqual(got["memories"], ["The east gate password is plum rain."])
        self.assertEqual(got["state"]["location"], "the yard")
        self.assertEqual(got["notes"], [])
        self.assertIsNone(got["summary"])
        # nothing of B or C is reachable
        self.assertEqual(self.store.children(self.rA), [])
        self.assertEqual(self.store.siblings(rC2), [])
        self.assertEqual(self.store.path(s.chat_id, rC2), [])
        with self.assertRaises(ValueError):
            s.switch_to(rC2)
        # restore: both branches come back, the active one too
        s.restore(self.uB)
        self.assertEqual(self.store.chat(s.chat_id)["active_message_id"], rC2)
        self.assertEqual(snap(s), branch2)
        s.switch_to(self.rC)
        self.assertEqual(snap(s), self.full)

    def test_restore_does_not_steal_the_branch_I_moved_to(self):
        s = self.s
        s.delete_after(self.uC, confirmed=True)
        self.llm.replies.append('Jinyun: "Something else."')
        run(s.turn("Something else then."))
        newleaf = self.store.chat(s.chat_id)["active_message_id"]
        s.restore(self.uC)
        self.assertEqual(self.store.chat(s.chat_id)["active_message_id"], newleaf)
        s.switch_to(self.rC)
        self.assertEqual(snap(s), self.full)

    def test_nested_deletions_restore_in_order(self):
        s = self.s
        s.delete_one(self.uC, confirmed=True)      # the latest exchange (not the latest reply alone)
        s.delete_after(self.uB, confirmed=True)
        self.assertEqual(len(s.trash()), 2)
        s.restore(self.uC)                         # its parent (B) is in the trash too: B comes back first
        self.assertEqual(s.trash(), [])
        s.switch_to(self.rC)
        self.assertEqual(snap(s), self.full)

    def test_purge_after_30_days(self):
        s = self.s
        res = s.delete_one(self.rB, confirmed=True)
        t = self.store.message(self.uB)["deleted_at"]
        self.assertEqual(self.store.purge_trash(now=t + 29 * DAY), 0)       # not yet
        self.assertEqual(len(s.trash()), 1)
        n = s.purge_trash(now=t + 31 * DAY)
        self.assertEqual(n, 2)
        for i in res["ids"]:
            self.assertIsNone(self.store.message(i))
        self.assertEqual(s.trash(), [])
        # derived data of B is really gone, and C still replaces A (re-linked over the purged B)
        self.assertFalse(self.store.db.one("SELECT 1 FROM memories WHERE text LIKE '%iron moon%'"))
        self.assertFalse(self.store.db.one("SELECT 1 FROM relationships WHERE score=-2"))
        self.assertEqual(snap(s)["memories"], ["The east gate password is now jade wind."])
        self.assertEqual(reply_ids(s)[1:], [self.rA, self.rC])
        with self.assertRaises(KeyError):
            s.restore(self.uB)                                            # gone for good

    def test_purge_runs_when_a_session_starts(self):
        s = self.s
        s.delete_after(self.uC, confirmed=True)
        with self.store.db.transaction() as c:
            c.execute("UPDATE messages SET deleted_at=deleted_at-31*86400 WHERE deleted_at IS NOT NULL")
        PersistentSession(self.llm, s.cfg, s.story, s.chars, s.player, self.store, s.chat_id)
        self.assertIsNone(self.store.message(self.uC))

    def test_purge_includes_a_later_deletion_below_it(self):
        s = self.s
        s.delete_after(self.uC, confirmed=True)                 # a deletion below B (recent) ...
        s.delete_after(self.uB, confirmed=True)                 # ... then B itself, which we make old
        with self.store.db.transaction() as c:
            c.execute("UPDATE messages SET deleted_at=0 WHERE trash_root=?", (self.uB,))
        self.assertEqual(self.store.purge_trash(now=40 * DAY), 4)     # B's rows and C's rows below them
        for i in (self.uB, self.rB, self.uC, self.rC):
            self.assertIsNone(self.store.message(i))
        self.assertEqual(s.trash(), [])
        self.assertEqual(snap(s)["memories"], ["The east gate password is plum rain."])

    # ---------------------------------------------------------------- edits
    def test_edit_older_player_message_recomputes_on_every_branch(self):
        s = self.s
        # branch 2 from A: another B
        s.branch_from(self.rA)
        self.llm.replies.append('Soha: "MARK_X. My sword is Frost Wren."')
        run(s.turn("Soha, what is your sword called?"))
        drain(s)
        other = snap(s)
        self.assertEqual(sorted(other["memories"]),
                         ["Soha's sword is called Frost Wren.", "The east gate password is plum rain."])
        s.switch_to(self.rC)
        # edit A's player message in place (A is shared by both branches)
        run(s.edit_message(self.uA, "Master, what is the password? MARK_D"))
        self.assertEqual(self.store.versions(self.uA)[0]["old_text"], "Master, the password?")
        drain(s)
        got = snap(s)
        # A now extracts the Gwak fact (the marker is in the player's text); B and C keep theirs
        self.assertIn("Gwak hides 340 silver taels under the steps.", got["memories"])
        self.assertIn("The east gate password is now jade wind.", got["memories"])
        self.assertEqual(got["notes"], ["keep Jinyun strict"])
        s.switch_to(reply_ids_of_branch(s, other))
        got2 = snap(s)
        self.assertIn("Soha's sword is called Frost Wren.", got2["memories"])
        self.assertIn("Gwak hides 340 silver taels under the steps.", got2["memories"])
        self.assertNotIn("The east gate password is plum rain.", got2["memories"])

    def test_edit_latest_reply_is_a_version_and_swipe_restores(self):
        s = self.s
        run(s.edit_message(self.rC, 'Jinyun: "MARK_D. Gwak is hiding silver."'))
        drain(s)
        new = reply_ids(s)[-1]
        self.assertNotEqual(new, self.rC)
        got = snap(s)
        self.assertIn("Gwak hides 340 silver taels under the steps.", got["memories"])
        self.assertIn("The east gate password is now iron moon.", got["memories"])
        r = s.swipe(-1)
        self.assertEqual((r["message_id"], r["index"], r["count"]), (self.rC, 0, 2))
        self.assertEqual(snap(s), self.full)
        r = s.swipe(+1)
        self.assertEqual(r["message_id"], new)
        self.assertEqual(snap(s), got)
        self.assertEqual(s.swipe(+1)["message_id"], new)                  # stops at the last version
        self.assertEqual(s.swipe(index=0)["message_id"], self.rC)
        with self.assertRaises(ValueError):
            s.swipe(index=5)

    def test_branch_from_edited_message(self):
        s = self.s
        run(s.edit_message(self.uB, "Did it change? MARK_X (keep Jinyun strict)"))
        drain(s)
        edited = snap(s)
        self.assertIn("Soha's sword is called Frost Wren.", edited["memories"])
        self.assertEqual(edited["notes"], ["keep Jinyun strict"])
        target = s.branch_from(self.uB)                  # the next message is another version of B
        self.assertEqual(target, self.rA)
        self.assertEqual(s.history[-1].meta["ref"], self.rA)
        self.llm.replies.append('Jinyun: "Nothing changed."')
        run(s.turn("Is the gate open?"))
        drain(s)
        newu = user_ids(s)[-1]
        self.assertEqual(self.store.message(newu)["parent_id"], self.rA)
        got = snap(s)
        self.assertEqual(got["memories"], ["The east gate password is plum rain."])
        self.assertEqual(got["notes"], [])
        self.assertEqual(got["state"]["location"], "the yard")
        s.switch_to(self.rC)
        self.assertEqual(snap(s), edited)
        roles = [m["role"] for m in self.store.path(s.chat_id)]
        self.assertFalse(any(a == b == "user" for a, b in zip(roles, roles[1:])))

    def test_branch_from_reply_then_new_message(self):
        s = self.s
        self.assertEqual(s.branch_from(self.rB), self.rB)
        self.assertEqual(self.store.chat(s.chat_id)["active_message_id"], self.rB)
        st = snap(s)
        self.assertEqual(st["memories"], ["The east gate password is now iron moon."])
        self.llm.replies.append('Jinyun: "Go."')
        run(s.turn("I leave."))
        self.assertEqual(self.store.message(user_ids(s)[-1])["parent_id"], self.rB)

    # ---------------------------------------------------------------- pin, rate, copy
    def test_pin_reply_follows_branch_and_trash(self):
        s = self.s
        mid = s.pin_reply(self.rB)
        m = self.store.memory(mid)
        self.assertTrue(m["pinned"])
        self.assertEqual(m["source_message_id"], self.rB)
        self.assertEqual(set(m["known_by"]), {J, S, G})
        self.assertIn("MARK_B", m["text"])
        # re-extracting B never deletes my pin
        self.store.add_job(s.chat_id, "extract", self.rB)
        drain(s)
        self.assertIsNotNone(self.store.memory(mid))
        s.delete_one(self.rB, confirmed=True)
        self.assertNotIn(mid, [x["id"] for x in s.memory_list()])
        s.restore(self.uB)
        self.assertIn(mid, [x["id"] for x in s.memory_list()])
        s.branch_from(self.rA)
        self.assertNotIn(mid, [x["id"] for x in s.memory_list()])
        with self.assertRaises(ValueError):
            s.pin_reply(self.uA)

    def test_pin_known_by_is_present_plus_speakers(self):
        s = self.s
        s.set_present([S])                                  # recorded on C's player message
        self.llm.replies.append('Soha: "Hello there, senior brother."')
        self.llm.rules = {}
        run(s.regenerate())
        r = reply_ids(s)[-1]
        m = self.store.memory(s.pin_reply(r, text="Soha greeted Hyun."))
        self.assertEqual(m["known_by"], [S])                # not "everyone": only who was there
        self.assertEqual(m["text"], "Soha greeted Hyun.")

    def test_rate_and_copy(self):
        s = self.s
        self.assertEqual(s.rate(self.rA, 1, "good")["score"], 1)
        self.assertEqual(s.rate(self.rA, -1)["score"], -1)
        self.assertIsNone(s.rate(self.rA, 0))
        with self.assertRaises(ValueError):
            s.rate(self.rA, 5)
        with self.assertRaises(ValueError):
            s.rate(self.uA, 1)
        self.assertEqual(s.copy(self.uB), "Did it change? (keep Jinyun strict)")
        self.assertEqual(s.copy(self.rA), 'Jinyun: "MARK_A. The password is plum rain."')

    def test_actions_refuse_other_chats_and_trash(self):
        s = self.s
        other = self.store.create_chat("x", "y")
        foreign = self.store.add_message(other, None, "model", "x")
        for fn in (lambda: s.copy(foreign), lambda: s.pin_reply(foreign), lambda: s.rate(foreign, 1),
                   lambda: s.branch_from(foreign), lambda: s.delete_one(foreign, confirmed=True),
                   lambda: s.restore(foreign), lambda: run(s.resend(foreign))):
            with self.assertRaises(KeyError):
                fn()
        s.delete_one(self.rB, confirmed=True)
        for fn in (lambda: s.pin_reply(self.rB), lambda: s.branch_from(self.rB),
                   lambda: s.delete_one(self.rB, confirmed=True), lambda: s.rate(self.rB, 1)):
            with self.assertRaises(ValueError):
                fn()
        evs = run(s.resend(self.uB))
        self.assertEqual(evs[0].kind, "error")


def reply_ids_of_branch(s, snapshot):
    """Find a leaf whose branch has the Frost Wren memory (the second branch in the edit test)."""
    for (mid,) in s.store.db.query("SELECT id FROM messages WHERE chat_id=? AND role='model' AND deleted_at IS NULL "
                                   "ORDER BY id DESC", (s.chat_id,)):
        if "MARK_X" in s.store.message(mid)["raw_text"]:
            return mid
    raise AssertionError("branch not found")


class TestSwipeRegenerate(unittest.TestCase):
    def test_swipe_between_regenerated_replies(self):
        s, store, llm = make(replies=['Jinyun: "MARK_A. Plum rain."', 'Jinyun: "MARK_X. Frost Wren."',
                                      'Jinyun: "MARK_D. Silver."'])
        run(s.turn("Tell me a secret."))
        run(s.regenerate())
        run(s.regenerate())
        drain(s)
        sibs = [x["id"] for x in store.siblings(reply_ids(s)[-1])]
        self.assertEqual(len(sibs), 3)
        expect = ["The east gate password is plum rain.", "Soha's sword is called Frost Wren.",
                  "Gwak hides 340 silver taels under the steps."]
        locs = ["the yard", "the gate", None]
        for i in range(3):
            r = s.swipe(index=i)
            self.assertEqual(r["message_id"], sibs[i])
            got = snap(s)
            self.assertEqual(got["memories"], [expect[i]])
            self.assertEqual(got["state"].get("location"), locs[i])
            self.assertEqual(s.history[-1].meta["ref"], sibs[i])
        self.assertEqual(s.swipe(-1)["index"], 1)


class TestContinue(unittest.TestCase):
    def test_continue_appends_and_reextracts(self):
        s, store, llm = make(replies=['**The yard is cold this morning.**\nJinyun: "MARK_A. Plum rain."',
                                      'Soha: "MARK_X. My sword is Frost Wren."\n**Gwak looks up from his coins.**'])
        run(s.turn("Master?"))
        drain(s)
        r = reply_ids(s)[-1]
        store.add_summary(s.chat_id, r, "old summary")
        pin = s.pin_reply(r, text="Jinyun told Hyun the password.")
        evs = run(s.continue_reply())
        new = [e.block.text for e in lines(evs)]
        self.assertEqual(new, ["MARK_X. My sword is Frost Wren.", "Gwak looks up from his coins."])
        m = store.message(r)
        self.assertEqual(m["raw_text"].splitlines(), ['**The yard is cold this morning.**', 'Jinyun: "MARK_A. Plum rain."',
                                                      'Soha: "MARK_X. My sword is Frost Wren."',
                                                      '**Gwak looks up from his coins.**'])
        self.assertEqual(len(m["blocks"]), 4)
        self.assertEqual(m["meta"].get("continued"), 1)
        self.assertEqual(store.versions(r)[0]["old_text"].count("\n"), 1)
        self.assertEqual(s.history[-1].text, m["prompt_text"])
        # the continuation's prompt ends with the old lines inside the model turn
        self.assertTrue(llm.prompts[-1].endswith('Jinyun: "MARK_A. Plum rain."\n'))
        # derived data cleared (the pin stays), extraction queued, the summary after it dropped
        self.assertEqual([x["id"] for x in s.memory_list()], [pin])
        self.assertIsNone(store.summary_for(s.chat_id))
        self.assertTrue([j for j in store.jobs(s.chat_id, "pending") if j["type"] == "extract" and j["message_id"] == r])
        drain(s)
        self.assertIn("The east gate password is plum rain.", [x["text"] for x in s.memory_list()])

    def test_continue_never_goes_over_max_lines(self):
        long = "\n".join(f'Jinyun: "Line number {i} of a long reply here."' for i in range(18))
        s, store, llm = make(replies=['Jinyun: "The first line of this reply."\n**A second line follows it.**', long],
                             story="sty_jinyun01")
        run(s.turn("Hello."))
        evs = run(s.continue_reply())
        self.assertEqual(len(lines(evs)), 16)                             # 18 max in character mode, 2 already
        evs = run(s.continue_reply())
        self.assertEqual(evs[0].kind, "error")
        self.assertIn("already as long", evs[0].text)
        self.assertEqual(len(store.message(reply_ids(s)[-1])["blocks"]), 18)

    def test_only_the_latest_reply(self):
        s, store, llm = make(replies=['Jinyun: "A."', 'Jinyun: "B."'])
        run(s.turn("One."))
        first = reply_ids(s)[-1]
        run(s.turn("Two."))
        evs = run(s.continue_reply(first))
        self.assertEqual(evs[0].kind, "error")
        self.assertIn("Only the latest reply", evs[0].text)
        s.delete_one(reply_ids(s)[-1], confirmed=True)                  # the latest message is now my message
        evs = run(s.continue_reply())
        self.assertEqual(evs[0].kind, "error")

    def test_failed_continue_changes_nothing(self):
        s, store, llm = make(replies=['Jinyun: "A first line long enough."'] + ["garbage"] * 40)
        run(s.turn("One."))
        r = reply_ids(s)[-1]
        before = store.message(r)
        evs = run(s.continue_reply())
        self.assertFalse(lines(evs))
        after = store.message(r)
        self.assertEqual((after["raw_text"], after["blocks"]), (before["raw_text"], before["blocks"]))
        self.assertEqual(store.versions(r), [])


class TestStop(unittest.TestCase):
    REPLY = '**Rain falls on the yard.**\nJinyun: "MARK_A. Plum rain."\nSoha: "I heard nothing at all."'

    def test_stop_flag_keeps_shown_lines(self):
        s, store, llm = make(replies=[self.REPLY])
        llm.gate = threading.Event()
        shown = []
        for ev in s.turn("Hello?"):
            if ev.kind == "line":
                shown.append(ev.block.text)
                s.request_stop()
                llm.gate.set()
        self.assertEqual(shown, ["Rain falls on the yard."])
        m = store.message(reply_ids(s)[-1])
        self.assertEqual(m["status"], "complete")
        self.assertTrue(m["meta"]["stopped"])
        self.assertEqual(m["raw_text"], "**Rain falls on the yard.**")
        self.assertEqual(s.history[-1].text, "**Rain falls on the yard.**")
        self.assertTrue([j for j in store.jobs(s.chat_id, "pending") if j["message_id"] == m["id"]])
        self.assertEqual(s.last_stats["stopped"], "stopped by the user")

    def test_closing_early_counts_as_stop(self):
        s, store, llm = make(replies=[self.REPLY, 'Jinyun: "Next."'])
        g = s.turn("Hello?")
        for ev in g:
            if ev.kind == "line":
                break
        g.close()
        m = store.message(reply_ids(s)[-1])
        self.assertEqual((m["status"], m["meta"].get("stopped")), ("complete", True))
        self.assertEqual(m["raw_text"], "**Rain falls on the yard.**")
        self.assertEqual(s.history[-1].meta["ref"], m["id"])
        self.assertTrue([j for j in store.jobs(s.chat_id, "pending") if j["message_id"] == m["id"]])
        run(s.turn("Go on."))                                     # the chat carries on normally
        roles = [x["role"] for x in store.path(s.chat_id)]
        self.assertEqual(roles[-4:], ["user", "model", "user", "model"])

    def test_stop_before_any_line_keeps_player_message(self):
        s, store, llm = make(replies=[self.REPLY, 'Jinyun: "Answer."'])
        s._stop_event.set()
        orig = s._begin_turn

        def begin():                                              # a stop pressed right after the turn starts
            orig()
            s.request_stop()
        s._begin_turn = begin
        evs = run(s.turn("Hello?"))
        self.assertFalse(lines(evs))
        self.assertFalse([e for e in evs if e.kind == "error"])
        last = store.path(s.chat_id)[-1]
        self.assertEqual((last["role"], last["raw_text"]), ("user", "Hello?"))
        self.assertEqual(store.children(last["id"]), [])           # no empty reply saved
        self.assertEqual(s.dangling_user["id"], last["id"])
        s._begin_turn = orig
        evs = run(s.resume_dangling())
        self.assertTrue(lines(evs))

    def test_stop_during_regenerate_with_no_line_keeps_old_reply(self):
        s, store, llm = make(replies=['Jinyun: "First answer here."', self.REPLY])
        run(s.turn("Hello?"))
        old = reply_ids(s)[-1]
        orig = s._begin_turn

        def begin():
            orig()
            s.request_stop()
        s._begin_turn = begin
        run(s.regenerate())
        self.assertEqual(reply_ids(s)[-1], old)
        self.assertEqual(len(store.siblings(old)), 1)

    def test_crash_path_stays_partial(self):
        s, store, llm = make(replies=[self.REPLY])
        gen = s.turn("Hello?")
        for ev in gen:
            if ev.kind == "line":
                break                     # no close: a crash never runs cleanup
        s2 = PersistentSession(llm, s.cfg, s.story, s.chars, s.player, store, s.chat_id)
        last = store.path(s.chat_id)[-1]
        self.assertEqual(last["status"], "partial")
        self.assertNotIn("stopped", last["meta"])
        del s2

    def test_stop_while_continuing(self):
        s, store, llm = make(replies=['Jinyun: "A first line long enough."', self.REPLY])
        run(s.turn("One."))
        llm.gate = threading.Event()
        g = s.continue_reply()
        for ev in g:
            if ev.kind == "line":
                break
        g.close()
        m = store.message(reply_ids(s)[-1])
        self.assertEqual(len(m["blocks"]), 2)
        self.assertTrue(m["meta"]["stopped"])
        self.assertEqual(s.history[-1].text, m["prompt_text"])


class TestResendAndAuto(unittest.TestCase):
    def test_resend_answered_message_makes_new_version(self):
        s, store, llm = make(replies=['Jinyun: "A."', 'Jinyun: "B."'])
        run(s.turn("Hello."))
        u, r = user_ids(s)[-1], reply_ids(s)[-1]
        evs = run(s.resend(u))
        self.assertTrue(lines(evs))
        new = reply_ids(s)[-1]
        self.assertNotEqual(new, r)
        self.assertEqual(store.message(new)["parent_id"], u)
        self.assertEqual(len(store.siblings(new)), 2)

    def test_resend_failed_message(self):
        s, store, llm = make(replies=["garbage"] * 40)
        run(s.turn("Hello."))                                     # fails: the message is saved off the branch
        u = store.db.one("SELECT id FROM messages WHERE raw_text='Hello.'")[0]
        self.assertNotIn(u, user_ids(s))
        llm.replies = ['Jinyun: "Now I answer."']
        evs = run(s.resend(u))
        self.assertTrue(lines(evs))
        self.assertEqual(store.message(reply_ids(s)[-1])["parent_id"], u)

    def test_resend_failure_keeps_branch_and_refusals(self):
        s, store, llm = make(replies=['Jinyun: "A."'] + ["garbage"] * 40)
        run(s.turn("Hello."))
        leaf = store.chat(s.chat_id)["active_message_id"]
        run(s.resend(user_ids(s)[-1]))
        self.assertEqual(store.chat(s.chat_id)["active_message_id"], leaf)
        llm.replies = ["(Noted, it will rain.)"]
        run(s.turn("(make it rain)"))
        note = store.db.one("SELECT id FROM messages WHERE role='note_user'")[0]
        self.assertEqual(run(s.resend(note))[0].kind, "error")
        self.assertEqual(run(s.resend(user_ids(s)[0]))[0].kind, "error")   # the opening

    def test_auto_progress(self):
        s, store, llm = make(replies=['**Time passes. Soha sweeps the yard.**', 'Jinyun: "Again."'])
        evs = run(s.auto_progress())
        self.assertTrue(lines(evs))
        path = store.path(s.chat_id)
        auto = path[-2]
        self.assertEqual(auto["meta"]["auto"], True)
        self.assertEqual(auto["meta"]["player"], False)
        self.assertEqual(auto["raw_text"], "")
        self.assertIn("Nobody waits for Hyun", auto["prompt_text"])
        self.assertIn("without writing Hyun's words", llm.prompts[-1])
        run(s.regenerate())                                       # an automatic step can be regenerated
        self.assertEqual(len(store.siblings(reply_ids(s)[-1])), 2)
        self.assertTrue(s.delete_one(auto["id"], confirmed=True)["done"])


class TestStoreTrashUnit(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.db = Database(os.path.join(d, "mimir.db"))
        self.s = ChatStore(self.db)
        self.c = self.s.create_chat("sty_namgung1", "ply_hyun0001")

    def tearDown(self):
        self.db.close()

    def test_long_chat_delete_and_purge(self):
        ids, parent = [], None
        for i in range(2100):
            parent = self.s.add_message(self.c, parent, "user" if i % 2 == 0 else "model", f"m{i}")
            ids.append(parent)
        self.s.delete_after(self.c, ids[2])
        self.assertEqual([m["id"] for m in self.s.path(self.c)], ids[:2])
        self.assertEqual(self.s.purge_trash(now=10 ** 12), 2098)
        self.assertEqual(self.db.one("SELECT COUNT(*) FROM messages")[0], 2)

    def test_client_message_id_and_ids_after_trash(self):
        a = self.s.add_message(self.c, None, "user", "hi", client_message_id="phone-1")
        self.s.delete_after(self.c, a)
        self.assertEqual(self.s.add_message(self.c, None, "user", "hi", client_message_id="phone-1"), a)
        b = self.s.add_message(self.c, None, "user", "new")
        self.assertGreater(b, a)
        with self.assertRaises(ValueError):
            self.s.add_message(self.c, a, "model", "under a deleted message")
        with self.assertRaises(ValueError):
            self.s.set_active(self.c, a)

    def test_trash_rollback_on_error(self):
        u = self.s.add_message(self.c, None, "user", "a")
        m = self.s.add_message(self.c, u, "model", "b")
        orig = self.s._put_in_trash

        def boom(*a, **k):
            orig(*a, **k)
            raise RuntimeError("crash in the middle")
        self.s._put_in_trash = boom
        with self.assertRaises(RuntimeError):
            self.s.delete_after(self.c, u)
        self.assertIsNone(self.db.one("SELECT 1 FROM messages WHERE deleted_at IS NOT NULL"))
        self.assertEqual(self.s.chat(self.c)["active_message_id"], m)
        self.assertNotIn("trash", self.s.message(u)["meta"])

    def test_restore_rollback_on_error(self):
        u = self.s.add_message(self.c, None, "user", "a")
        m = self.s.add_message(self.c, u, "model", "b")
        u2 = self.s.add_message(self.c, m, "user", "c")
        m2 = self.s.add_message(self.c, u2, "model", "d")
        u3 = self.s.add_message(self.c, m2, "user", "e")
        self.s.delete_one(self.c, u2)
        import server.memory.store as st_mod
        orig = st_mod._drop_summaries

        def boom(*a, **k):
            raise RuntimeError("crash")
        st_mod._drop_summaries = boom
        try:
            with self.assertRaises(RuntimeError):
                self.s.restore(self.c, u2)
        finally:
            st_mod._drop_summaries = orig
        self.assertIsNotNone(self.s.message(u2)["deleted_at"])          # nothing half-restored
        self.assertEqual(self.s.message(u3)["parent_id"], m)
        self.s.restore(self.c, u2)
        self.assertEqual(self.s.message(u3)["parent_id"], m2)

    def test_purge_rollback_on_error(self):
        u = self.s.add_message(self.c, None, "user", "a")
        self.s.delete_after(self.c, u)
        import server.memory.store as st_mod
        orig = st_mod._relink
        st_mod._relink = lambda *a: (_ for _ in ()).throw(RuntimeError("crash"))
        try:
            with self.assertRaises(RuntimeError):
                self.s.purge_trash(now=10 ** 12)
        finally:
            st_mod._relink = orig
        self.assertIsNotNone(self.s.message(u))

    def test_delete_one_on_root_reply_and_note_exchange(self):
        r = self.s.add_message(self.c, None, "model", "opening")
        u = self.s.add_message(self.c, r, "user", "a")
        m = self.s.add_message(self.c, u, "model", "b")
        n = self.s.add_message(self.c, m, "note_user", "make it rain", make_active=False)
        nr = self.s.add_message(self.c, n, "note_reply", "(ok)", make_active=False)
        res = self.s.delete_one(self.c, nr)
        self.assertEqual(sorted(res["ids"]), [n, nr])
        res = self.s.delete_one(self.c, r)                  # a reply with no player message: just it
        self.assertEqual(res["ids"], [r])
        self.assertIsNone(self.s.message(u)["parent_id"])
        self.assertEqual([x["id"] for x in self.s.path(self.c)], [u, m])
        self.s.restore(self.c, r)
        self.assertEqual([x["id"] for x in self.s.path(self.c)], [r, u, m])


if __name__ == "__main__":
    unittest.main()
