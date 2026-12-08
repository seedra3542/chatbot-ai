"""Phase 5 end to end: the real server (server.api.run.serve: supervisor, API, stream worker, HTTP on an ephemeral
127.0.0.1 port) with a fake model, driven only through the public HTTP API, as the phone and the /test page use it.
Owner: integrator.

Covers: create a chat from the fixtures, send, read the event stream to the end, drop the connection mid-reply and
resume with Last-Event-ID (and ?after=), the same client_message_id twice, two replies at once (queue), stop,
regenerate, the /test page (only /v1/ calls, no 18+ flag or content level), every endpoint refusing a missing or
wrong token, the 127.0.0.1-only bind, and API.md listing exactly the endpoints the server has.

Never starts llama-server and never uses the GPU or the real userdata/ or .env."""
import http.client
import io
import json
import os
import re
import shutil
import threading
import time
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from api_helpers import EOS, PERSONA, STORY_CHARACTER, STORY_STORY, Resp, temp_userdata, test_config  # noqa: E402
from test_persist import FakeLLM  # noqa: E402
from server.api import app as app_mod  # noqa: E402
from server.api import auth as auth_mod  # noqa: E402
from server.api.run import serve  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
REPLY_1 = '**Rain hits the courtyard.**\nJinyun: "Again. From the first stance."\nJinyun: "Slower this time."'
REPLY_2 = ('**Jinyun sheathes his blade and studies the rain.**\nJinyun: "Enough for today. Your arm is shaking."\n'
           'Jinyun: "Come back tomorrow at dawn, and do not be late again."')
MARKER = "TEAL-HERON-4417"         # chat text that must never reach a log or api_requests


class E2ELlama:
    """llama-server stand-in for the whole server: the lifecycle the supervisor uses (start, stop, healthy, proc)
    plus the engine's chat calls. With gated=True each reply sends its first line, then waits on `gate`.
    Counts how many replies run at the same time."""

    class _Proc:
        returncode = None

        def poll(self):
            return self.returncode

    def __init__(self, replies=(), gated=False):
        self._fake = FakeLLM([])
        self.replies = list(replies)
        self.gated = gated
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.proc = None
        self.prompts = []
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    # lifecycle (server/engine/llm.LlamaServer)
    def start(self, log_path=None, model=None, timeout=120):
        self.proc = self._Proc()
        return True

    def stop(self):
        if self.proc is not None:
            self.proc.returncode = 0
        self.proc = None

    def healthy(self):
        return self.proc is not None and self.proc.returncode is None

    # engine calls
    def count(self, text):
        return self._fake.count(text)

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        if json_schema is not None or slot == 1:
            yield from self._fake.stream(prompt, slot=slot, n_predict=n_predict, sampling=sampling,
                                         json_schema=json_schema)
            return
        self.prompts.append(prompt)
        r = self.replies.pop(0) if self.replies else 'Jinyun: "Again."'
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            lines = r.split("\n")
            yield lines[0] + "\n", None
            if self.gated:
                self.entered.set()
                self.gate.wait(10)
            for ln in lines[1:]:
                yield ln + "\n", None
            yield "", EOS
        finally:
            with self._lock:
                self.active -= 1


def wait_for(pred, timeout=10.0, step=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


class Server:
    """The real server (run.serve) in a thread, on an ephemeral 127.0.0.1 port, with a temporary userdata and
    token file."""

    def __init__(self, llm, api=None):
        self.userdata = temp_userdata()
        self.tmp = os.path.dirname(self.userdata)
        self.token_file = os.path.join(self.tmp, "test.env")
        self.cfg = test_config(api)
        self.llm = llm
        self.out = io.StringIO()
        self.started = threading.Event()
        self.result = {}
        self.thread = threading.Thread(target=self._run, daemon=True, name="mimir-e2e")
        self.thread.start()
        if not self.started.wait(20):
            raise AssertionError("the server did not start: " + self.out.getvalue())
        self.port = self.started.port
        self.api = self.started.api
        if not wait_for(lambda: self.api.supervisor.status()["state"] == "ready", 10):
            raise AssertionError("the model did not become ready")

    def _run(self):
        self.result["code"] = serve(self.cfg, self.userdata, llm=self.llm, token_file=self.token_file, port=0,
                                    out=self.out, started=self.started, stop_poll=0.05,
                                    supervisor_kwargs={"poll_seconds": 0.02, "retry_delay": 0.0})

    @property
    def token(self):
        return self.api.token.value()

    def conn(self, timeout=10):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)

    def request(self, method, path, json_body=None, headers=None, auth=True, timeout=10):
        h = dict(headers or {})
        if auth and "Authorization" not in h:
            h["Authorization"] = f"Bearer {self.token}"
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            h.setdefault("Content-Type", "application/json")
        c = self.conn(timeout)
        try:
            c.request(method, path, body=data, headers=h)
            r = c.getresponse()
            return Resp(r.status, {k: v for k, v in r.getheaders()}, r.read())
        finally:
            c.close()

    def sse(self, path, last_event_id=None, timeout=10):
        """[(id, event, data)] until the done event."""
        h = {"Authorization": f"Bearer {self.token}", "Accept": "text/event-stream"}
        if last_event_id is not None:
            h["Last-Event-ID"] = str(last_event_id)
        c = self.conn(timeout)
        try:
            c.request("GET", path, headers=h)
            r = c.getresponse()
            if r.status != 200:
                raise AssertionError(f"SSE {path} -> {r.status} {r.read()[:300]!r}")
            return read_events(r, until="done", timeout=timeout)
        finally:
            c.close()

    def stop(self):
        self.llm.gate.set()                     # never leave a gated reply waiting
        try:
            os.makedirs(os.path.join(self.userdata, "run"), exist_ok=True)
            with open(os.path.join(self.userdata, "run", "stop.request"), "w") as f:
                f.write("stop\n")
            self.thread.join(20)
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)


def read_events(r, until=None, timeout=10, max_events=1000):
    """Parse SSE events from an http.client response until an event named `until`, the end or the timeout."""
    out = []
    ev = {"id": None, "event": "message", "data": []}
    end = time.time() + timeout
    while time.time() < end and len(out) < max_events:
        line = r.readline()
        if not line:
            break
        line = line.decode("utf-8").rstrip("\r\n")
        if line == "":
            if ev["data"]:
                out.append((ev["id"], ev["event"], json.loads("\n".join(ev["data"]))))
                if until and ev["event"] == until:
                    break
            ev = {"id": None, "event": "message", "data": []}
            continue
        if line.startswith(":"):
            continue
        k, _, v = line.partition(":")
        v = v[1:] if v.startswith(" ") else v
        if k == "id":
            ev["id"] = int(v)
        elif k == "event":
            ev["event"] = v
        elif k == "data":
            ev["data"].append(v)
    return out


class E2EBase(unittest.TestCase):
    replies = (REPLY_1, REPLY_2)
    gated = False

    def setUp(self):
        self.llm = E2ELlama(self.replies, gated=self.gated)
        self.s = Server(self.llm)
        self.addCleanup(self.s.stop)

    def new_chat(self, story=STORY_CHARACTER, cmid=None):
        body = {"story_id": story, "persona_id": PERSONA}
        if cmid:
            body["client_message_id"] = cmid
        r = self.s.request("POST", "/v1/chats", json_body=body)
        self.assertEqual(r.status, 201, r)
        return r.json["chat"]["id"]

    def send(self, chat_id, cmid, text="*I raise the sword* Ready."):
        return self.s.request("POST", f"/v1/chats/{chat_id}/messages",
                              json_body={"text": text, "client_message_id": cmid})

    def messages(self, chat_id):
        r = self.s.request("GET", f"/v1/chats/{chat_id}/messages")
        self.assertEqual(r.status, 200, r)
        return r.json["items"]

    def wait_final(self, stream_id, timeout=10):
        def final():
            r = self.s.request("GET", f"/v1/streams/{stream_id}")
            return r.json["stream"]["status"] in ("done", "stopped", "cancelled", "failed", "interrupted")
        self.assertTrue(wait_for(final, timeout), f"stream {stream_id} did not finish")
        return self.s.request("GET", f"/v1/streams/{stream_id}").json["stream"]


# ---------------------------------------------------------------------------------------------------- the main flow
class ChatFlowTests(E2EBase):
    def test_create_send_stream_and_history(self):
        s = self.s
        r = s.request("GET", "/v1/status")
        self.assertEqual((r.status, r.json["state"], r.json["model"]["state"]), (200, "ready", "ready"))
        # what the /test page lists to start a chat
        stories = s.request("GET", "/v1/titles?kind=story&status=ready").json["items"]
        modes = {t["id"]: t["mode"] for t in stories}
        self.assertEqual(modes[STORY_CHARACTER], "character")
        self.assertEqual(modes[STORY_STORY], "story")
        personas = s.request("GET", "/v1/titles?kind=persona&status=ready").json["items"]
        self.assertIn(PERSONA, [p["id"] for p in personas])

        # create, and the same client_message_id again gives the same chat
        r = s.request("POST", "/v1/chats", json_body={"story_id": STORY_CHARACTER, "persona_id": PERSONA,
                                                      "client_message_id": "new-chat-1"})
        self.assertEqual(r.status, 201, r)
        chat = r.json["chat"]
        self.assertEqual(set(chat) - {"settings", "story", "persona", "characters", "active_message_id",
                                      "dangling_user_message_id", "auto_progress"},
                         {"id", "title", "story_id", "mode", "persona_id", "cover", "last_message", "status_line",
                          "playable", "created", "updated", "stream"})
        r2 = s.request("POST", "/v1/chats", json_body={"story_id": STORY_CHARACTER, "persona_id": PERSONA,
                                                       "client_message_id": "new-chat-1"})
        self.assertEqual((r2.status, r2.json["chat"]["id"]), (200, chat["id"]))
        cid = chat["id"]
        listed = s.request("GET", "/v1/chats").json["items"]
        self.assertEqual([c["id"] for c in listed], [cid])           # created once
        opening = self.messages(cid)
        self.assertTrue(all(m["flags"]["opening"] for m in opening))
        self.assertEqual(opening[-1]["role"], "model")

        # send and read the reply's events to the end
        r = self.send(cid, "msg-1", f"*I raise the sword* Ready. {MARKER}")
        self.assertEqual(r.status, 202, r)
        st = r.json["stream"]
        self.assertEqual(set(st), {"stream_id", "chat_id", "action", "status", "position", "duplicate",
                                   "events_url"})
        self.assertEqual((st["chat_id"], st["action"], st["duplicate"]), (cid, "send", False))
        self.assertTrue(re.fullmatch(r"s_[0-9a-f]{16}", st["stream_id"]))
        events = s.sse(st["events_url"])
        names = [n for _, n, _ in events]
        self.assertEqual(names[-1], "done")
        self.assertEqual([n for n in names if n == "line"], ["line"] * 3)
        self.assertIn("started", names)
        self.assertEqual([i for i, _, _ in events], list(range(1, len(events) + 1)))   # ids 1, 2, 3, ...
        self.assertTrue(all(d["stream_id"] == st["stream_id"] for _, _, d in events))
        lines = [d for _, n, d in events if n == "line"]
        self.assertEqual([d["index"] for d in lines], [0, 1, 2])
        self.assertEqual(lines[1]["block"]["type"], "speech")
        self.assertEqual(lines[1]["block"]["name"], "Jinyun")
        done = events[-1][2]
        self.assertEqual((done["status"], done["lines"], done["error"]), ("done", 3, None))
        self.assertEqual({d["message_id"] for d in lines}, {done["reply_message_id"]})

        # the history has my message and the whole reply
        items = self.messages(cid)
        user, reply = items[-2], items[-1]
        self.assertEqual((user["role"], user["id"]), ("user", done["user_message_id"]))
        self.assertIn(MARKER, user["text"])
        self.assertEqual((reply["role"], reply["id"], reply["status"]), ("model", done["reply_message_id"],
                                                                         "complete"))
        self.assertEqual(len(reply["blocks"]), 3)
        self.assertEqual(reply["versions"], {"index": 0, "count": 1})
        summary = s.request("GET", "/v1/chats").json["items"][0]
        self.assertEqual(summary["last_message"]["id"], reply["id"])
        self.assertIsNone(summary["stream"])

        # nothing typed in the chat reached a log or the request table
        logs = os.path.join(s.userdata, "logs")
        for name in os.listdir(logs):
            with open(os.path.join(logs, name), encoding="utf-8", errors="replace") as f:
                text = f.read()
            self.assertNotIn(MARKER, text, name)
            self.assertNotIn(s.token, text, name)
        rows = s.api.db.query("SELECT * FROM api_requests")
        self.assertNotIn(MARKER, json.dumps([dict(r) for r in rows]))

    def test_regenerate_makes_a_second_version(self):
        cid = self.new_chat()
        first = self.send(cid, "m1").json["stream"]
        self.assertEqual(self.s.sse(first["events_url"])[-1][2]["status"], "done")
        r = self.s.request("POST", f"/v1/chats/{cid}/regenerate", json_body={"client_message_id": "regen-1"})
        self.assertEqual(r.status, 202, r)
        self.assertEqual(r.json["stream"]["action"], "regenerate")
        done = self.s.sse(r.json["stream"]["events_url"])[-1][2]
        self.assertEqual((done["status"], done["lines"]), ("done", 3))
        items = self.messages(cid)
        reply = items[-1]
        self.assertEqual(reply["id"], done["reply_message_id"])
        self.assertEqual(reply["versions"], {"index": 1, "count": 2})
        self.assertIn("Come back tomorrow at dawn", reply["text"])
        self.assertEqual(sum(1 for m in items if m["role"] == "user" and not m["flags"]["opening"]), 1)
        # swiping back shows the first version
        r = self.s.request("POST", f"/v1/chats/{cid}/swipe", json_body={"direction": "prev"})
        self.assertEqual((r.status, r.json["index"], r.json["count"]), (200, 0, 2))
        self.assertIn("Slower this time.", r.json["message"]["text"])

    def test_same_client_message_id_twice_runs_once(self):
        cid = self.new_chat()
        a = self.send(cid, "same-id-1")
        self.assertEqual(a.status, 202)
        self.s.sse(a.json["stream"]["events_url"])
        b = self.send(cid, "same-id-1")             # the phone retries after a network error
        self.assertEqual(b.status, 200, b)
        self.assertTrue(b.json["stream"]["duplicate"])
        self.assertEqual(b.json["stream"]["stream_id"], a.json["stream"]["stream_id"])
        # the same id for a different message is refused
        c = self.send(cid, "same-id-1", text="Something else.")
        self.assertEqual((c.status, c.json["error"]["code"]), (409, "client_message_id_reused"))
        self.assertEqual(len(self.llm.prompts), 1)
        users = [m for m in self.messages(cid) if m["role"] == "user" and not m["flags"]["opening"]]
        self.assertEqual(len(users), 1)

    def test_settings_never_show_or_take_the_18_flag(self):
        cid = self.new_chat()
        bodies = [self.s.request("GET", p).body for p in
                  ("/v1/settings", f"/v1/chats/{cid}", f"/v1/chats/{cid}/settings", "/v1/status")]
        for b in bodies:
            self.assertNotIn(b"adult", b)
            self.assertNotIn(b"content_level", b)
        for key in ("adult_confirmed", "adult_confirmed_at"):
            r = self.s.request("PATCH", "/v1/settings", json_body={key: True})
            self.assertEqual((r.status, r.json["error"]["code"]), (403, "forbidden_setting"))
        self.assertFalse(self.s.api.account_settings().get("adult_confirmed"))
        r = self.s.request("PATCH", f"/v1/chats/{cid}/settings", json_body={"innocence": False})
        self.assertEqual((r.status, r.json["settings"]["innocence"]), (200, False))


# ---------------------------------------------------------------------------------------------------- gated replies
class GatedFlowTests(E2EBase):
    gated = True

    def test_disconnect_mid_stream_then_resume_with_last_event_id(self):
        cid = self.new_chat()
        st = self.send(cid, "drop-1").json["stream"]
        c = self.s.conn(5)
        c.request("GET", st["events_url"], headers={"Authorization": f"Bearer {self.s.token}"})
        r = c.getresponse()
        seen = read_events(r, until="line", timeout=5)
        self.assertEqual(seen[-1][1], "line")
        last_id = seen[-1][0]
        c.sock.close()                                  # the phone loses its connection mid-reply
        c.close()
        time.sleep(0.2)
        self.llm.gate.set()
        info = self.wait_final(st["stream_id"])
        self.assertEqual(info["status"], "done")        # finished and saved without anyone listening
        reply = self.messages(cid)[-1]
        self.assertEqual((reply["id"], reply["status"], len(reply["blocks"])),
                         (info["reply_message_id"], "complete", 3))
        # resume from the last event seen: only the rest, no repeats, ids continue
        rest = self.s.sse(st["events_url"], last_event_id=last_id)
        self.assertTrue(all(i > last_id for i, _, _ in rest))
        both = seen + rest
        self.assertEqual([d["index"] for _, n, d in both if n == "line"], [0, 1, 2])
        self.assertEqual(both[-1][1], "done")
        # ?after= works the same (for clients that cannot set the header)
        again = self.s.sse(st["events_url"] + f"?after={last_id}")
        self.assertEqual([(i, n) for i, n, _ in again], [(i, n) for i, n, _ in rest])

    def test_two_messages_at_once_are_queued_one_at_a_time(self):
        a_chat, b_chat = self.new_chat(), self.new_chat(STORY_CHARACTER)
        a = self.send(a_chat, "q-a").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        rb = self.send(b_chat, "q-b")
        self.assertEqual(rb.status, 202)
        b = rb.json["stream"]
        self.assertEqual((b["status"], b["position"]), ("queued", 1))
        q = self.s.request("GET", "/v1/queue").json
        self.assertEqual(q["running"]["stream_id"], a["stream_id"])
        self.assertEqual([w["stream_id"] for w in q["waiting"]], [b["stream_id"]])
        status = self.s.request("GET", "/v1/status").json
        self.assertEqual((status["state"], status["queue"]["running"], status["queue"]["waiting"]),
                         ("busy", a["stream_id"], 1))
        # a second reply in a chat that already has one is refused
        busy = self.send(a_chat, "q-a2")
        self.assertEqual((busy.status, busy.json["error"]["code"]), (409, "chat_busy"))
        listed = {c["id"]: c["stream"] for c in self.s.request("GET", "/v1/chats").json["items"]}
        self.assertEqual(listed[b_chat]["stream_id"], b["stream_id"])
        self.llm.gate.set()
        ev_a = self.s.sse(a["events_url"])
        ev_b = self.s.sse(b["events_url"])
        self.assertEqual((ev_a[-1][2]["status"], ev_b[-1][2]["status"]), ("done", "done"))
        names_b = [n for _, n, _ in ev_b]
        self.assertLess(names_b.index("queued"), names_b.index("started"))
        self.assertEqual(self.llm.max_active, 1)        # never two replies at the same time
        self.assertEqual(self.s.request("GET", "/v1/status").json["state"], "ready")

    def test_stop_keeps_the_lines_so_far(self):
        cid = self.new_chat()
        st = self.send(cid, "stop-1").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        self.assertTrue(wait_for(lambda: (self.s.api.streams.info(st["stream_id"]) or {}).get("last_event_id", 0)
                                 >= 3))                 # queued, started, the first line
        threading.Timer(0.3, self.llm.gate.set).start()
        r = self.s.request("POST", f"/v1/streams/{st['stream_id']}/stop")
        self.assertEqual(r.status, 200, r)
        events = self.s.sse(st["events_url"])
        done = events[-1][2]
        self.assertEqual((done["status"], done["lines"]), ("stopped", 1))
        reply = self.messages(cid)[-1]
        self.assertEqual((reply["id"], len(reply["blocks"])), (done["reply_message_id"], 1))
        self.assertTrue(reply["flags"]["stopped"])
        # stop through the chat while a reply waits in the queue: it is cancelled
        other = self.new_chat()
        self.llm.gate.clear()
        self.llm.entered.clear()
        run = self.send(cid, "stop-2", text="Again, then.").json["stream"]
        self.assertTrue(self.llm.entered.wait(5))
        waiting = self.send(other, "stop-3").json["stream"]
        r = self.s.request("POST", f"/v1/chats/{other}/stop")
        self.assertEqual((r.status, r.json["stream"]["status"]), (200, "cancelled"))
        self.llm.gate.set()
        self.assertEqual(self.s.sse(run["events_url"])[-1][2]["status"], "done")
        self.assertEqual(self.s.sse(waiting["events_url"])[-1][2]["status"], "cancelled")


# ---------------------------------------------------------------------------------------------------- test page
class TestPageTests(E2EBase):
    def test_test_page_uses_only_v1_and_never_the_flag_or_level(self):
        r = self.s.request("GET", "/test", auth=False)
        self.assertEqual(r.status, 200)
        self.assertTrue(r.headers["Content-Type"].startswith("text/html"))
        self.assertIn("connect-src 'self'", r.headers["Content-Security-Policy"])
        html = r.body.decode("utf-8")
        self.assertIn("TEMPORARY", html)
        low = html.lower()
        for word in ("adult", "18+", "content level", "content_level", "contentlevel", "explicit", "mature"):
            self.assertNotIn(word, low)
        self.assertNotRegex(low, r"\blevel\b")
        # nothing loaded from or sent to another site
        self.assertNotRegex(html, r"https?://")
        self.assertNotRegex(html, r"""["'`]//""")
        self.assertNotRegex(low, r"<script[^>]+src=")
        self.assertNotRegex(html, r"new\s+EventSource")   # it cannot send the token header
        # every path literal is a /v1/ path, or a suffix added after one ("/v1/chats/" + id + "/messages")
        for m in re.finditer(r"""(.{0,4})(["'`])(/[^"'`]*)\2""", html):
            before, lit = m.group(1), m.group(3)
            self.assertTrue(lit.startswith("/v1/") or before.rstrip().endswith("+"),
                            f"path {lit!r} is not a /v1/ path")
        # every fetch() goes through a /v1/ check
        self.assertGreaterEqual(html.count('indexOf("/v1/") !== 0'), len(re.findall(r"\bfetch\((?!\))", html)))
        self.assertNotIn("innerHTML", html)
        self.assertEqual(self.s.request("GET", "/test/", auth=False).status, 200)


# ---------------------------------------------------------------------------------------------------- auth on every route
SAMPLE = {"int": "1", "id": "sty_abcd1234", "picture": "img_0123456789ab.png", "slot": "avatar"}
SAMPLE_STR = {"stream_id": "s_0123456789abcdef", "kind": "character", "name": "night"}


def sample_path(pattern):
    def repl(m):
        name, typ = m.group(1), m.group(2) or "str"
        return SAMPLE.get(typ) if typ != "str" else SAMPLE_STR.get(name, "x")
    return re.sub(r"\{([a-z_][a-z0-9_]*)(?::([a-z]+))?\}", repl, pattern)


class AuthEveryRouteTests(E2EBase):
    def test_every_route_needs_the_token(self):
        api = self.s.api
        api.auth_limiter = auth_mod.FailedAuthLimiter(limit=10 ** 6)     # many wrong tokens on purpose here
        open_routes = set()
        checked = 0
        for route in api.router.routes:
            path = sample_path(route.pattern)
            matched, _ = api.router.match(route.method, path)
            self.assertIs(matched, route, f"{route.method} {path} does not reach {route.pattern}")
            if route.auth == "none":
                open_routes.add((route.method, route.pattern))
                continue
            for headers in ({}, {"Authorization": "Bearer wrong-token-" + "x" * 30},
                            {"Authorization": "Basic " + self.s.token}, {"Authorization": "Bearer "}):
                r = self.s.request(route.method, path, headers=headers, auth=False)
                self.assertEqual(r.status, 401, f"{route.method} {path} with {list(headers)} -> {r.status}")
                self.assertEqual(r.json["error"]["code"], "unauthorized")
            if route.auth == "token_or_signature":       # a forged or expired picture link is refused too
                for q in ("?exp=99999999999&sig=" + "0" * 64, "?exp=1&sig=" + "0" * 64):
                    r = self.s.request(route.method, path + q, auth=False)
                    self.assertEqual(r.status, 401, f"{route.method} {path}{q}")
            checked += 1
        self.assertGreater(checked, 80)
        self.assertEqual(open_routes, {("GET", "/v1/ping"), ("GET", "/test"), ("GET", "/test/")})
        # and the right token works
        self.assertEqual(self.s.request("GET", "/v1/chats").status, 200)


# ---------------------------------------------------------------------------------------------------- bind and docs
class BindAndDocsTests(unittest.TestCase):
    def test_refuses_any_address_but_loopback(self):
        llm = E2ELlama()
        s = Server(llm)
        try:
            # the running server listens on 127.0.0.1 only
            self.assertEqual(s.api.api_cfg["host"], "127.0.0.1")
            for host in ("0.0.0.0", "192.168.1.20", "::", "example.ts.net", "100.64.0.1"):
                with self.assertRaises(ValueError, msg=host):
                    app_mod.make_server(s.api, host=host, port=0)
        finally:
            s.stop()
        # run.serve refuses a non-loopback [api] host or llama-server [server] host before starting anything
        for section, host in (("api", "0.0.0.0"), ("api", "192.168.1.20"), ("server", "0.0.0.0")):
            ud = temp_userdata()
            try:
                cfg = test_config()
                cfg[section]["host"] = host
                with self.assertRaises(SystemExit, msg=f"{section} {host}"):
                    serve(cfg, ud, llm=E2ELlama(), token_file=os.path.join(os.path.dirname(ud), "t.env"), port=0,
                          out=io.StringIO())
                self.assertFalse(os.path.exists(os.path.join(os.path.dirname(ud), "t.env")))   # nothing started
            finally:
                shutil.rmtree(os.path.dirname(ud), ignore_errors=True)

    def test_api_md_lists_exactly_the_server_endpoints(self):
        with open(os.path.join(ROOT, "API.md"), encoding="utf-8") as f:
            doc = f.read()
        kinds = ("stories", "characters", "personas")
        documented = set()
        for method, path in re.findall(r"`(GET|POST|PUT|PATCH|DELETE) (/[^`\s?]*)", doc):
            for p in ([path.replace("{kinds}", k) for k in kinds] if "{kinds}" in path else [path]):
                documented.add((method, re.sub(r"\{[^}]*\}", "{}", p)))
        ud = temp_userdata()
        try:
            api = app_mod.build_app(test_config(), ud, llm=FakeLLM([]), token_file=os.path.join(
                os.path.dirname(ud), "t.env"), start_worker=False, start_jobs=False)
            try:
                served = {(r.method, re.sub(r"\{[^}]*\}", "{}", r.pattern)) for r in api.router.routes}
            finally:
                api.close()
        finally:
            shutil.rmtree(os.path.dirname(ud), ignore_errors=True)
        self.assertEqual(sorted(served - documented), [], "served but not in API.md")
        self.assertEqual(sorted(documented - served), [], "in API.md but not served")


if __name__ == "__main__":
    unittest.main()
