"""Phase 4 part B improvements to Phase 3 memory, with fake models:
- improvement 2 ([improvements] prewarm_trim): the trimmed prompt is cached while the player types, cancelled at once
  when the player sends, used only when nothing changed
- improvement 3 ([improvements] recall_near_newest): the 1-2 most relevant memories next to the newest message
(Improvement 1, the trivia filter, is in test_extract_quality.py.)"""
import copy
import os
import random
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
from server.engine.config import load_config  # noqa: E402
from server.engine.prompt import BuiltPrompt  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.jobs import JobRunner  # noqa: E402
from server.memory.session import PersistentSession  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402
from test_persist import LIB, EOS, J, S, G  # noqa: E402
from test_actions import KeyedLLM, drain, run, reply_ids  # noqa: E402

P = "ply_hyun0001"


class Resp:
    def __init__(self, ev):
        self.ev = ev
        self.closed = False

    def close(self):
        self.closed = True
        self.ev.set()


class PrewarmLLM(KeyedLLM):
    """KeyedLLM plus prewarm requests (slot 0, n_predict 0): recorded in self.prewarms; with self.hold set they
    block until the request is closed (like a long prompt being processed)."""

    def __init__(self, replies=(), rules=None):
        super().__init__(replies, rules or {})
        self.prewarms = []
        self.prewarm_closed = []
        self.hold = False

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        if n_predict == 0:
            self.prewarms.append({"prompt": prompt, "slot": slot})
            ev = threading.Event()
            r = Resp(ev)
            if on_open:
                on_open(r)
            if self.hold:
                ev.wait(10)
                self.prewarm_closed.append(r.closed)
                if r.closed:
                    raise OSError("connection closed")
            yield "", {"stop": True, "timings": {"prompt_n": 100}}
            return
        yield from super().stream(prompt, slot=slot, n_predict=n_predict, sampling=sampling, grammar=grammar,
                                  seed=seed, stop=stop, json_schema=json_schema, on_open=on_open)


def make(replies=(), improvements=None, context=None, runner=None):
    d = tempfile.mkdtemp()
    store = ChatStore(Database(os.path.join(d, "mimir.db")))
    st = LIB.story("sty_namgung1")
    chars = {c: LIB.character(c) for c in st.character_ids}
    player = LIB.player(P)
    cfg = copy.deepcopy(load_config())
    for mode in ("character", "story"):
        cfg["length"][mode]["normal"]["staged"] = False
    cfg["improvements"] = {"extract_filter": False, "prewarm_trim": False, "recall_near_newest": False,
                           "prewarm_slack_tokens": 400, "near_newest_max": 2, "near_newest_min_relevance": 0.5,
                           **(improvements or {})}
    if context:
        cfg["prompt"]["context"] = context
    llm = PrewarmLLM(replies)
    s = PersistentSession.create(llm, cfg, st, chars, player, store, runner=runner, rng=random.Random(1))
    s.jr = JobRunner(store, llm, cfg, lambda cid: {"chars": chars, "player": player, "story": st})
    return s, store, llm


def chat_prompts(llm):
    return llm.prompts


# ======================================================================== improvement 3
class NearNewest(unittest.TestCase):
    def plant(self, s, store, text, known_by="everyone", importance=4, pinned=False):
        return store.add_memory(s.chat_id, text, known_by=known_by, importance=importance, pinned=pinned)

    def test_flag_off_leaves_the_prompt_unchanged(self):
        s, store, llm = make(replies=['Soha: "Hm."'])
        self.plant(s, store, "Hyun's younger sister is called Mirae and lives in Hefei.")
        self.assertEqual(s._near_newest("[Hyun]\nSoha, what is my younger sister's name?"), "")
        run(s.turn("Soha, what is my younger sister's name?"))
        self.assertNotIn("[Remember:", llm.prompts[-1])

    def test_flag_on_puts_the_memory_next_to_the_message(self):
        s, store, llm = make(replies=['Soha: "Mirae!"'], improvements={"recall_near_newest": True})
        self.plant(s, store, "Hyun's younger sister is called Mirae and lives in Hefei.")
        self.plant(s, store, "Gwak owes the money lender forty silver taels.")
        run(s.turn("Soha, what is my younger sister's name?"))
        p = llm.prompts[-1]
        line = "[Remember: Hyun's younger sister is called Mirae and lives in Hefei.]"
        self.assertIn(line, p)
        self.assertNotIn("taels.]", p)
        # right after the player's message (in the last user turn), not in the history or the system part
        last_user = p[p.rindex("<|turn>user"):]
        self.assertIn("Soha, what is my younger sister's name?", last_user)
        self.assertIn(line, last_user)
        self.assertGreater(last_user.index(line), last_user.index("younger sister's name?"))
        # history keeps the message as it was (the line is never saved)
        self.assertNotIn("[Remember:", s.history[-2].text)
        self.assertNotIn("[Remember:", store.path(s.chat_id)[-2]["prompt_text"])

    def test_at_most_two_and_best_first(self):
        s, store, _ = make(improvements={"recall_near_newest": True})
        for t in ("The east gate password is iron moon.", "The east gate is guarded by Gwak at night.",
                  "The east gate password used to be plum rain.", "The east gate creaks."):
            self.plant(s, store, t)
        s._context_lines("[Hyun]\nWhat is the east gate password?")
        got = s._near_newest("[Hyun]\nWhat is the east gate password?")
        self.assertTrue(got.startswith("[Remember: "))
        self.assertEqual(got.count("."), 2)
        self.assertIn("password", got)

    def test_one_shared_word_is_not_enough(self):
        s, store, _ = make(improvements={"recall_near_newest": True})
        self.plant(s, store, "Soha keeps a cat near the well.")
        self.assertEqual(s._near_newest("[Hyun]\nIs the well water clean today?"), "")

    def test_only_what_someone_present_knows(self):
        s, store, _ = make(improvements={"recall_near_newest": True})
        self.plant(s, store, "Hyun hid the spare vault key under the third archive step.", known_by=[G])
        s.set_present([J, S])
        self.assertEqual(s._near_newest("[Hyun]\nWhere is the spare vault key hidden?"), "")
        s.set_present([J, G])
        got = s._near_newest("[Hyun]\nWhere is the spare vault key hidden?")
        self.assertIn("third archive step", got)
        self.assertIn("(known only to Gwak)", got)

    def test_not_when_it_is_in_the_visible_history(self):
        rules = {"MARK_S": {"facts": [{"text": "Hyun's younger sister is called Mirae.", "known_by": ["Soha"],
                                       "replaces": None, "importance": 4}], "enters": [], "leaves": [],
                            "state": [], "relationships": []}}
        s, store, llm = make(replies=['Soha: "MARK_S. Mirae, you said."', 'Soha: "Mirae."'],
                             improvements={"recall_near_newest": True})
        s.llm.rules = rules
        s.jr.llm = s.llm
        run(s.turn("My younger sister is called Mirae."))
        drain(s)
        self.assertEqual(len(store.memories(s.chat_id)), 1)
        run(s.turn("Soha, what is my younger sister called?"))
        self.assertNotIn("[Remember:", llm.prompts[-1])             # the exchange is right there in the history

    def test_memory_off(self):
        s, store, _ = make(improvements={"recall_near_newest": True})
        self.plant(s, store, "Hyun's younger sister is called Mirae and lives in Hefei.")
        s.use_memory = False
        self.assertEqual(s._near_newest("[Hyun]\nWhat is my younger sister called?"), "")


# ======================================================================== improvement 2
def fill(s, n, text="*I practise the first form in the yard and think about the long winter ahead*"):
    for _ in range(n):
        run(s.turn(text))


class Prewarm(unittest.TestCase):
    def bp(self, s, budget):
        return BuiltPrompt(text="", history_start=s.history_start, history_budget=budget)

    def setup_chat(self, n=8, **kw):
        replies = [f'Jinyun: "Again, number {i}. Keep your elbow up and your feet wide apart."' for i in range(40)]
        s, store, llm = make(replies=replies, improvements={"prewarm_trim": True, **kw})
        fill(s, n)
        drain(s)
        return s, store, llm

    def hist_tokens(self, s):
        return sum(s.builder.count(s.builder.history_text(t, s.keep_state)) + 5 for t in s.history[s.history_start:])

    def wait(self, s):
        pw = s._prewarm
        pw.thread.join(5)
        return pw

    def test_flag_off_does_nothing(self):
        s, store, llm = make(replies=['Jinyun: "a"'] * 5)
        fill(s, 4)
        self.assertIsNone(s._after_reply(self.bp(s, 10)))
        self.assertEqual(llm.prewarms, [])

    def test_not_near_the_budget_does_nothing(self):
        s, store, llm = self.setup_chat()
        self.assertIsNone(s._after_reply(self.bp(s, self.hist_tokens(s) + 401)))
        self.assertEqual(llm.prewarms, [])

    def test_prewarm_is_the_next_prompts_prefix_and_is_used(self):
        s, store, llm = self.setup_chat()
        total = self.hist_tokens(s)
        plan = s._after_reply(self.bp(s, total + 100))            # within the slack: the next turn would trim
        self.assertIsNotNone(plan)
        self.assertGreater(plan["start"], s.history_start)
        # the summary for what the trim cuts is queued now
        self.assertTrue(any(j["type"] == "summary" and j["message_id"] == plan["last_cut"]
                            for j in store.jobs(s.chat_id, "pending")))
        pw = self.wait(s)
        self.assertEqual(pw.status, "done")
        self.assertEqual(len(llm.prewarms), 1)
        self.assertEqual(llm.prewarms[0]["slot"], 0)                  # the chat slot
        prefix = llm.prewarms[0]["prompt"]
        run(s.turn("And now?"))
        self.assertTrue(s.last_prewarm["applied"])
        self.assertEqual(s.history_start, plan["start"])
        self.assertTrue(llm.prompts[-1].startswith(prefix))           # the cached prefix matches the real prompt
        self.assertTrue(prefix.endswith("<turn|>\n"))

    def test_summary_is_waited_for_and_in_the_prefix(self):
        class Runner:                                                  # jobs are run by this test, not a thread
            def pause(self):
                pass

            def resume(self):
                pass
        s, store, llm = self.setup_chat()
        s.runner = Runner()
        plan = s._after_reply(self.bp(s, self.hist_tokens(s) + 100))
        time.sleep(0.4)
        self.assertEqual(s._prewarm.status, "waiting")               # the summary job is not done yet
        self.assertEqual(llm.prewarms, [])
        drain(s)                                                       # the summary (and nothing else) is written
        pw = self.wait(s)
        self.assertEqual(pw.status, "done")
        summary = store.db.one("SELECT text FROM summaries WHERE up_to_message_id=?", (plan["last_cut"],))[0]
        self.assertIn(summary, llm.prewarms[0]["prompt"])
        run(s.turn("And now?"))
        self.assertTrue(s.last_prewarm["applied"])
        self.assertIn(summary, llm.prompts[-1])
        self.assertTrue(llm.prompts[-1].startswith(llm.prewarms[0]["prompt"]))

    def test_cancelled_at_once_when_the_player_sends(self):
        s, store, llm = self.setup_chat()
        llm.hold = True
        start_before = s.history_start
        s._after_reply(self.bp(s, self.hist_tokens(s) + 100))
        for _ in range(50):
            if llm.prewarms:
                break
            time.sleep(0.02)
        self.assertEqual(len(llm.prewarms), 1)                         # the prewarm is "processing"
        t0 = time.perf_counter()
        run(s.turn("Wait!"))
        self.assertLess(time.perf_counter() - t0, 1.5)
        self.assertEqual(llm.prewarm_closed, [True])                   # its request was closed
        self.assertFalse(s.last_prewarm["applied"])
        self.assertEqual(s.last_prewarm["status"], "cancelled")
        self.assertEqual(s.history_start, start_before)                # the engine trims on its own, as before

    def test_history_changed_since_is_not_used(self):
        s, store, llm = self.setup_chat()
        s._after_reply(self.bp(s, self.hist_tokens(s) + 100))
        pw = self.wait(s)
        self.assertEqual(pw.status, "done")
        s.switch_to(reply_ids(s)[-2])                                  # another place in the chat: dropped
        self.assertIsNone(s._prewarm)
        start = s.history_start
        run(s.turn("Hm?"))
        self.assertIsNone(s.last_prewarm)
        self.assertEqual(s.history_start, start)

    def test_regenerate_after_a_prewarm_still_works(self):
        s, store, llm = self.setup_chat()
        plan = s._after_reply(self.bp(s, self.hist_tokens(s) + 100))
        self.wait(s)
        n = len([m for m in store.path(s.chat_id) if m["role"] == "model"])
        run(s.regenerate())
        self.assertTrue(s.last_prewarm["applied"])
        self.assertEqual(len([m for m in store.path(s.chat_id) if m["role"] == "model"]), n)
        self.assertEqual(s.history_start, plan["start"])

    def test_in_real_turns_through_the_engine_hook(self):
        # a small context: the history budget is about 500 tokens, so a trim comes after a few exchanges
        replies = [f'Jinyun: "Again, number {i}. Keep your elbow up and your feet wide apart."' for i in range(40)]
        s, store, llm = make(replies=replies, improvements={"prewarm_trim": True}, context=5000)
        used, ready = 0, None
        for i in range(14):
            run(s.turn("*I practise the first form in the yard and think about the long winter ahead*"))
            if s.last_prewarm and s.last_prewarm["applied"]:
                used += 1
                self.assertTrue(llm.prompts[-1].startswith(ready))
                self.assertTrue(s.last_stats["trimmed"] is False)        # the window had already moved
            ready = None
            if s._prewarm is not None:                    # the player "types" until the prewarm is done
                s._prewarm.thread.join(5)
                ready = llm.prewarms[-1]["prompt"]
        self.assertGreaterEqual(len(llm.prewarms), 1)
        self.assertGreaterEqual(used, 1)

    def test_a_failed_prewarm_never_breaks_the_chat(self):
        s, store, llm = self.setup_chat()

        def boom(*a, **k):
            raise RuntimeError("server gone")
            yield
        s.llm = type("L", (), {"stream": staticmethod(boom), "count": llm.count})()
        s._after_reply(self.bp(s, self.hist_tokens(s) + 100))
        pw = self.wait(s)
        self.assertTrue(pw.status.startswith("failed"))
        s.llm = llm
        start = s.history_start
        run(s.turn("Still fine?"))
        self.assertFalse(s.last_prewarm["applied"])
        self.assertEqual(s.history_start, start)


if __name__ == "__main__":
    unittest.main()
