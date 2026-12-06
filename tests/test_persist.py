"""PersistentSession, extraction, retrieval and jobs with fake models (no GPU)."""
import json
import os
import random
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from server.engine.config import load_config  # noqa: E402
from server.engine.models import Library  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402
from server.memory.session import PersistentSession  # noqa: E402
from server.memory import extract, retrieval  # noqa: E402
from server.memory.jobs import JobRunner  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "userdata")
LIB = Library(FIX)
EOS = {"stop": True, "stop_type": "eos", "timings": {"predicted_n": 10}}
J, S, G = "chr_jinyun01", "chr_soha0001", "chr_gwak0001"


class FakeLLM:
    """Chat requests get the next scripted reply; JSON-schema requests get the next scripted extraction."""

    def __init__(self, replies=(), extractions=()):
        self.replies = list(replies)
        self.extractions = list(extractions)
        self.prompts = []
        self.bg_prompts = []
        self.slow = 0.0

    def count(self, text):
        return len(text) // 4

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        if json_schema is not None or slot == 1:
            self.bg_prompts.append(prompt)
            out = self.extractions.pop(0) if self.extractions else {"facts": [], "present": [], "state": [],
                                                                     "relationships": []}
            text = out if isinstance(out, str) else json.dumps(out)
            for ch in [text[i:i + 20] for i in range(0, len(text), 20)]:
                if self.slow:
                    time.sleep(self.slow)
                yield ch, None
            yield "", EOS
            return
        self.prompts.append(prompt)
        r = self.replies.pop(0) if self.replies else 'Jinyun: "Again."'
        yield r, EOS


def setup(story="sty_namgung1", replies=(), extractions=(), runner=False):
    d = tempfile.mkdtemp()
    db = Database(os.path.join(d, "mimir.db"))
    store = ChatStore(db)
    st = LIB.story(story)
    chars = {c: LIB.character(c) for c in st.character_ids}
    player = LIB.player("ply_hyun0001")
    cfg = load_config()
    for mode in ("character", "story"):
        cfg["length"][mode]["normal"]["staged"] = False
    llm = FakeLLM(replies, extractions)
    jr = None
    if runner:
        jr = JobRunner(store, llm, cfg, lambda cid: {"chars": chars, "player": player, "story": st})
    s = PersistentSession.create(llm, cfg, st, chars, player, store, runner=jr, rng=random.Random(1))
    return s, store, llm, jr, (st, chars, player, cfg, db)


def run(gen):
    return list(gen)


class TestPersistence(unittest.TestCase):
    def test_messages_saved_and_reloaded(self):
        s, store, llm, _, (st, chars, player, cfg, db) = setup(replies=['Soha: "Good morning, senior brother."'])
        run(s.turn("*I wave* Morning, Soha."))
        path = store.path(s.chat_id)
        self.assertEqual([m["role"] for m in path], ["user", "model", "user", "model"])
        self.assertEqual(path[-1]["status"], "complete")
        self.assertEqual(path[-2]["raw_text"], "*I wave* Morning, Soha.")
        self.assertEqual(store.jobs(s.chat_id, "pending")[0]["type"], "extract")
        # a new process: same history
        s2 = PersistentSession(llm, cfg, st, chars, player, store, s.chat_id)
        self.assertEqual([t.text for t in s2.history], [t.text for t in s.history])

    def test_user_message_saved_before_generating_and_partial_on_crash(self):
        s, store, llm, _, (st, chars, player, cfg, db) = setup(
            replies=['**The yard is quiet and grey this morning.**\nSoha: "Senior brother, you are early today."'])
        gen = s.turn("*I walk in*")
        for ev in gen:
            if ev.kind == "line":
                break                     # the program dies after the first line
        # (no gen.close(): a real crash never runs cleanup)
        path = store.path(s.chat_id)
        self.assertEqual(path[-2]["raw_text"], "*I walk in*")
        self.assertEqual(path[-1]["status"], "pending")
        s2 = PersistentSession(llm, cfg, st, chars, player, store, s.chat_id)
        last = store.path(s.chat_id)[-1]
        self.assertEqual(last["status"], "partial")
        self.assertIn("quiet and grey", last["raw_text"])

    def test_regenerate_is_sibling_and_old_memories_drop(self):
        s, store, llm, _, _ = setup(replies=['Jinyun: "The password is plum rain."', 'Jinyun: "Go away."'])
        run(s.turn("Master, what is the password?"))
        first = store.path(s.chat_id)[-1]["id"]
        store.add_memory(s.chat_id, "The password is plum rain.", source_message_id=first)
        run(s.regenerate())
        second = store.path(s.chat_id)[-1]["id"]
        self.assertNotEqual(first, second)
        self.assertEqual(store.message(first)["parent_id"], store.message(second)["parent_id"])
        self.assertEqual(s.memory_list(), [])
        s.switch_to(first)
        self.assertEqual(len(s.memory_list()), 1)

    def test_failed_turn_and_failed_regen(self):
        s, store, llm, _, _ = setup(replies=['Jinyun: "Up."'] + ["garbage"] * 30)
        run(s.turn("Hello."))
        good = store.path(s.chat_id)[-1]["id"]
        run(s.regenerate())                                   # fails: old reply stays active
        self.assertEqual(store.path(s.chat_id)[-1]["id"], good)
        run(s.turn("Again?"))                                 # fails: the message stays saved, off the branch
        self.assertEqual(store.path(s.chat_id)[-1]["id"], good)
        self.assertTrue(store.db.one("SELECT 1 FROM messages WHERE raw_text='Again?'"))

    def test_side_notes_persist_and_note_exchange_off_branch(self):
        s, store, llm, _, (st, chars, player, cfg, db) = setup(replies=["(It will rain from now on.)", 'Soha: "Rain..."'])
        run(s.turn("(make it rain)"))
        self.assertEqual(s.side_notes, ["make it rain"])
        roles = [m["role"] for m in store.path(s.chat_id)]
        self.assertNotIn("note_user", roles)                  # never a story event
        self.assertTrue(store.db.one("SELECT 1 FROM messages WHERE role='note_reply'"))
        s2 = PersistentSession(llm, cfg, st, chars, player, store, s.chat_id)
        self.assertEqual(s2.side_notes, ["make it rain"])
        run(s2.turn("(clear notes)"))
        s3 = PersistentSession(llm, cfg, st, chars, player, store, s.chat_id)
        self.assertEqual(s3.side_notes, [])

    def test_memory_controls_and_isolation(self):
        s, store, llm, _, _ = setup()
        other, *_ = setup()
        mid = s.memory_add("Hyun is left-handed.", pinned=True)
        s.memory_edit(mid, "Hyun is left-handed and proud of it.")
        self.assertEqual(s.memory_list()[0]["text"], "Hyun is left-handed and proud of it.")
        with self.assertRaises(KeyError):
            # same id in another chat's database is not reachable through this session
            fake = store.add_memory(store.create_chat("x", "y"), "secret elsewhere")
            s.memory_delete(fake)
        s.memory_delete(mid)
        self.assertEqual(s.memory_list(), [])

    def test_edit_older_message_reextracts(self):
        s, store, llm, _, _ = setup(replies=['Jinyun: "Plum rain."', 'Jinyun: "Go."'])
        run(s.turn("I tell Jinyun the gate word is plum rain."))
        old_reply = store.path(s.chat_id)[-1]["id"]
        store.add_memory(s.chat_id, "gate word plum rain", source_message_id=old_reply)
        run(s.turn("*I leave*"))
        user_old = store.message(old_reply)["parent_id"]
        run(s.edit_message(user_old, "I tell Jinyun nothing."))
        self.assertEqual(s.memory_list(), [])
        jobs = [j for j in store.jobs(s.chat_id, "pending") if j["message_id"] == old_reply]
        self.assertTrue(jobs)
        self.assertIn("nothing", store.message(user_old)["prompt_text"])


class TestExtractionValidation(unittest.TestCase):
    def setUp(self):
        st = LIB.story("sty_namgung1")
        self.chars = {c: LIB.character(c) for c in st.character_ids}
        self.player = LIB.player("ply_hyun0001")

    def v(self, data, present=(J, S), speakers=(J,), cand=()):
        return extract.validate(json.dumps(data), chars=self.chars, player=self.player, present_before=list(present),
                                reply_speakers=set(speakers), candidates=list(cand))

    def test_absent_character_cannot_know(self):
        res, rej = self.v({"facts": [{"text": "The east gate password is plum rain.", "known_by": ["Jinyun", "Gwak"],
                                      "replaces": None, "importance": 4}],
                           "present": ["Jinyun", "Soha"], "state": [], "relationships": []})
        self.assertEqual(res["facts"][0]["known_by"], [J])
        self.assertTrue(any("Gwak not present" in r for r in rej))

    def test_arriving_character_is_not_a_witness(self):
        # Gwak is present at the END (he just arrived) but was not there when the fact was told and did not speak
        res, rej = self.v({"facts": [{"text": "Hyun told Jinyun the east gate password is iron moon.",
                                      "known_by": ["Jinyun", "Gwak"], "replaces": None, "importance": 4}],
                           "present": ["Jinyun", "Gwak"], "state": [], "relationships": []}, present=(J,), speakers=(J,))
        self.assertEqual(res["facts"][0]["known_by"], [J])

    def test_impossible_changes_rejected(self):
        res, rej = self.v({"facts": [], "present": ["Jinyun"], "relationships": [],
                           "state": [{"key": "age:Soha", "value": "30"}, {"key": "rank", "value": "Elder"},
                                     {"key": "mood:Soha", "value": "anxious"}, {"key": "location", "value": "the well"}]})
        self.assertEqual(res["state"], [("mood:Soha", "anxious"), ("location", "the well")])
        self.assertEqual(sum("cannot change" in r for r in rej), 2)

    def test_replaces_must_be_listed(self):
        res, _ = self.v({"facts": [{"text": "The password is now iron moon.", "known_by": ["Jinyun"], "replaces": 99,
                                    "importance": 4}], "present": ["Jinyun"], "state": [], "relationships": []},
                        cand=[{"id": 5, "text": "The password is plum rain."}])
        self.assertIsNone(res["facts"][0]["replaces"])
        res, _ = self.v({"facts": [{"text": "The password is now iron moon.", "known_by": ["Jinyun"], "replaces": 5,
                                    "importance": 4}], "present": ["Jinyun"], "state": [], "relationships": []},
                        cand=[{"id": 5, "text": "The password is plum rain."}])
        self.assertEqual(res["facts"][0]["replaces"], 5)

    def test_empty_present_with_speakers_kept(self):
        res, _ = self.v({"facts": [], "present": [], "state": [], "relationships": []})
        self.assertEqual(res["present"], [J, S])

    def test_schema_names_only_cast(self):
        sch = extract.schema(["Jinyun", "Soha", "Gwak", "Hyun"])
        self.assertEqual(sch["properties"]["present"]["items"]["enum"], ["Jinyun", "Soha", "Gwak", "Hyun"])


class TestRetrieval(unittest.TestCase):
    def test_hidden_when_nobody_present_knows(self):
        d = tempfile.mkdtemp()
        store = ChatStore(Database(os.path.join(d, "m.db")))
        c = store.create_chat("s", "p")
        u = store.add_message(c, None, "user", "a")
        m = store.add_message(c, u, "model", "b")
        store.add_memory(c, "The east gate password is plum rain.", source_message_id=m, known_by=[J, G],
                         importance=4)
        store.add_memory(c, "Soha's sword is called Frost Wren.", source_message_id=m, known_by="everyone")
        got = retrieval.retrieve(store, c, "what is the east gate password", present_ids=[S])
        self.assertEqual([x[0]["text"] for x in got], [])          # Soha does not know the password
        got = retrieval.retrieve(store, c, "what is the east gate password", present_ids=[S, J])
        self.assertEqual(got[0][1], [J])                            # shown, tagged as Jinyun's knowledge
        chars = {k: LIB.character(k) for k in (J, S, G)}
        line = retrieval.format_memories(got, chars, [S, J])[1]
        self.assertIn("known only to Jinyun", line)


class TestJobs(unittest.TestCase):
    def test_extract_job_writes_memories_and_is_idempotent(self):
        ext = {"facts": [{"text": "Jinyun said the east gate password is plum rain.", "known_by": ["Jinyun", "Hyun"],
                          "replaces": None, "importance": 4}],
               "present": ["Jinyun", "Soha"], "state": [{"key": "mood:Soha", "value": "sleepy"}],
               "relationships": [{"from": "Soha", "to": "Hyun", "mood": "warm", "label": "friend", "reason": "he waved"}]}
        s, store, llm, jr, _ = setup(replies=['Jinyun: "The password is plum rain."'], extractions=[ext, ext],
                                     runner=True)
        jr.start()
        try:
            run(s.turn("Master, the password?"))
            self.assertTrue(jr.wait_idle(20))
            mems = s.memory_list()
            self.assertEqual([m["text"] for m in mems], ["Jinyun said the east gate password is plum rain."])
            self.assertEqual(mems[0]["known_by"], [J])
            st = store.state(s.chat_id)
            self.assertEqual(st["present"], [J, S])
            self.assertEqual(st["mood:Soha"], "sleepy")
            # run the same job again (e.g. after a crash): no duplicates
            mid = store.path(s.chat_id)[-1]["id"]
            store.add_job(s.chat_id, "extract", mid)
            self.assertTrue(jr.wait_idle(20))
            self.assertEqual(len(s.memory_list()), 1)
            self.assertNotIn("Side note", "".join(llm.bg_prompts))
        finally:
            jr.stop()

    def test_chat_pauses_background_job(self):
        s, store, llm, jr, _ = setup(replies=['Jinyun: "One."', 'Jinyun: "Two."'],
                                     extractions=["{" + " " * 2000 + "}"] + [{"facts": [], "present": ["Jinyun"],
                                                                               "state": [], "relationships": []}] * 4,
                                     runner=True)
        llm.slow = 0.02                                   # a slow background job
        jr.start()
        try:
            run(s.turn("First."))
            time.sleep(0.3)                               # the extraction job is now running
            self.assertTrue(store.jobs(status="running"))
            run(s.turn("Second."))                        # chat pauses it, then it resumes
            self.assertTrue(jr.wait_idle(30))
            self.assertFalse(store.jobs(status="failed"))
        finally:
            jr.stop()


if __name__ == "__main__":
    unittest.main()
