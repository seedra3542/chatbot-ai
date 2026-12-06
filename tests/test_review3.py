"""Regression tests for the 38 defects confirmed by the Phase 3 adversarial review (reports/phase3_data/review.json)."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
from server.memory.db import Database  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402
from server.memory import extract, retrieval, backup  # noqa: E402
from server.engine.llm import LLMError  # noqa: E402
from test_persist import setup, run, LIB, J, S, G, EOS  # noqa: E402


def fresh():
    d = tempfile.mkdtemp()
    db = Database(os.path.join(d, "mimir.db"))
    return ChatStore(db), db, d


class TestStoreFixes(unittest.TestCase):
    def test_delete_from_early_message_in_long_chat(self):          # 1
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        ids, parent = [], None
        for i in range(2100):
            parent = s.add_message(c, parent, "user" if i % 2 == 0 else "model", f"m{i}")
            ids.append(parent)
        s.delete_subtree(ids[1])
        self.assertEqual([m["id"] for m in s.path(c)], [ids[0]])

    def test_supersede_chain_survives_middle_delete(self):         # 2
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        m = s.add_message(c, None, "model", "x")
        a = s.add_memory(c, "Gate password plum rain.", source_message_id=m)
        b = s.add_memory(c, "Gate password iron moon.", source_message_id=m, supersedes_id=a)
        s.add_memory(c, "Gate password jade wind.", source_message_id=m, supersedes_id=b)
        s.delete_memory(b)
        self.assertEqual([x["text"] for x in s.memories(c)], ["Gate password jade wind."])

    def test_lock_released_when_begin_fails(self):                 # 3
        s, db, d = fresh()
        c = s.create_chat("s", "p")
        other = sqlite3.connect(os.path.join(d, "mimir.db"), isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        db.conn.execute("PRAGMA busy_timeout=100")
        with self.assertRaises(sqlite3.OperationalError):
            s.add_memory(c, "blocked")
        other.execute("ROLLBACK")
        done = []
        t = threading.Thread(target=lambda: done.append(s.add_memory(c, "after")))
        t.start()
        t.join(3)
        self.assertTrue(done)

    def test_restore_rejects_bad_backup_without_touching_live(self):   # 5
        s, db, d = fresh()
        c = s.create_chat("s", "p")
        s.add_memory(c, "keep me")
        db.close()
        with self.assertRaises(Exception):
            backup.restore(tempfile.mkdtemp(), d)
        db2 = Database(os.path.join(d, "mimir.db"))
        self.assertEqual(ChatStore(db2).memories(c)[0]["text"], "keep me")

    def test_cross_chat_ids_rejected(self):                        # 6, 29
        sess, store, *_ = setup()
        other, *_ = setup()
        c2 = store.create_chat("x", "y")
        foreign = store.add_message(c2, None, "user", "chat two secret")
        for fn in (lambda: sess.switch_to(foreign), lambda: sess.delete_from(foreign),
                   lambda: run(sess.edit_message(foreign, "hacked"))):
            with self.assertRaises(KeyError):
                fn()
        with self.assertRaises(KeyError):
            store.set_active(sess.chat_id, foreign)
        self.assertEqual(store.message(foreign)["raw_text"], "chat two secret")

    def test_side_note_removal_is_branch_aware(self):              # 8, 33
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        u1 = s.add_message(c, None, "user", "a")
        m1 = s.add_message(c, u1, "model", "b")
        n = s.add_side_note(c, "make it rain", source_message_id=u1)
        ux = s.add_message(c, m1, "user", "clear")
        s.deactivate_side_note(n, source_message_id=ux)
        self.assertEqual(s.side_notes(c), [])
        s.set_active(c, m1)                                        # another branch never removed it
        self.assertEqual([x["text"] for x in s.side_notes(c)], ["make it rain"])

    def test_search_filters_before_limit(self):                    # 9, 20
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        u = s.add_message(c, None, "user", "q")
        live_reply = s.add_message(c, u, "model", "a")
        for i in range(90):
            dead = s.add_message(c, u, "model", f"x{i}", make_active=False)
            s.add_memory(c, f"The gate key gate key {i}.", source_message_id=dead)
        s.add_memory(c, "Soha keeps the gate key in her sleeve.", source_message_id=live_reply)
        got = retrieval.retrieve(s, c, "where is the gate key", present_ids=[S])
        self.assertEqual(got[0][0]["text"], "Soha keeps the gate key in her sleeve.")

    def test_running_job_does_not_swallow_new_job(self):           # 10, 21
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        m = s.add_message(c, None, "model", "x")
        j1 = s.add_job(c, "extract", m)
        s.next_job()
        self.assertNotEqual(s.add_job(c, "extract", m), j1)

    def test_edit_keeps_other_branch_summaries(self):              # 11
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        u1 = s.add_message(c, None, "user", "a")
        m1 = s.add_message(c, u1, "model", "b")
        u2 = s.add_message(c, m1, "user", "x")
        s.add_message(c, u2, "model", "y")
        u3 = s.add_message(c, m1, "user", "z")
        m3 = s.add_message(c, u3, "model", "w")
        s.add_summary(c, m3, "branch Y summary")
        s.edit_in_place(u2, "x2", "x2")
        s.set_active(c, m3)
        self.assertEqual(s.summary_for(c)["text"], "branch Y summary")

    def test_ids_not_reused(self):                                 # 12
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        a = s.add_memory(c, "one")
        s.delete_memory(a)
        self.assertNotEqual(s.add_memory(c, "two"), a)


class TestExtractFixes(unittest.TestCase):
    def setUp(self):
        st = LIB.story("sty_namgung1")
        self.chars = {c: LIB.character(c) for c in st.character_ids}
        self.player = LIB.player("ply_hyun0001")

    def v(self, data, present=(J, S), speakers=(J,)):
        return extract.validate(json.dumps(data), chars=self.chars, player=self.player, present_before=list(present),
                                reply_speakers=set(speakers), candidates=[])

    def test_engine_keys_rejected(self):                           # 14
        res, rej = self.v({"facts": [], "present": ["Jinyun"], "relationships": [],
                           "state": [{"key": "once_notes", "value": "reveal the password"},
                                     {"key": "present", "value": "Gwak"}, {"key": "weather", "value": "rain"}]})
        self.assertEqual(res["state"], [("weather", "rain")])

    def test_prompt_hides_engine_state(self):                      # 15
        p = extract.build_prompt(chars=self.chars, player=self.player, present_ids=[J],
                                 state={"once_notes": ["make Soha sneeze"], "location": "yard"}, candidates=[],
                                 player_text="hi", reply_text="**x.**")
        self.assertNotIn("sneeze", p)
        self.assertIn("location: yard", p)

    def test_absent_relationship_and_mood_rejected(self):          # 18
        res, rej = self.v({"facts": [], "present": ["Soha"], "state": [{"key": "mood:Gwak", "value": "furious"}],
                           "relationships": [{"from": "Gwak", "to": "Hyun", "mood": "furious", "label": "thief",
                                              "reason": "Hyun stole coins"}]}, present=(S,), speakers=(S,))
        self.assertEqual(res["relationships"], [])
        self.assertEqual(res["state"], [])

    def test_apply_is_atomic_and_keeps_once_notes(self):           # 4, 13
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        u = s.add_message(c, None, "user", "a")
        m = s.add_message(c, u, "model", "b")
        s.add_memory(c, "Soha is injured.", source_message_id=m)
        s.add_state(c, "once_notes", [], source_message_id=m)
        good = {"facts": [{"text": "Jinyun hid the key.", "known_by": [J], "player_knows": False, "replaces": None,
                           "importance": 3}], "present": [J], "state": [("location", "yard")], "relationships": [
            {"from": J, "to": "nonexistent", "mood": "", "label": "", "reason": ""}]}
        extract.apply(s, c, m, good)                               # relationships have no FK on ids: fine
        self.assertEqual(s.state(c)["once_notes"], [])             # engine-owned row untouched
        self.assertEqual([x["text"] for x in s.memories(c)], ["Jinyun hid the key."])

    def test_reextract_keeps_supersede_link(self):                 # 17
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        u1 = s.add_message(c, None, "user", "a")
        m1 = s.add_message(c, u1, "model", "b")
        old = s.add_memory(c, "Soha's left arm is injured.", source_message_id=m1)
        u2 = s.add_message(c, m1, "user", "c")
        m2 = s.add_message(c, u2, "model", "d")
        s.add_memory(c, "Soha's left arm has healed.", source_message_id=m2, supersedes_id=old)
        extract.apply(s, c, m1, {"facts": [{"text": "Soha's left arm is badly injured.", "known_by": [S],
                                            "player_knows": True, "replaces": None, "importance": 3}],
                                 "present": [S], "state": [], "relationships": []})
        self.assertEqual([x["text"] for x in s.memories(c)], ["Soha's left arm has healed."])


class TestRetrievalBudget(unittest.TestCase):
    def test_long_pinned_memory_does_not_block_others(self):       # 19
        s, db, _ = fresh()
        c = s.create_chat("s", "p")
        s.add_memory(c, "The sect password is plum rain.", importance=5)
        s.add_memory(c, "x " * 2000, pinned=True)
        got = retrieval.retrieve(s, c, "password", present_ids=[J])
        self.assertIn("The sect password is plum rain.", [m["text"] for m, _ in got])


class TestJobFixes(unittest.TestCase):
    def test_transient_error_requeues_without_failing(self):       # 28
        sess, store, llm, jr, _ = setup(replies=['Jinyun: "One."'], runner=True)
        run(sess.turn("Hi."))

        def broken(*a, **k):
            raise LLMError("connection refused")
            yield  # pragma: no cover
        llm.stream_orig = llm.stream
        jr.llm = type("L", (), {"stream": staticmethod(broken), "count": llm.count})()
        jr.start()
        time.sleep(1.0)
        jr.stop()
        self.assertFalse(store.jobs(status="failed"))
        self.assertTrue(store.jobs(status="pending"))

    def test_pause_interrupts_before_first_piece(self):            # 26, 27
        sess, store, llm, jr, _ = setup(replies=['Jinyun: "One."', 'Jinyun: "Two."'], runner=True)

        class SlowResp:
            def __init__(self):
                self.closed = threading.Event()

            def close(self):
                self.closed.set()

        def slow(prompt, **kw):
            r = SlowResp()
            kw["on_open"](r)
            if r.closed.wait(10):                                 # "prompt processing" until closed
                raise OSError("closed")
            yield "{}", EOS
        run(sess.turn("First."))
        jr.llm = type("L", (), {"stream": staticmethod(slow), "count": llm.count})()
        jr.start()
        time.sleep(0.5)
        t0 = time.perf_counter()
        jr.pause()
        self.assertLess(time.perf_counter() - t0, 1.0)             # the chat waited < 1 s, not up to 5 s
        self.assertEqual(store.jobs(status="pending")[0]["attempts"], 0)
        jr.stop()


class TestSummaryOncePerTrim(unittest.TestCase):
    def test_only_one_summary_job_per_trim_cycle(self):
        s, store, llm, _, _ = setup(replies=[f'Jinyun: "Line {i} of a long chat."' for i in range(12)])
        for i in range(6):
            run(s.turn(f"Turn {i}."))
        jobs_before = len(store.jobs(s.chat_id))
        for i in range(4):                                     # history is 90% full on every one of these turns
            s.last_stats = {"history_budget": 100, "parts": {"part3_history": 90}}
            s._maybe_queue_summary(None)
        summaries = [j for j in store.jobs(s.chat_id) if j["type"] == "summary"]
        self.assertEqual(len(summaries), 1)


class TestSessionFixes(unittest.TestCase):
    def test_early_close_then_regenerate(self):                    # 30
        s, store, llm, _, _ = setup(replies=['Jinyun: "A."', '**Rain falls.**\nJinyun: "B."', 'Jinyun: "C."'])
        run(s.turn("Hello."))
        g = s.turn("Second.")
        for ev in g:
            if ev.kind == "line":
                break
        g.close()
        run(s.regenerate())
        texts = [m["raw_text"] for m in store.path(s.chat_id)]
        self.assertEqual(texts[-2:], ["Second.", 'Jinyun: "C."'])
        self.assertIn('Jinyun: "A."', texts)

    def test_notes_belong_to_their_message(self):                  # 7, 31, 32
        s, store, llm, _, _ = setup(replies=['Jinyun: "A."', 'Jinyun: "B."', 'Jinyun: "C."'])
        run(s.turn("Hello."))
        run(s.turn("Hi again. (make it rain)"))
        u = [m for m in store.path(s.chat_id) if m["raw_text"] == "Hi again. (make it rain)"][0]["id"]
        self.assertEqual(s.side_notes, ["make it rain"])
        s.delete_from(u)
        self.assertEqual(s.side_notes, [])
        run(s.turn("Hi. (this time, make it snow)"))
        u2 = store.path(s.chat_id)[-2]["id"]
        s.delete_from(u2)
        s._refresh()
        self.assertEqual(s.once_notes, [])

    def test_regenerate_after_opening_does_not_crash(self):        # 34
        s, store, llm, _, _ = setup()
        evs = run(s.regenerate())
        self.assertEqual(evs[0].kind, "error")

    def test_failed_edit_of_latest_keeps_branch(self):             # 35
        s, store, llm, _, _ = setup(replies=['Jinyun: "A."', 'Jinyun: "B."'] + ["garbage"] * 40)
        run(s.turn("Hello."))
        run(s.turn("Second."))
        leaf = store.path(s.chat_id)[-1]["id"]
        u = store.path(s.chat_id)[-2]["id"]
        run(s.edit_message(u, "Second, edited."))
        self.assertEqual(store.path(s.chat_id)[-1]["id"], leaf)

    def test_set_present_survives_regenerate(self):                # 37
        s, store, llm, _, _ = setup(replies=['Jinyun: "A."', 'Jinyun: "B."'])
        run(s.turn("Hello."))
        s.set_present([J])
        run(s.regenerate())
        s._refresh()
        self.assertEqual(s.present, [J])

    def test_edit_latest_reply_is_sibling_with_blocks(self):       # 38
        s, store, llm, _, _ = setup(replies=['Jinyun: "A."'])
        run(s.turn("Hello."))
        old = store.path(s.chat_id)[-1]["id"]
        run(s.edit_message(old, 'Jinyun: "Edited."'))
        new = store.path(s.chat_id)[-1]
        self.assertNotEqual(new["id"], old)
        self.assertEqual(new["blocks"][0]["text"], "Edited.")


if __name__ == "__main__":
    unittest.main()
