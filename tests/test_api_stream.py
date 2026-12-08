"""Phase 5 STREAM: the reply queue, SSE events with ids and resume, finish-on-disconnect, client_message_id dedupe,
stop and regenerate, and the schema 3 -> 4 migration. Fake models only, real HTTP on an ephemeral 127.0.0.1 port.
Owner: STREAM.

The chat endpoints (CHATS) are not needed: a small local test route calls api.streams.submit(...) directly."""
import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from api_helpers import ApiHarness, EOS, FakeLLM, PERSONA, STORY_CHARACTER, STORY_STORY  # noqa: E402
from server.api import stream as stream_mod  # noqa: E402
from server.api.http import ApiError, json_response, reject_unknown  # noqa: E402

from server.memory import db as dbmod  # noqa: E402
from server.memory.db import Database, SCHEMA_VERSION  # noqa: E402

REPLY = '**Rain hits the courtyard.**\nJinyun: "Again. From the first stance."\nJinyun: "Slower this time."'
SECRET = "PURPLE-OTTER-7731"            # a marker that must never reach a log or api_requests.error


class GatedLLM(FakeLLM):
    """Chat requests yield their first line, then wait on `gate` before the rest. `entered` is set when a chat
    request has sent its first line. Counts how many chat requests run at the same time."""

    def __init__(self, replies=()):
        super().__init__(replies)
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.gate_first = False                 # True: wait on the gate before the first line too
        self.active = 0
        self.max_active = 0
        self._g = threading.Lock()

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        if json_schema is not None or slot == 1:
            yield from super().stream(prompt, slot=slot, n_predict=n_predict, sampling=sampling,
                                      json_schema=json_schema)
            return
        self.prompts.append(prompt)
        r = self.replies.pop(0) if self.replies else 'Jinyun: "Again."'
        with self._g:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            lines = r.split("\n")
            if self.gate_first:
                self.entered.set()
                self.gate.wait(10)
            yield lines[0] + "\n", None
            self.entered.set()
            self.gate.wait(10)
            for ln in lines[1:]:
                yield ln + "\n", None
            yield "", EOS
        finally:
            with self._g:
                self.active -= 1


class FakeSupervisor:
    """A supervisor that starts 'unloaded' (or 'error') and becomes ready on ensure_ready."""

    def __init__(self, state="unloaded", fail=None):
        self.state = state
        self.fail = fail
        self.touches = 0

    def status(self):
        return {"state": self.state, "error": None, "model": "fake.gguf", "since": time.time(), "restarts": 0,
                "last_load_s": 7.5}

    def ensure_ready(self, timeout=None):
        if self.fail:
            from server.api.run import ModelUnavailable
            raise ModelUnavailable(self.fail)
        self.state = "ready"

    def touch(self):
        self.touches += 1

    def start(self):
        pass

    def stop(self):
        pass


def add_test_route(h):
    """POST /v1/_test/chats/{chat_id}/{action}: {"client_message_id", "text"?} -> api.streams.submit(...)."""

    def handler(req):
        data = req.json()
        reject_unknown(data, ("client_message_id", "text", "boom"))
        cid, action = req.params["chat_id"], req.params["action"]
        text = data.get("text", "")
        if action == "send":
            if data.get("boom"):
                def run(s):
                    raise RuntimeError(f"bug with {SECRET}")
            else:
                def run(s):
                    return s.turn(text)
        elif action == "regenerate":
            def run(s):
                return s.regenerate()
        else:
            raise ApiError(400, "bad_request", "unknown test action")
        s = req.api.streams.submit(cid, action, data["client_message_id"], run, request={"text": text})
        return json_response({"stream": s.to_json()}, 200 if s.duplicate else 202)

    h.api.router.post("/v1/_test/chats/{chat_id:int}/{action}", handler)


def wait_for(pred, timeout=10.0, step=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


class StreamTestBase(unittest.TestCase):
    llm_replies = (REPLY,)
    gated = False
    harness_kw = {}

    def setUp(self):
        self.llm = GatedLLM(self.llm_replies) if self.gated else FakeLLM(self.llm_replies)
        self.h = ApiHarness(llm=self.llm, **self.harness_kw)
        add_test_route(self.h)
        self.chat = self.h.api.sessions.create(STORY_CHARACTER, PERSONA)

    def tearDown(self):
        if self.gated:
            self.llm.gate.set()
        self.h.close()

    def new_chat(self, story=STORY_CHARACTER):
        return self.h.api.sessions.create(story, PERSONA)

    def send(self, cmid, text="I'm ready.", chat=None, action="send", **extra):
        return self.h.request("POST", f"/v1/_test/chats/{chat or self.chat}/{action}",
                              json_body={"client_message_id": cmid, "text": text, **extra})

    def wait_final(self, sid, timeout=10):
        ok = wait_for(lambda: (self.h.api.streams.info(sid) or {}).get("status") in stream_mod.FINAL, timeout)
        self.assertTrue(ok, f"stream {sid} did not finish")
        return self.h.api.streams.info(sid)

    def row(self, sid):
        return self.h.api.db.one("SELECT * FROM api_requests WHERE stream_id=?", (sid,))


# ---------------------------------------------------------------------------------------------------- migration
class MigrationTests(unittest.TestCase):
    def test_3_to_4_adds_tables_and_keeps_data(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "mimir.db")
        conn = sqlite3.connect(path, isolation_level=None)
        for script in (dbmod.SCHEMA_V1, dbmod.SCHEMA_V2, dbmod.SCHEMA_V3):
            for stmt in dbmod._split(script):
                conn.execute(stmt)
        conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '3')")
        conn.execute("INSERT INTO chats(story_id, player_id, title, created, updated) VALUES ('s','p','t',0,0)")
        conn.execute("INSERT INTO messages(chat_id, role, raw_text, created) VALUES (1,'user','hello',0)")
        conn.close()
        db = Database(path)
        try:
            self.assertEqual(db.version(), SCHEMA_VERSION)
            self.assertGreaterEqual(SCHEMA_VERSION, 4)
            tables = {r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"api_requests", "favorites", "recent_searches"} <= tables)
            self.assertEqual(db.one("SELECT raw_text FROM messages WHERE id=1")[0], "hello")
            cols = [r[1] for r in db.query("PRAGMA table_info(api_requests)")]
            self.assertEqual(cols, ["id", "chat_id", "client_message_id", "action", "request_hash", "stream_id",
                                    "status", "user_message_id", "reply_message_id", "error", "created", "finished"])
            with db.transaction() as c:
                c.execute("INSERT INTO api_requests(chat_id, client_message_id, action, request_hash, created) "
                          "VALUES (1,'x','send','h',0)")
            row = db.one("SELECT status, error FROM api_requests")
            self.assertEqual((row["status"], row["error"]), ("queued", ""))
            with self.assertRaises(sqlite3.IntegrityError):          # unique per (chat, client_message_id)
                with db.transaction() as c:
                    c.execute("INSERT INTO api_requests(chat_id, client_message_id, action, request_hash, created) "
                              "VALUES (1,'x','send','h2',0)")
            with db.transaction() as c:                                # a chat delete removes its rows
                c.execute("DELETE FROM messages WHERE chat_id=1")
                c.execute("DELETE FROM chats WHERE id=1")
            self.assertEqual(db.one("SELECT COUNT(*) FROM api_requests")[0], 0)
            db.close()
            db = Database(path)                                        # opening again changes nothing
            self.assertEqual(db.version(), SCHEMA_VERSION)
        finally:
            db.close()


# ---------------------------------------------------------------------------------------------------- basics
class BasicStreamTests(StreamTestBase):
    def test_send_events_and_saved_reply(self):
        r = self.send("cm-1")
        self.assertEqual(r.status, 202)
        s = r.json["stream"]
        self.assertRegex(s["stream_id"], r"^s_[0-9a-f]{16}$")
        self.assertEqual((s["chat_id"], s["action"], s["duplicate"]), (self.chat, "send", False))
        self.assertEqual(s["events_url"], f"/v1/streams/{s['stream_id']}/events")
        evs = self.h.sse(s["events_url"])
        names = [e[1] for e in evs]
        self.assertEqual(names[0], "queued")
        self.assertEqual(names[1], "started")
        self.assertEqual(names[-1], "done")
        self.assertEqual([e[0] for e in evs], list(range(1, len(evs) + 1)))
        for _, _, data in evs:
            self.assertEqual(data["stream_id"], s["stream_id"])
        lines = [d for _, n, d in evs if n == "line"]
        self.assertEqual([d["index"] for d in lines], [0, 1, 2])
        self.assertEqual(lines[0]["block"]["type"], "direction")
        self.assertEqual(lines[1]["block"]["name"], "Jinyun")
        done = evs[-1][2]
        self.assertEqual(set(done), {"stream_id", "status", "user_message_id", "reply_message_id", "lines", "error",
                                     "result", "status_line"})   # status_line: Phase 5 review (OOC screen 16)
        self.assertEqual((done["status"], done["lines"], done["error"]), ("done", 3, None))
        self.assertTrue(all(d["message_id"] == done["reply_message_id"] for d in lines))
        store = self.h.api.store
        reply = store.message(done["reply_message_id"])
        self.assertEqual((reply["role"], reply["status"]), ("model", "complete"))
        self.assertEqual(reply["parent_id"], done["user_message_id"])
        self.assertEqual(store.message(done["user_message_id"])["raw_text"], "I'm ready.")
        # the info endpoint and the api_requests row agree
        info = self.h.request("GET", f"/v1/streams/{s['stream_id']}").json["stream"]
        self.assertEqual((info["status"], info["last_event_id"], info["reply_message_id"]),
                         ("done", len(evs), done["reply_message_id"]))
        self.assertRegex(info["created"], r"^\d{4}-\d\d-\d\dT")
        row = self.row(s["stream_id"])
        self.assertEqual((row["status"], row["reply_message_id"], row["user_message_id"], row["error"]),
                         ("done", done["reply_message_id"], done["user_message_id"], ""))
        self.assertIsNotNone(row["finished"])

    def test_unknown_stream_and_bad_client_id(self):
        r = self.h.request("GET", "/v1/streams/s_0000000000000000")
        self.assertEqual((r.status, r.json["error"]["code"]), (404, "stream_not_found"))
        r = self.h.request("GET", "/v1/streams/nonsense/events")
        self.assertEqual((r.status, r.json["error"]["code"]), (404, "stream_not_found"))
        r = self.h.request("POST", "/v1/streams/s_0000000000000000/stop")
        self.assertEqual(r.status, 404)
        for bad in ("", "has space", "x" * 65, "semi;colon"):
            r = self.send(bad)
            self.assertEqual((r.status, r.json["error"]["code"]), (400, "invalid_field"), bad)
        self.assertEqual(self.h.api.db.one("SELECT COUNT(*) FROM api_requests")[0], 0)

    def test_needs_token(self):
        r = self.send("cm-1")
        sid = r.json["stream"]["stream_id"]
        self.wait_final(sid)
        for path in (f"/v1/streams/{sid}", f"/v1/streams/{sid}/events", "/v1/queue"):
            self.assertEqual(self.h.request("GET", path, auth=False).status, 401, path)
        self.assertEqual(self.h.request("POST", f"/v1/streams/{sid}/stop", auth=False).status, 401)

    def test_resume_with_last_event_id_and_after(self):
        sid = self.send("cm-1").json["stream"]["stream_id"]
        full = self.h.sse(f"/v1/streams/{sid}/events")
        self.assertEqual(full[-1][1], "done")
        part = self.h.sse(f"/v1/streams/{sid}/events", last_event_id=3)
        self.assertEqual(part, [e for e in full if e[0] > 3])
        part2 = self.h.sse(f"/v1/streams/{sid}/events?after=3")
        self.assertEqual(part2, part)
        # resuming after the last id of a finished stream gives nothing and ends at once
        t0 = time.time()
        self.assertEqual(self.h.sse(f"/v1/streams/{sid}/events", last_event_id=full[-1][0]), [])
        self.assertLess(time.time() - t0, 3)
        r = self.h.request("GET", f"/v1/streams/{sid}/events?after=abc")
        self.assertEqual((r.status, r.json["error"]["code"]), (400, "invalid_field"))

    def test_sse_headers(self):
        sid = self.send("cm-1").json["stream"]["stream_id"]
        self.wait_final(sid)
        c = self.h.conn()
        try:
            c.request("GET", f"/v1/streams/{sid}/events", headers={"Authorization": f"Bearer {self.h.token}"})
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertTrue(r.getheader("Content-Type").startswith("text/event-stream"))
            self.assertEqual(r.getheader("Cache-Control"), "no-store")
            body = r.read().decode("utf-8")
            self.assertIn("retry: 3000", body)
            self.assertIn("event: done", body)
        finally:
            c.close()

    def test_regenerate_through_the_queue(self):
        self.llm.replies = [REPLY, 'Jinyun: "No. Again, and properly."']
        first = self.h.sse(self.send("cm-1").json["stream"]["events_url"])[-1][2]
        r = self.send("cm-2", text="", action="regenerate")
        self.assertEqual(r.status, 202)
        self.assertEqual(r.json["stream"]["action"], "regenerate")
        evs = self.h.sse(r.json["stream"]["events_url"])
        done = evs[-1][2]
        self.assertEqual(done["status"], "done")
        self.assertNotEqual(done["reply_message_id"], first["reply_message_id"])
        self.assertEqual(done["user_message_id"], first["user_message_id"])
        store = self.h.api.store
        self.assertEqual(store.message(done["reply_message_id"])["parent_id"], first["user_message_id"])
        self.assertEqual(store.chat(self.chat)["active_message_id"], done["reply_message_id"])
        self.assertEqual([d["block"]["text"] for _, n, d in evs if n == "line"], ["No. Again, and properly."])

    def test_engine_error_is_a_notice_then_failed(self):
        # nothing to regenerate in a fresh chat? The opening is a reply, so use a chat whose leaf is the user line:
        # simplest engine error: an empty message
        r = self.send("cm-1", text="   ")
        evs = self.h.sse(r.json["stream"]["events_url"])
        names = [e[1] for e in evs]
        self.assertIn("notice", names)
        notice = next(d for _, n, d in evs if n == "notice")
        self.assertTrue(notice["message"])
        done = evs[-1][2]
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["error"]["code"], "generation_failed")
        self.assertEqual(done["error"]["message"], notice["message"])
        row = self.row(r.json["stream"]["stream_id"])
        self.assertEqual((row["status"], row["error"]), ("failed", "generation_failed"))

    def test_side_note_answer_has_no_message_id(self):
        self.llm.replies = ["(Understood: Jinyun stays strict but fair.)"]
        r = self.send("cm-1", text="(keep Jinyun strict but not cruel)")
        evs = self.h.sse(r.json["stream"]["events_url"])
        lines = [d for _, n, d in evs if n == "line"]
        self.assertTrue(lines)
        self.assertTrue(all(d["message_id"] is None for d in lines))
        self.assertEqual(lines[-1]["block"]["type"], "note")
        done = evs[-1][2]
        self.assertEqual((done["status"], done["reply_message_id"]), ("done", None))

    def test_run_exception_fails_without_text_in_logs_or_db(self):
        r = self.send("cm-1", boom=True)
        sid = r.json["stream"]["stream_id"]
        done = self.h.sse(f"/v1/streams/{sid}/events")[-1][2]
        self.assertEqual((done["status"], done["error"]["code"]), ("failed", "internal_error"))
        self.assertNotIn(SECRET, json.dumps(done))
        self.assertEqual(self.row(sid)["error"], "internal_error")
        # the worker is still alive: the next reply works
        self.assertEqual(self.h.sse(self.send("cm-2").json["stream"]["events_url"])[-1][2]["status"], "done")

    def test_no_text_or_stats_in_api_requests_or_logs(self):
        self.llm.replies = [f'Jinyun: "The word is {SECRET}."']
        sid = self.send("cm-1", text=f"Tell me {SECRET}.").json["stream"]["stream_id"]
        evs = self.h.sse(f"/v1/streams/{sid}/events")
        self.assertEqual(evs[-1][2]["status"], "done")
        self.send("cm-2", text=f"   ")                      # an engine error
        self.send("cm-3", boom=True, chat=self.new_chat())  # an exception carrying the marker
        self.assertTrue(wait_for(lambda: not self.h.api.streams.busy()))
        for row in self.h.api.db.query("SELECT * FROM api_requests"):
            for k in row.keys():
                self.assertNotIn(SECRET, str(row[k]))
            self.assertIn(row["error"], ("", "generation_failed", "internal_error"))
        for e in evs:                                      # engine stats never reach the events
            self.assertNotIn("stats", e[2])
            self.assertNotIn("parts", e[2])
        log_dir = os.path.join(self.h.userdata, "logs")
        for name in os.listdir(log_dir):
            with open(os.path.join(log_dir, name), encoding="utf-8", errors="replace") as f:
                text = f.read()
            self.assertNotIn(SECRET, text, name)
            self.assertNotIn("Tell me", text, name)
        with open(os.path.join(log_dir, "api.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertIn(f"STREAM {sid} chat={self.chat} send done lines=1", log)

    def test_expired_stream_gives_410(self):
        sid = self.send("cm-1").json["stream"]["stream_id"]
        self.wait_final(sid)
        mgr = self.h.api.streams
        with mgr._cond:
            mgr._items[sid].finished -= mgr.keep_seconds + 1
        r = self.h.request("GET", f"/v1/streams/{sid}/events")
        self.assertEqual((r.status, r.json["error"]["code"]), (410, "stream_expired"))
        info = self.h.request("GET", f"/v1/streams/{sid}").json["stream"]   # still known from api_requests
        self.assertEqual((info["status"], info["position"]), ("done", 0))


# ---------------------------------------------------------------------------------------------------- dedupe
class DedupeTests(StreamTestBase):
    def test_same_id_same_request_runs_once(self):
        r1 = self.send("cm-1")
        r2 = self.send("cm-1")
        self.assertEqual((r1.status, r2.status), (202, 200))
        self.assertTrue(r2.json["stream"]["duplicate"])
        self.assertEqual(r1.json["stream"]["stream_id"], r2.json["stream"]["stream_id"])
        self.wait_final(r1.json["stream"]["stream_id"])
        r3 = self.send("cm-1")
        self.assertEqual((r3.status, r3.json["stream"]["status"]), (200, "done"))
        self.assertEqual(len(self.llm.prompts), 1)
        users = [m for m in self.h.api.store.path(self.chat) if m["raw_text"] == "I'm ready."]
        self.assertEqual(len(users), 1)

    def test_same_id_different_request_is_409(self):
        sid = self.send("cm-1").json["stream"]["stream_id"]
        self.wait_final(sid)
        r = self.send("cm-1", text="Something else.")
        self.assertEqual((r.status, r.json["error"]["code"]), (409, "client_message_id_reused"))
        r = self.send("cm-1", text="I'm ready.", action="regenerate")
        self.assertEqual((r.status, r.json["error"]["code"]), (409, "client_message_id_reused"))
        self.assertEqual(len(self.llm.prompts), 1)

    def test_same_id_in_another_chat_is_a_new_request(self):
        a = self.send("cm-1").json["stream"]
        other = self.new_chat()
        b = self.send("cm-1", chat=other).json["stream"]
        self.assertNotEqual(a["stream_id"], b["stream_id"])
        self.assertFalse(b["duplicate"])

    def test_dedupe_survives_a_restart(self):
        sid = self.send("cm-1").json["stream"]["stream_id"]
        self.wait_final(sid)
        self.h.api.streams.stop()
        fresh = stream_mod.StreamManager(self.h.api)       # a new process: nothing in memory
        self.h.api.streams = fresh
        fresh.start()
        r = self.send("cm-1")
        self.assertEqual(r.status, 200)
        s = r.json["stream"]
        self.assertEqual((s["stream_id"], s["status"], s["duplicate"], s["position"]), (sid, "done", True, 0))
        self.assertEqual(len(self.llm.prompts), 1)
        r = self.send("cm-1", text="changed")
        self.assertEqual(r.json["error"]["code"], "client_message_id_reused")
        info = self.h.request("GET", f"/v1/streams/{sid}").json["stream"]
        self.assertEqual(info["status"], "done")
        self.assertEqual(self.h.request("GET", f"/v1/streams/{sid}/events").status, 410)

    def test_interrupted_marking_on_start(self):
        h = self.h
        h.api.streams.stop()
        with h.api.db.transaction() as c:
            for i, st in enumerate(("queued", "running", "done", "failed")):
                c.execute("INSERT INTO api_requests(chat_id, client_message_id, action, request_hash, stream_id, "
                          "status, created) VALUES (?,?,?,?,?,?,?)",
                          (self.chat, f"old-{i}", "send", "h", f"s_{i:016x}", st, time.time()))
        fresh = stream_mod.StreamManager(h.api)
        h.api.streams = fresh
        fresh.start()
        got = {r["client_message_id"]: r["status"] for r in h.api.db.query("SELECT * FROM api_requests")}
        self.assertEqual(got, {"old-0": "interrupted", "old-1": "interrupted", "old-2": "done", "old-3": "failed"})
        info = h.request("GET", f"/v1/streams/s_{1:016x}").json["stream"]
        self.assertEqual(info["status"], "interrupted")
        self.assertIsNotNone(info["finished"])
        self.assertFalse(fresh.busy())
        # an interrupted id sent again answers with that stream, runs nothing
        r = self.h.request("POST", f"/v1/_test/chats/{self.chat}/send",
                           json_body={"client_message_id": "old-1", "text": ""})
        self.assertEqual(r.json["error"]["code"], "client_message_id_reused")    # hash "h" differs
        with h.api.db.transaction() as c:
            c.execute("UPDATE api_requests SET request_hash=? WHERE client_message_id='old-1'",
                      (stream_mod.request_hash("send", {"text": ""}),))
        r = self.h.request("POST", f"/v1/_test/chats/{self.chat}/send",
                           json_body={"client_message_id": "old-1", "text": ""})
        self.assertEqual((r.status, r.json["stream"]["status"]), (200, "interrupted"))

    def test_session_marks_pending_reply_partial_after_restart(self):
        # a reply left 'pending' by a crash is 'partial' when the chat is opened again (PersistentSession.load)
        store = self.h.api.store
        leaf = store.chat(self.chat)["active_message_id"]
        mid = store.add_message(self.chat, leaf, "user", "hi", prompt_text="hi")
        rid = store.add_message(self.chat, mid, "model", 'Jinyun: "Half', status="pending")
        self.h.api.sessions.forget(self.chat)
        with self.h.api.sessions.use(self.chat):
            pass
        self.assertEqual(store.message(rid)["status"], "partial")


# ---------------------------------------------------------------------------------------------------- queue
class QueueTests(StreamTestBase):
    gated = True
    llm_replies = (REPLY, REPLY, REPLY, REPLY)

    def test_order_positions_and_one_at_a_time(self):
        c2, c3 = self.new_chat(), self.new_chat(STORY_STORY)
        a = self.send("a").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        b = self.send("b", chat=c2).json["stream"]
        c = self.send("c", chat=c3).json["stream"]
        self.assertEqual((b["status"], b["position"]), ("queued", 1))
        self.assertEqual((c["status"], c["position"]), ("queued", 2))
        mgr = self.h.api.streams
        self.assertTrue(mgr.busy())
        self.assertEqual(mgr.queue_info(), {"running": a["stream_id"], "running_chat_id": self.chat, "waiting": 2})
        q = self.h.request("GET", "/v1/queue").json
        self.assertEqual(q["running"]["stream_id"], a["stream_id"])
        self.assertEqual(q["running"]["status"], "running")
        self.assertEqual([(w["stream_id"], w["position"]) for w in q["waiting"]],
                         [(b["stream_id"], 1), (c["stream_id"], 2)])
        self.assertEqual(mgr.active_for_chat(c3), {"stream_id": c["stream_id"], "status": "queued", "position": 2})
        self.llm.gate.set()
        for s in (a, b, c):
            self.wait_final(s["stream_id"])
        self.assertEqual(self.llm.max_active, 1)
        ev_c = self.h.sse(c["events_url"])
        self.assertEqual([(n, d.get("position")) for _, n, d in ev_c if n == "queued"], [("queued", 2), ("queued", 1)])
        ev_b = self.h.sse(b["events_url"])
        self.assertEqual([d["position"] for _, n, d in ev_b if n == "queued"], [1])
        # FIFO: a finished before b started, b before c
        fin = {s["stream_id"]: self.h.api.streams._items[s["stream_id"]].finished for s in (a, b, c)}
        self.assertLessEqual(fin[a["stream_id"]], fin[b["stream_id"]])
        self.assertLessEqual(fin[b["stream_id"]], fin[c["stream_id"]])
        self.assertFalse(mgr.busy())
        self.assertIsNone(mgr.active_for_chat(c3))

    def test_chat_busy(self):
        a = self.send("a").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        r = self.send("b")
        self.assertEqual((r.status, r.json["error"]["code"]), (409, "chat_busy"))
        # a retry of the running request is still a duplicate, not busy
        r = self.send("a")
        self.assertEqual((r.status, r.json["stream"]["duplicate"], r.json["stream"]["status"]), (200, True, "running"))
        # quick actions on the chat are refused while it is being written
        with self.assertRaises(ApiError) as e:
            with self.h.api.sessions.use(self.chat, wait=0.1):
                pass
        self.assertEqual(e.exception.code, "chat_busy")
        self.llm.gate.set()
        self.wait_final(a["stream_id"])
        self.assertEqual(self.send("b").status, 202)

    def test_queue_full(self):
        self.h.api.streams.max_queue = 1
        self.send("a")
        self.assertTrue(self.llm.entered.wait(5))
        self.assertEqual(self.send("b", chat=self.new_chat()).status, 202)
        r = self.send("c", chat=self.new_chat())
        self.assertEqual((r.status, r.json["error"]["code"]), (503, "queue_full"))
        self.assertEqual(self.h.api.db.one("SELECT COUNT(*) FROM api_requests WHERE client_message_id='c'")[0], 0)

    def test_live_follow(self):
        a = self.send("a").json["stream"]
        got = []

        def read():
            got.extend(self.h.sse(a["events_url"], timeout=15))

        t = threading.Thread(target=read)
        t.start()
        self.assertTrue(self.llm.entered.wait(5))
        time.sleep(0.2)
        self.llm.gate.set()
        t.join(15)
        names = [n for _, n, _ in got]
        self.assertEqual(names[0], "queued")
        self.assertEqual(names[-1], "done")
        self.assertEqual(names.count("line"), 3)

    def test_ping_comment_while_waiting(self):
        self.h.api.streams.ping_seconds = 0.1
        a = self.send("a").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        c = self.h.conn(5)
        try:
            c.request("GET", a["events_url"], headers={"Authorization": f"Bearer {self.h.token}"})
            r = c.getresponse()
            buf = b""
            end = time.time() + 5
            while b": ping" not in buf and time.time() < end:
                buf += r.fp.readline()
            self.assertIn(b": ping", buf)
        finally:
            c.close()

    def test_disconnect_mid_reply_still_finishes_and_saves(self):
        a = self.send("a").json["stream"]
        c = self.h.conn(5)
        c.request("GET", a["events_url"], headers={"Authorization": f"Bearer {self.h.token}"})
        r = c.getresponse()
        seen = b""
        end = time.time() + 5
        while b"event: line" not in seen and time.time() < end:
            seen += r.fp.readline()
        self.assertIn(b"event: line", seen)
        c.sock.close()                      # the phone drops in the middle of the reply
        c.close()
        time.sleep(0.2)
        self.llm.gate.set()
        info = self.wait_final(a["stream_id"])
        self.assertEqual(info["status"], "done")
        reply = self.h.api.store.message(info["reply_message_id"])
        self.assertEqual(reply["status"], "complete")
        self.assertEqual(len(reply["blocks"]), 3)
        self.assertIn("Slower this time.", reply["raw_text"])
        # the phone comes back and resumes after the last event it saw
        evs = self.h.sse(a["events_url"], last_event_id=3)
        self.assertEqual([n for _, n, _ in evs], ["line", "line", "done"])

    def test_stop_while_queued(self):
        c2, c3 = self.new_chat(), self.new_chat()
        a = self.send("a").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        b = self.send("b", chat=c2).json["stream"]
        c = self.send("c", chat=c3).json["stream"]
        r = self.h.request("POST", f"/v1/streams/{b['stream_id']}/stop")
        self.assertEqual(r.status, 200)
        self.assertEqual((r.json["stream"]["status"], r.json["stream"]["position"]), ("cancelled", 0))
        self.assertEqual(self.row(b["stream_id"])["status"], "cancelled")
        self.assertEqual(self.h.api.streams.active_for_chat(c3)["position"], 1)
        ev_b = self.h.sse(b["events_url"])
        self.assertEqual([n for _, n, _ in ev_b], ["queued", "done"])
        self.assertEqual(ev_b[-1][2]["status"], "cancelled")
        self.llm.gate.set()
        self.wait_final(c["stream_id"])
        ev_c = self.h.sse(c["events_url"])
        self.assertEqual([d["position"] for _, n, d in ev_c if n == "queued"], [2, 1])
        self.assertEqual(len(self.llm.prompts), 2)      # b never ran
        # stopping again (finished) changes nothing
        r = self.h.request("POST", f"/v1/streams/{b['stream_id']}/stop")
        self.assertEqual(r.json["stream"]["status"], "cancelled")

    def test_stop_while_running_keeps_lines(self):
        a = self.send("a").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        self.assertTrue(wait_for(lambda: self.h.api.streams.info(a["stream_id"])["last_event_id"] >= 3))
        threading.Timer(0.3, self.llm.gate.set).start()
        r = self.h.request("POST", f"/v1/streams/{a['stream_id']}/stop")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json["stream"]["status"], "stopped")
        evs = self.h.sse(a["events_url"])
        done = evs[-1][2]
        self.assertEqual((done["status"], done["lines"]), ("stopped", 1))
        reply = self.h.api.store.message(done["reply_message_id"])
        self.assertEqual(reply["status"], "complete")
        self.assertTrue(reply["meta"].get("stopped"))
        self.assertEqual(len(reply["blocks"]), 1)
        self.assertEqual(self.row(a["stream_id"])["status"], "stopped")

    def test_stop_before_the_session_started(self):
        # the stop flag is set while the item is running but before the engine turn began (Session._begin_turn
        # clears the session's stop flag): the stop must still apply
        mgr = self.h.api.streams
        sup = self.h.api.supervisor
        hold, release = threading.Event(), threading.Event()
        orig = sup.ensure_ready

        def slow_ready(timeout=None):
            hold.set()
            release.wait(5)
            return orig(timeout)

        sup.ensure_ready = slow_ready
        a = self.send("a").json["stream"]
        self.assertTrue(hold.wait(5))
        with mgr._cond:
            mgr._items[a["stream_id"]].stop_requested = True
        release.set()
        info = self.wait_final(a["stream_id"])
        self.assertEqual(info["status"], "cancelled")
        self.assertEqual(self.llm.prompts, [])

    def test_stop_before_the_first_line(self):
        # stop asked after the turn began but before any line came (no event yet for the worker to re-apply it
        # after): stop_stream sets it on the session itself. Nothing is written; my message stays, unanswered.
        self.llm.gate_first = True
        a = self.send("a", text="Wait for me.").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        threading.Timer(0.3, self.llm.gate.set).start()
        st = self.h.api.streams.stop_stream(a["stream_id"])
        self.assertEqual(st, "stopped")
        info = self.h.api.streams.info(a["stream_id"])
        self.assertIsNone(info["reply_message_id"])
        um = self.h.api.store.message(info["user_message_id"])
        self.assertEqual((um["role"], um["raw_text"]), ("user", "Wait for me."))
        self.assertEqual(self.h.api.store.chat(self.chat)["active_message_id"], um["id"])
        done = self.h.sse(a["events_url"])[-1][2]
        self.assertEqual((done["status"], done["lines"]), ("stopped", 0))

    def test_chat_stop_by_chat_helper(self):
        a = self.send("a").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        act = self.h.api.streams.active_for_chat(self.chat)
        self.assertEqual((act["stream_id"], act["status"], act["position"]), (a["stream_id"], "running", 0))

    def test_shutdown_stops_running_and_cancels_queued(self):
        a = self.send("a").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        b = self.send("b", chat=self.new_chat()).json["stream"]
        threading.Timer(0.3, self.llm.gate.set).start()
        mgr = self.h.api.streams
        mgr.stop(timeout=10)
        self.assertEqual(mgr.info(a["stream_id"])["status"], "stopped")
        self.assertEqual(mgr.info(b["stream_id"])["status"], "cancelled")
        self.assertEqual(self.row(a["stream_id"])["status"], "stopped")
        self.assertEqual(self.row(b["stream_id"])["status"], "cancelled")
        r = self.send("c", chat=self.new_chat())
        self.assertEqual(r.status, 503)


# ---------------------------------------------------------------------------------------------------- model
class ModelLoadTests(unittest.TestCase):
    def test_loading_event_then_reply(self):
        sup = FakeSupervisor("unloaded")
        h = ApiHarness(replies=[REPLY], supervisor=sup)
        try:
            add_test_route(h)
            chat = h.api.sessions.create(STORY_CHARACTER, PERSONA)
            s = h.request("POST", f"/v1/_test/chats/{chat}/send",
                          json_body={"client_message_id": "x", "text": "Hi."}).json["stream"]
            evs = h.sse(s["events_url"])
            names = [n for _, n, _ in evs]
            self.assertEqual(names[:3], ["queued", "loading", "started"])
            self.assertEqual(evs[1][2]["expected_seconds"], 7.5)
            self.assertEqual(evs[-1][2]["status"], "done")
            self.assertTrue(wait_for(lambda: sup.touches >= 2))      # before the reply and after it
        finally:
            h.close()

    def test_model_unavailable(self):
        sup = FakeSupervisor("error", fail="The model file is missing.")
        h = ApiHarness(replies=[REPLY], supervisor=sup)
        try:
            add_test_route(h)
            chat = h.api.sessions.create(STORY_CHARACTER, PERSONA)
            s = h.request("POST", f"/v1/_test/chats/{chat}/send",
                          json_body={"client_message_id": "x", "text": "Hi."}).json["stream"]
            evs = h.sse(s["events_url"])
            done = evs[-1][2]
            self.assertEqual((done["status"], done["error"]["code"]), ("failed", "model_unavailable"))
            self.assertEqual(done["error"]["message"], "The model file is missing.")
            self.assertNotIn("started", [n for _, n, _ in evs])
            self.assertEqual(h.api.db.one("SELECT error FROM api_requests")[0], "model_unavailable")
            self.assertEqual(h.llm.prompts, [])
        finally:
            h.close()

    def test_deleted_chat_fails_cleanly(self):
        h = ApiHarness(llm=GatedLLM([REPLY]))
        try:
            add_test_route(h)
            c1 = h.api.sessions.create(STORY_CHARACTER, PERSONA)
            c2 = h.api.sessions.create(STORY_CHARACTER, PERSONA)
            a = h.request("POST", f"/v1/_test/chats/{c1}/send",
                          json_body={"client_message_id": "x", "text": "Hi."}).json["stream"]
            self.assertTrue(h.llm.entered.wait(5))
            b = h.api.streams.submit(c2, "send", "y", lambda s: s.turn("Hi."), request={"text": "Hi."})
            with h.api.db.transaction() as c:            # the chat goes away while its reply waits
                c.execute("UPDATE chats SET active_message_id=NULL WHERE id=?", (c2,))
                c.execute("DELETE FROM messages WHERE chat_id=?", (c2,))
                c.execute("DELETE FROM chats WHERE id=?", (c2,))
            h.api.sessions.forget(c2)
            h.llm.gate.set()
            self.assertTrue(wait_for(lambda: h.api.streams.info(b.stream_id)["status"] in stream_mod.FINAL))
            info = h.api.streams.info(b.stream_id)
            self.assertEqual((info["status"], info["error"]["code"]), ("failed", "chat_not_found"))
            self.assertEqual(h.api.streams.info(a["stream_id"])["status"], "done")
        finally:
            h.close()


# ---------------------------------------------------------------------------------------------------- finish / edit
class FinishTests(StreamTestBase):
    def test_finish_result_and_edit_action(self):
        first = self.h.sse(self.send("cm-1").json["stream"]["events_url"])[-1][2]
        self.llm.replies = ['Jinyun: "Better. Again."']
        mid = first["user_message_id"]

        def finish(s, info):
            self.assertEqual(set(info), {"status", "user_message_id", "reply_message_id", "lines"})
            return {"message_id": mid, **{k: (s.last_edit or {}).get(k) for k in ("changed", "new_id", "answered")}}

        sub = self.h.api.streams.submit(self.chat, "edit", "cm-2", lambda s: s.edit_message(mid, "I'm ready now."),
                                        request={"text": "I'm ready now.", "message_id": mid}, finish=finish)
        evs = self.h.sse(sub.to_json()["events_url"])
        done = evs[-1][2]
        self.assertEqual(done["status"], "done")
        res = done["result"]
        self.assertEqual(res["message_id"], mid)
        self.assertEqual((res["changed"], res["answered"]), (True, True))
        store = self.h.api.store
        new_user = store.message(done["user_message_id"])       # a new version of my latest message, answered
        self.assertNotEqual(new_user["id"], mid)
        self.assertEqual(new_user["parent_id"], store.message(mid)["parent_id"])
        self.assertEqual(new_user["raw_text"], "I'm ready now.")
        self.assertEqual(store.message(done["reply_message_id"])["parent_id"], new_user["id"])

    def test_unknown_action_refused(self):
        with self.assertRaises(ValueError):
            self.h.api.streams.submit(self.chat, "explode", "x", lambda s: iter(()), request={})

    def test_finish_error_is_not_fatal(self):
        def finish(s, info):
            raise RuntimeError(SECRET)

        sub = self.h.api.streams.submit(self.chat, "send", "x", lambda s: s.turn("Hi."), request={"text": "Hi."},
                                        finish=finish)
        info = self.wait_final(sub.stream_id)
        self.assertEqual(info["status"], "done")
        done = self.h.sse(sub.to_json()["events_url"])[-1][2]
        self.assertIsNone(done["result"])
        with open(os.path.join(self.h.userdata, "logs", "api.log"), encoding="utf-8") as f:
            self.assertNotIn(SECRET, f.read())


if __name__ == "__main__":
    unittest.main()
