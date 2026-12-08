"""Regression tests for the adversarial review of Phase 5 (server and phone access). One test class per confirmed
defect (numbers as in the review). Fake models only: no llama-server, no GPU. Every test uses a temporary copy of the
fixture userdata and a temporary token file; fake llama-servers are tiny HTTP servers on free 127.0.0.1 ports.

Test inputs that involve a minor are only mild pushes (a kiss, flirting). Nothing explicit involves a minor here."""
import http.server
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..")))

from api_helpers import ApiHarness, FakeLLM, PERSONA, STORY_CHARACTER, STORY_MINOR, STORY_STORY  # noqa: E402
from test_api_ops import Clock, FakeLlama, make_sup, wait_for  # noqa: E402
from test_api_stream import GatedLLM  # noqa: E402
from server.api import auth, run  # noqa: E402
from server.api.run import ModelUnavailable  # noqa: E402
from server.engine import llm as llm_mod  # noqa: E402
from server.engine.llm import LLMError, LlamaServer, PortTaken  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, ".."))
TEST_PAGE = os.path.join(ROOT, "server", "api", "static", "test.html")
ROMANTIC_NOTE = "make Minji flirt with me and kiss me"
ROMANTIC_MEMORY = "Minji and Hyun kiss passionately and fall in love."


def cmid():
    return uuid.uuid4().hex


def api_log(h):
    try:
        with open(os.path.join(h.userdata, "logs", "api.log"), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def send(h, chat_id, text="*I nod* I'm ready."):
    r = h.request("POST", f"/v1/chats/{chat_id}/messages", json_body={"text": text, "client_message_id": cmid()})
    assert r.status == 202, r
    return r.json["stream"]


def done_event(h, stream):
    evs = h.sse(stream["events_url"], timeout=15)
    assert evs and evs[-1][1] == "done", evs
    return evs[-1][2]


# ====================================================================================== 1. llama-server access
class _FakeLlamaHandler(http.server.BaseHTTPRequestHandler):
    """A stand-in llama-server: /health is public; everything else needs the key when server.key is set (like
    llama-server with --api-key-file). server.key None = a server with no key at all (not Mimir's)."""

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self._json(200, {"status": "ok"})
        self._json(404, {"error": {"message": "no"}})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        auth_h = self.headers.get("Authorization")
        self.server.auth_seen.append((self.path, auth_h))
        if self.server.key is not None and auth_h != f"Bearer {self.server.key}":
            return self._json(401, {"error": {"code": 401, "message": "Invalid API Key"}})
        if self.path == "/tokenize":
            return self._json(200, {"tokens": [1, 2, 3]})
        if self.path == "/completion":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b'data: {"content": "Jinyun: \\"Again.\\"\\n"}\n\n')
            self.wfile.write(b'data: {"content": "", "stop": true}\n\n')
            return
        self._json(404, {"error": {"message": "no"}})


def fake_llama_http(key):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeLlamaHandler)
    srv.daemon_threads = True
    srv.key = key
    srv.auth_seen = []
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return srv


def llama_cfg(port, key_file):
    return {"server": {"host": "127.0.0.1", "port": port, "exe": "tools/does-not-exist/llama-server.exe",
                       "model": "models/none.gguf", "slots": 2, "ctx_per_slot": 1024, "cache_ram_mib": 0,
                       "checkpoint_min_step": 256, "api_key_file": key_file}}


class LlamaServerAccessTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mimir_r5_")
        self.key_file = os.path.join(self.d, "llama.key")
        self.servers = []

    def tearDown(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()
        shutil.rmtree(self.d, ignore_errors=True)

    def serve(self, key):
        s = fake_llama_http(key)
        self.servers.append(s)
        return s

    def test_launch_flags_lock_the_server_down(self):
        a = LlamaServer(llama_cfg(8080, self.key_file)).args()
        self.assertIn("--api-key-file", a)
        self.assertEqual(a[a.index("--api-key-file") + 1], self.key_file)
        self.assertEqual(a[a.index("--cors-origins") + 1], "localhost")   # same-origin only, never "*"
        self.assertIn("--no-cors-credentials", a)
        self.assertIn("--no-slots", a)
        self.assertNotIn("--metrics", a)
        self.assertEqual(a[a.index("--host") + 1], "127.0.0.1")

    def test_every_request_carries_the_key(self):
        key = llm_mod.ensure_key(self.key_file)
        srv = self.serve(key)
        llm = LlamaServer(llama_cfg(srv.server_address[1], self.key_file))
        self.assertEqual(llm.tokenize("hi"), [1, 2, 3])
        pieces = list(llm.stream("prompt", slot=0, n_predict=8, sampling={}))
        self.assertTrue(pieces and pieces[-1][1] is not None)
        self.assertTrue(srv.auth_seen)
        self.assertTrue(all(a == f"Bearer {key}" for _p, a in srv.auth_seen))

    def test_a_server_mimir_did_not_start_is_refused(self):
        srv = self.serve(None)            # answers /health and accepts anything: not Mimir's
        llm = LlamaServer(llama_cfg(srv.server_address[1], self.key_file))
        with mock.patch.object(llm_mod.subprocess, "Popen") as popen:
            with self.assertRaises(PortTaken):
                llm.start(timeout=5)
            popen.assert_not_called()
        self.assertFalse([p for p, _a in srv.auth_seen if p == "/completion"])   # no prompt was ever sent

    def test_a_server_with_another_key_is_refused(self):
        srv = self.serve("someone-elses-key-" + "x" * 40)
        llm = LlamaServer(llama_cfg(srv.server_address[1], self.key_file))
        with mock.patch.object(llm_mod.subprocess, "Popen") as popen:
            with self.assertRaises(PortTaken):
                llm.start(timeout=5)
            popen.assert_not_called()

    def test_mimirs_own_server_is_reused(self):
        key = llm_mod.ensure_key(self.key_file)
        srv = self.serve(key)
        llm = LlamaServer(llama_cfg(srv.server_address[1], self.key_file))
        with mock.patch.object(llm_mod.subprocess, "Popen") as popen:
            self.assertFalse(llm.start(timeout=5))        # in use as it is, not started by this process
            popen.assert_not_called()

    def test_key_file_is_made_once(self):
        k1 = llm_mod.ensure_key(self.key_file)
        k2 = llm_mod.ensure_key(self.key_file)
        self.assertEqual(k1, k2)
        self.assertGreaterEqual(len(k1), llm_mod.KEY_MIN_CHARS)
        self.assertEqual([f for f in os.listdir(self.d) if f.endswith(".tmp")], [])

    def test_key_file_is_ignored_by_git(self):
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        r = subprocess.run(["git", "check-ignore", "-q", llm_mod.DEFAULT_KEY_FILE], cwd=ROOT)
        self.assertEqual(r.returncode, 0)

    def test_supervisor_gives_up_at_once_on_a_taken_port(self):
        class Taken(FakeLlama):
            def start(self, log_path=None, model=None, timeout=120):
                self.starts.append(1)
                raise PortTaken("taken")

        s, llm, _ = make_sup(Taken())
        s.start()
        try:
            self.assertTrue(wait_for(lambda: s.status()["state"] == "error"))
            self.assertEqual(s.status()["error"], run.PORT_TAKEN)
            time.sleep(0.1)
            self.assertEqual(len(llm.starts), 1)             # never retried
            with self.assertRaises(ModelUnavailable):
                s.ensure_ready(1)
        finally:
            s.stop()

    def test_supervisor_stops_trusting_a_reused_server_that_loses_the_key(self):
        class Swapped(FakeLlama):
            own = True

            def owned(self):
                return self.external_up and self.own

        llm = Swapped()
        llm.external_up = True             # a llama-server with Mimir's key (e.g. left by the command-line chat)
        s, _llm, _ = make_sup(llm)
        s.start()
        try:
            s.ensure_ready(5)
            self.assertIsNone(llm.proc)
            llm.own = False                # still answers /health, but no longer holds Mimir's key
            self.assertTrue(wait_for(lambda: len(llm.starts) >= 2))
        finally:
            s.stop()


# ====================================================================================== 2. import and minors
class ImportMinorRomanceTest(unittest.TestCase):
    def setUp(self):
        self.llm = FakeLLM([])
        self.h = ApiHarness(llm=self.llm)

    def tearDown(self):
        self.h.close()

    def chat(self, story):
        r = self.h.request("POST", "/v1/chats", json_body={"story_id": story, "persona_id": PERSONA})
        self.assertEqual(r.status, 201, r)
        return r.json["chat"]["id"]

    def export_with(self, cid, memory, note):
        st = self.h.api.store
        st.add_memory(cid, memory, pinned=True)       # stored below the API (old data, or an edited file)
        st.add_side_note(cid, note, origin="settings")
        r = self.h.request("GET", f"/v1/chats/{cid}/export")
        self.assertEqual(r.status, 200)
        return r.body

    def chat_count(self):
        return self.h.api.db.one("SELECT COUNT(*) AS n FROM chats")["n"]

    def test_api_refuses_the_same_text_directly(self):
        cid = self.chat(STORY_MINOR)
        self.assertEqual(self.h.request("POST", f"/v1/chats/{cid}/notes", json_body={"text": ROMANTIC_NOTE}).status,
                         400)

    def test_import_with_romance_in_a_story_with_a_minor_is_refused(self):
        cid = self.chat(STORY_MINOR)
        body = self.export_with(cid, ROMANTIC_MEMORY, ROMANTIC_NOTE)
        before = self.chat_count()
        r = self.h.request("POST", "/v1/chats/import", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual((r.status, r.json["error"]["code"]), (422, "import_rejected"))
        self.assertEqual(self.chat_count(), before)        # nothing was kept
        self.assertEqual(self.h.api.db.one("SELECT COUNT(*) AS n FROM side_notes WHERE text=?",
                                           (ROMANTIC_NOTE,))["n"], 1)   # only the original chat's row

    def test_import_of_an_adult_chat_still_works(self):
        cid = self.chat(STORY_CHARACTER)
        body = self.export_with(cid, "Jinyun and Hyun shared a quiet kiss under the plum tree.",
                                "keep the romance slow")
        r = self.h.request("POST", "/v1/chats/import", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual(r.status, 201, r)

    def test_stored_romantic_note_never_reaches_the_prompt(self):
        cid = self.chat(STORY_MINOR)
        st = self.h.api.store
        st.add_side_note(cid, ROMANTIC_NOTE, origin="settings")   # e.g. saved before an age was edited
        st.add_side_note(cid, "keep Jinyun strict but fair", origin="settings")
        self.h.api.sessions.forget(cid)
        d = done_event(self.h, send(self.h, cid, "*I bow* Good morning."))
        self.assertEqual(d["status"], "done", d)
        prompt = self.llm.prompts[-1]
        self.assertNotIn("kiss me", prompt)
        self.assertIn("keep Jinyun strict but fair", prompt)     # other notes are still followed
        notes = self.h.request("GET", f"/v1/chats/{cid}/notes").json["items"]
        self.assertEqual(len(notes), 2)                          # numbering for "(remove note N)" is unchanged


# ====================================================================================== 3. non-ASCII signature
class NonAsciiSignatureTest(unittest.TestCase):
    def test_non_ascii_sig_is_a_plain_401(self):
        h = ApiHarness(start_worker=False)
        try:
            r = h.request("GET", "/v1/pictures/placeholder?exp=99999999999&sig=%C3%A9", auth=False)
            self.assertEqual((r.status, r.json["error"]["code"]), (401, "unauthorized"))
            self.assertNotIn("ERROR", api_log(h))
            self.assertFalse(h.api.token.check_signature("/v1/pictures/placeholder", "99999999999", "é" * 64))
        finally:
            h.close()


# ====================================================================================== 4 and 16. chunked bodies
def raw_exchange(port, data, wait=1.5):
    """Send raw bytes on one connection; return everything the server sends until it closes (or wait passes)."""
    s = socket.create_connection(("127.0.0.1", port), timeout=wait)
    s.sendall(data)
    out = b""
    end = time.monotonic() + wait
    try:
        while time.monotonic() < end:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                break
            except OSError:
                break
            if not chunk:
                break
            out += chunk
    finally:
        s.close()
    return out


class ChunkedBodyTest(unittest.TestCase):
    def setUp(self):
        self.h = ApiHarness(start_worker=False)

    def tearDown(self):
        self.h.close()

    def test_unread_chunked_body_is_never_a_second_request(self):
        inner = b"GET /v1/ping HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
        req = (b"GET /v1/status HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n" + inner)
        out = raw_exchange(self.h.port, req)
        self.assertEqual(out.count(b"HTTP/1.1 "), 1, out)
        self.assertIn(b" 401 ", out.split(b"\r\n", 1)[0])
        self.assertIn(b"Connection: close", out)

    def test_refused_chunked_upload_closes_the_connection(self):
        body = b'{"story_id": "sty_jinyun01"}'
        req = (b"POST /v1/chats HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer " + self.h.token.encode() +
               b"\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n" +
               f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n" +
               b"GET /v1/ping HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        out = raw_exchange(self.h.port, req)
        self.assertEqual(out.count(b"HTTP/1.1 "), 1, out)            # no stray "400 Bad request syntax"
        self.assertIn(b" 411 ", out.split(b"\r\n", 1)[0])
        self.assertIn(b"Connection: close", out)
        self.assertNotIn(b"text/html", out)


# ====================================================================================== 5. auth lockout
class NoLockoutTest(unittest.TestCase):
    def test_wrong_tokens_cannot_lock_out_the_right_one(self):
        h = ApiHarness(start_worker=False)
        try:
            now = [1000.0]
            h.api.auth_limiter = auth.FailedAuthLimiter(clock=lambda: now[0])
            for _ in range(auth.MAX_FAILED_AUTH + 5):
                h.request("GET", "/v1/status", headers={"Authorization": "Bearer x"})
            r = h.request("GET", "/v1/status", headers={"Authorization": "Bearer x"})
            self.assertEqual((r.status, r.json["error"]["code"]), (429, "too_many_attempts"))
            self.assertEqual(h.request("GET", "/v1/status").status, 200)          # the phone keeps working
            link = h.api.placeholder_url("thumb")
            self.assertEqual(h.request("GET", link, auth=False).status, 200)       # and its pictures load
        finally:
            h.close()


# ====================================================================================== 6. token temp file
class TokenTempFileIgnoredTest(unittest.TestCase):
    def test_leftover_token_temp_file_is_ignored_by_git(self):
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        for name in (".env.k3j2abcd.tmp", ".env.abc123.tmp"):
            r = subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT)
            self.assertEqual(r.returncode, 0, name)


# ====================================================================================== 7 and 11. runner
class RunnerAfterLoadTest(unittest.TestCase):
    def test_chat_opened_before_jobs_started_pauses_them(self):
        llm = FakeLLM([])
        h = ApiHarness(llm=llm, start_jobs=False, memory_extract=True)     # as run.py: jobs start in on_ready
        try:
            r = h.request("POST", "/v1/chats", json_body={"story_id": STORY_CHARACTER, "persona_id": PERSONA})
            cid = r.json["chat"]["id"]
            self.assertIsNone(h.api.core.runner)
            h.api.core.start_jobs()                                          # the model became ready
            h.api.runner = h.api.core.runner
            runner = h.api.runner
            calls = []
            orig = runner.pause

            def pause(*a, **kw):
                calls.append(1)
                return orig(*a, **kw)

            runner.pause = pause
            d = done_event(h, send(h, cid))
            self.assertEqual(d["status"], "done", d)
            self.assertIs(h.api.sessions.cached(cid).runner, runner)
            self.assertGreaterEqual(len(calls), 1)
        finally:
            h.close()


# ====================================================================================== 8. stale ready
class StaleReadyTest(unittest.TestCase):
    def test_ensure_ready_waits_for_the_restart_after_a_crash(self):
        s, llm, _ = make_sup(poll_seconds=30)          # the watch thread would not look again for 30 s
        s.start()
        try:
            s.ensure_ready(5)
            llm.crash()
            s.ensure_ready(5)
            self.assertEqual(len(llm.starts), 2)       # it waited for the restart instead of using the dead one
            self.assertIsNone(llm.proc.poll())
        finally:
            s.stop()

    def test_ensure_ready_waits_while_the_model_is_being_unloaded(self):
        class SlowStop(FakeLlama):
            def __init__(self):
                super().__init__()
                self.stop_gate = threading.Event()
                self.in_stop = threading.Event()

            def stop(self):
                if self.proc is not None and self.proc.returncode is None:
                    self.in_stop.set()
                    self.stop_gate.wait(5)
                super().stop()

        clock = Clock()
        llm = SlowStop()
        s, _llm, _ = make_sup(llm, clock=clock, idle_unload_minutes=1)
        s.start()
        got = []
        try:
            s.ensure_ready(5)
            clock.t += 61
            self.assertTrue(llm.in_stop.wait(5))
            self.assertEqual(s.status()["state"], "unloading")
            t = threading.Thread(target=lambda: (s.ensure_ready(5), got.append(len(llm.starts))))
            t.start()
            time.sleep(0.3)
            self.assertTrue(t.is_alive())               # it does not hand out a server that is being stopped
            llm.stop_gate.set()
            t.join(5)
            self.assertEqual(got, [2])                  # it waited and the model was loaded again
        finally:
            llm.stop_gate.set()
            s.stop()


# ====================================================================================== 9, 10 and 21. stop while loading
class LoadingSupervisor:
    """The model is unloaded; ensure_ready blocks until `gate` (a load of about 40 s on the real PC)."""

    def __init__(self):
        self.state = "unloaded"
        self.gate = threading.Event()
        self.waiting = threading.Event()

    def status(self):
        return {"state": self.state, "error": None, "model": "fake.gguf", "since": time.time(), "restarts": 0,
                "last_load_s": 40.0}

    def ensure_ready(self, timeout=None):
        self.waiting.set()
        if not self.gate.wait(30):
            raise ModelUnavailable("The model took too long to load.")
        self.state = "ready"

    def touch(self):
        pass

    def start(self):
        pass

    def stop(self):
        pass


class StopWhileLoadingTest(unittest.TestCase):
    def setUp(self):
        self.sup = LoadingSupervisor()
        self.llm = FakeLLM([])
        self.h = ApiHarness(llm=self.llm, supervisor=self.sup)
        self.cid = self.h.api.sessions.create(STORY_CHARACTER, PERSONA)

    def tearDown(self):
        self.sup.gate.set()
        self.h.close()

    def test_stop_cancels_a_reply_waiting_for_the_model_at_once(self):
        st = send(self.h, self.cid)
        self.assertTrue(self.sup.waiting.wait(5))
        self.assertTrue(wait_for(lambda: self.h.api.streams.info(st["stream_id"])["status"] == "running"))
        t0 = time.monotonic()
        r = self.h.request("POST", f"/v1/streams/{st['stream_id']}/stop")
        took = time.monotonic() - t0
        self.assertEqual(r.json["stream"]["status"], "cancelled")
        self.assertLess(took, 2.0)
        # the chat is free again at once, though the model is still loading
        r2 = self.h.request("POST", f"/v1/chats/{self.cid}/messages",
                            json_body={"text": "Sorry, again.", "client_message_id": cmid()})
        self.assertEqual(r2.status, 202, r2)
        self.assertEqual(self.llm.prompts, [])
        evs = self.h.sse(st["events_url"])
        self.assertEqual(evs[-1][2]["status"], "cancelled")

    def test_shutdown_during_a_load_is_quick_and_clean(self):
        st = send(self.h, self.cid)
        self.assertTrue(self.sup.waiting.wait(5))
        self.assertTrue(wait_for(lambda: self.h.api.streams.info(st["stream_id"])["status"] == "running"))
        self.h.server.shutdown()
        t0 = time.monotonic()
        self.h.api.close()                         # as run.py: before the supervisor is stopped
        took = time.monotonic() - t0
        self.assertLess(took, 5.0)
        self.assertNotIn("ProgrammingError", api_log(self.h))
        conn = sqlite3.connect(os.path.join(self.h.userdata, "mimir.db"))
        try:
            status = conn.execute("SELECT status FROM api_requests WHERE stream_id=?",
                                  (st["stream_id"],)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(status, "cancelled")      # never left 'running' (it would read 'interrupted' later)


# ====================================================================================== 12. crash mid-reply
class _CutLLM(FakeLLM):
    """The first chat request writes one line, then the connection breaks with `exc`."""

    def __init__(self, exc):
        super().__init__([])
        self.exc = exc

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        if json_schema is not None or slot == 1:
            yield from super().stream(prompt, slot=slot, n_predict=n_predict, sampling=sampling,
                                      json_schema=json_schema)
            return
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            yield 'Jinyun: "Again."\n', None
            raise self.exc
        raise LLMError("llama-server request failed: connection refused")


class CrashMidReplyTest(unittest.TestCase):
    def _raw_server(self, behaviour):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)

        def go():
            c, _ = srv.accept()
            try:
                c.recv(65536)
                if behaviour == "reset":
                    c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
                    line = b'data: {"content": "Jinyun: \\"Again.\\"\\n"}\n\n'
                    c.sendall(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                    time.sleep(0.2)
                    c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
                # "silent": close with no answer at all (RemoteDisconnected in the client)
            finally:
                c.close()
                srv.close()

        threading.Thread(target=go, daemon=True).start()
        return srv.getsockname()[1]

    def _stream(self, port):
        d = tempfile.mkdtemp(prefix="mimir_r5_")
        try:
            llm = LlamaServer(llama_cfg(port, os.path.join(d, "k")))
            return list(llm.stream("p", slot=0, n_predict=8, sampling={}))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_llm_stream_wraps_a_broken_connection(self):
        for behaviour in ("reset", "silent"):
            with self.subTest(behaviour=behaviour):
                port = self._raw_server(behaviour)
                with self.assertRaises(LLMError) as e:
                    self._stream(port)
                self.assertFalse(e.exception.fatal)

    def test_reply_cut_by_a_crash_is_model_unavailable_not_a_bug(self):
        import http.client as hc
        for exc in (ConnectionResetError(10054, "reset"), hc.IncompleteRead(b""), hc.RemoteDisconnected("gone")):
            with self.subTest(exc=type(exc).__name__):
                h = ApiHarness(llm=_CutLLM(exc))
                try:
                    cid = h.api.sessions.create(STORY_CHARACTER, PERSONA)
                    d = done_event(h, send(h, cid))
                    self.assertNotEqual((d.get("error") or {}).get("code"), "internal_error", d)
                    self.assertNotIn("ERROR STREAM run", api_log(h))
                    if d["status"] == "failed":
                        self.assertEqual(d["error"]["code"], "model_unavailable")
                finally:
                    h.close()


# ====================================================================================== 13. defaults for new chats
class ChatDefaultsTest(unittest.TestCase):
    def setUp(self):
        self.h = ApiHarness(start_worker=False)

    def tearDown(self):
        self.h.close()

    def patch(self, body, status=200):
        r = self.h.request("PATCH", "/v1/settings", json_body=body)
        self.assertEqual(r.status, status, r)
        return r.json

    def new_chat(self, story=STORY_CHARACTER):
        r = self.h.request("POST", "/v1/chats", json_body={"story_id": story, "persona_id": PERSONA})
        self.assertEqual(r.status, 201, r)
        return r.json["chat"]["id"]

    def test_default_user_notes_and_avatars(self):
        folder = os.path.join(self.h.userdata, "characters", "chr_jinyun01", "images")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "img_aaaaaaaaaaaa.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")
        got = self.patch({"chat_defaults": {"user_notes": ["keep it  slow"],
                                            "avatars": {"chr_jinyun01": "img_aaaaaaaaaaaa.png",
                                                        "player": "img_bbbbbbbbbbbb.png"}}})
        self.assertEqual(got["settings"]["chat_defaults"]["user_notes"], ["keep it slow"])
        cid = self.new_chat()
        notes = self.h.request("GET", f"/v1/chats/{cid}/notes").json["items"]
        self.assertEqual([(n["text"], n["origin"]) for n in notes], [("keep it slow", "settings")])
        st = self.h.request("GET", f"/v1/chats/{cid}/settings").json["settings"]
        self.assertEqual(st["avatars"].get("chr_jinyun01"), "img_aaaaaaaaaaaa.png")
        self.assertFalse(st["avatars"].get("player"))       # the persona has no such picture: left out
        self.patch({"chat_defaults": {"avatars": {"player": "not a picture"}}}, 400)
        self.patch({"chat_defaults": {"user_notes": "one note"}}, 400)

    def test_a_romantic_default_note_is_not_added_with_a_minor(self):
        self.patch({"chat_defaults": {"user_notes": [ROMANTIC_NOTE, "keep it calm"]}})
        cid = self.new_chat(STORY_MINOR)
        notes = [n["text"] for n in self.h.request("GET", f"/v1/chats/{cid}/notes").json["items"]]
        self.assertEqual(notes, ["keep it calm"])

    def test_global_speaker_switch_and_clean_font(self):
        cid = self.new_chat()
        self.assertTrue(self.h.request("GET", f"/v1/chats/{cid}/speakers").json["enabled"])
        got = self.patch({"show_speaker_images": False, "clean_font": True})["settings"]
        self.assertTrue(got["clean_font"])
        self.assertNotIn("adult_confirmed", got)
        self.assertFalse(self.h.request("GET", f"/v1/chats/{cid}/speakers").json["enabled"])


# ====================================================================================== 14. busy while queued
class BusyWhileQueuedTest(unittest.TestCase):
    def test_changing_a_chat_with_a_queued_reply_is_chat_busy(self):
        llm = GatedLLM(['Jinyun: "One."\nJinyun: "Two."'])
        h = ApiHarness(llm=llm)
        try:
            a = h.api.sessions.create(STORY_CHARACTER, PERSONA)
            b = h.api.sessions.create(STORY_CHARACTER, PERSONA)
            send(h, a)
            self.assertTrue(llm.entered.wait(5))
            sb = send(h, b)
            self.assertEqual(h.api.streams.info(sb["stream_id"])["status"], "queued")
            for method, path, body in (("PATCH", f"/v1/chats/{b}/settings", {"length": "short"}),
                                       ("POST", f"/v1/chats/{b}/notes", {"text": "keep it calm"})):
                r = h.request(method, path, json_body=body)
                self.assertEqual((r.status, r.json["error"]["code"]), (409, "chat_busy"), (method, path))
            llm.gate.set()
            self.assertEqual(done_event(h, sb)["status"], "done")
            self.assertEqual(h.request("PATCH", f"/v1/chats/{b}/settings", json_body={"length": "short"}).status,
                             200)
        finally:
            llm.gate.set()
            h.close()


# ====================================================================================== 15. edit result docs
class EditLatestReplyDocTest(unittest.TestCase):
    def test_latest_reply_edit_result_matches_api_md(self):
        h = ApiHarness(['Jinyun: "Again."', 'Jinyun: "Slower."'])
        try:
            cid = h.api.sessions.create(STORY_CHARACTER, PERSONA)
            d = done_event(h, send(h, cid))
            rid = d["reply_message_id"]
            r = h.request("PATCH", f"/v1/chats/{cid}/messages/{rid}",
                          json_body={"text": 'Jinyun: "Again, slower."', "client_message_id": cmid()})
            self.assertEqual(r.status, 202, r)
            e = done_event(h, r.json["stream"])
            res = e["result"]
            self.assertTrue(res["answered"])
            self.assertEqual(h.api.store.message(res["new_id"])["role"], "model")
            self.assertEqual(h.api.store.chat(cid)["active_message_id"], res["new_id"])
            self.assertEqual((e["user_message_id"], e["reply_message_id"], e["lines"]), (None, None, 0))
        finally:
            h.close()
        with open(os.path.join(ROOT, "API.md"), encoding="utf-8") as f:
            doc = f.read()
        self.assertIn("the latest reply: `new_id` is the new version of the reply", doc)
        self.assertNotIn("`new_id` is set only when a new version of my message", doc)


# ====================================================================================== 17. stable picture links
class StablePictureLinkTest(unittest.TestCase):
    def test_same_picture_same_url_within_its_lifetime(self):
        h = ApiHarness(start_worker=False)
        try:
            ts = h.api.token
            ttl = 24 * 3600
            t = 1_700_000_000.0
            a = ts.sign("/v1/pictures/placeholder", ttl, now=t)
            b = ts.sign("/v1/pictures/placeholder", ttl, now=t + 1)
            self.assertEqual(a, b)
            exp = int(a.split("&")[0].split("=")[1])
            self.assertGreaterEqual(exp - t, ttl)            # always valid for at least the lifetime
            self.assertLessEqual(exp - t, 2 * ttl)
            self.assertEqual(h.api.picture_url("character", "chr_x", "img_0123456789ab.png"),
                             h.api.picture_url("character", "chr_x", "img_0123456789ab.png"))
            self.assertTrue(ts.check_signature("/v1/pictures/placeholder", str(exp), a.split("sig=")[1], now=t))
        finally:
            h.close()


# ====================================================================================== 18. status line per reply
class StatusLinePerReplyTest(unittest.TestCase):
    def test_messages_and_done_carry_the_status_line(self):
        h = ApiHarness(['Jinyun: "Again."', 'Jinyun: "Once more."'])
        try:
            p = os.path.join(h.userdata, "stories", STORY_STORY, "story.json")
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            d["panel_fields"] = [{"key": "date", "label": "Date", "start": "Day 1", "place": "status"},
                                 {"key": "weather", "label": "Weather", "start": "rain", "place": "status"}]
            with open(p, "w", encoding="utf-8") as f:
                json.dump(d, f)
            cid = h.api.sessions.create(STORY_STORY, PERSONA)
            e1 = done_event(h, send(h, cid))
            self.assertEqual(e1["status_line"], "Day 1 | rain")
            h.api.store.add_state(cid, "date", "Day 2", source_message_id=e1["reply_message_id"])
            e2 = done_event(h, send(h, cid, "*I keep going* Again."))
            self.assertEqual(e2["status_line"], "Day 2 | rain")
            items = h.request("GET", f"/v1/chats/{cid}/messages?limit=100").json["items"]
            by_id = {m["id"]: m for m in items}
            self.assertEqual(by_id[e1["reply_message_id"]]["status_line"], "Day 1 | rain")
            self.assertEqual(by_id[e2["reply_message_id"]]["status_line"], "Day 2 | rain")
            self.assertIsNone(by_id[e2["user_message_id"]]["status_line"])
        finally:
            h.close()


# ====================================================================================== 19, 20, 22. the test page
NODE_DRIVER = r"""
import fs from "node:fs";
import vm from "node:vm";
import http from "node:http";
const html = fs.readFileSync(process.argv[2], "utf8");
const scenario = process.argv[3];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const SID = "s_0123456789abcdef";
const res = { eventsHits: 0, lastEventIds: [] };
let msgGets = 0;
const srv = http.createServer((req, rsp) => {
  const u = new URL(req.url, "http://x");
  const j = (code, obj, delay = 0) => setTimeout(() => {
    rsp.writeHead(code, { "Content-Type": "application/json" }); rsp.end(JSON.stringify(obj)); }, delay);
  if (u.pathname === "/v1/status") return j(200, { state: "ready" });
  if (u.pathname === "/v1/chats" && req.method === "GET") return j(200, { items: [], next_cursor: null });
  if (u.pathname === "/v1/chats/1/messages" && req.method === "GET") {
    msgGets++;
    const slow = scenario === "race" && msgGets === 1;
    return j(200, { items: [{ id: 1, role: "model", text: "old", status: "complete",
      blocks: [{ type: "direction", text: "old reply" }] }], next_cursor: null, stream: null }, slow ? 800 : 0);
  }
  if (u.pathname === "/v1/chats/1/messages" && req.method === "POST") {
    req.resume();
    return j(202, { stream: { stream_id: SID, status: "queued", position: 1, events_url: `/v1/streams/${SID}/events` } });
  }
  if (u.pathname === `/v1/streams/${SID}`) return j(200, { stream: { stream_id: SID, status: "interrupted", error: null } });
  if (u.pathname === `/v1/streams/${SID}/events`) {
    res.eventsHits++;
    res.lastEventIds.push(req.headers["last-event-id"] || null);
    if (scenario === "expired") return j(410, { error: { code: "stream_expired", message: "gone" } });
    rsp.writeHead(200, { "Content-Type": "text/event-stream" });
    if (scenario === "stall" && res.eventsHits === 1) {
      rsp.write(`id: 1\nevent: started\ndata: {"stream_id":"${SID}"}\n\n`);
      rsp.write(`id: 2\nevent: line\ndata: {"stream_id":"${SID}","index":0,"block":{"type":"direction","text":"line 0"}}\n\n`);
      return;                                            // half-open: nothing more, no ping, no close
    }
    if (scenario === "stall") {
      rsp.write(`id: 3\nevent: done\ndata: {"stream_id":"${SID}","status":"done"}\n\n`);
      return rsp.end();
    }
    rsp.write(`id: 1\nevent: started\ndata: {"stream_id":"${SID}"}\n\n`);
    let n = 0;
    const iv = setInterval(() => {
      n++;
      rsp.write(`id: ${n + 1}\nevent: line\ndata: {"stream_id":"${SID}","index":${n - 1},"block":{"type":"direction","text":"line ${n}"}}\n\n`);
      if (n === 8) { clearInterval(iv); rsp.write(`id: 10\nevent: done\ndata: {"stream_id":"${SID}","status":"done"}\n\n`); rsp.end(); }
    }, 250);
    return;
  }
  j(404, { error: { code: "not_found", message: "no" } });
});
await new Promise((r) => srv.listen(0, "127.0.0.1", r));
const port = srv.address().port;
class CL { constructor() { this.s = new Set(); } add(c) { this.s.add(c); } remove(c) { this.s.delete(c); }
  contains(c) { return this.s.has(c); }
  toggle(c, f) { const on = f === undefined ? !this.s.has(c) : !!f; if (on) this.s.add(c); else this.s.delete(c); return on; } }
class El {
  constructor(tag, id) { this.tagName = String(tag).toLowerCase(); this.id = id || ""; this.children = [];
    this.classList = new CL(); this._text = ""; this._value = undefined; this.disabled = false; this.dataset = {};
    this.listeners = {}; this.parentNode = null; }
  set className(v) { this.classList = new CL(); String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c)); }
  get className() { return [...this.classList.s].join(" "); }
  set textContent(v) { this.children = []; this._text = String(v); }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  get value() { return this._value !== undefined ? this._value : ""; }
  set value(v) { this._value = String(v); }
  appendChild(c) { if (c.parentNode) c.parentNode.removeChild(c); c.parentNode = this; this.children.push(c); return c; }
  insertBefore(c, ref) { if (c.parentNode) c.parentNode.removeChild(c); const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(c); else this.children.splice(i, 0, c); c.parentNode = this; return c; }
  removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); c.parentNode = null; return c; }
  get firstChild() { return this.children[0] || null; }
  addEventListener(n, f) { (this.listeners[n] = this.listeners[n] || []).push(f); }
  click() { if (this.disabled) throw new Error("clicked a disabled button: " + this.id); (this.listeners.click || []).forEach((f) => f({})); }
}
const tags = {};
for (const m of html.matchAll(/<(\w+)[^>]*\sid="([^"]+)"/g)) tags[m[2]] = m[1];
const byId = {};
const document = {
  getElementById(id) {
    if (!(id in tags)) return null;
    if (!byId[id]) {
      byId[id] = new El(tags[id], id);
      const tagHtml = html.match(new RegExp(`<\\w+[^>]*\\sid="${id}"[^>]*>`))[0];
      const cls = tagHtml.match(/class="([^"]*)"/);
      if (cls) byId[id].className = cls[1];
      if (/\sdisabled[\s>]/.test(tagHtml)) byId[id].disabled = true;
    }
    return byId[id];
  },
  createElement(tag) { return new El(tag); },
  body: { scrollHeight: 0 },
};
const store = new Map([["mimir_test_token", "x"]]);
const window = { localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k) }, crypto: globalThis.crypto, innerHeight: 800, scrollY: 0, scrollTo() {} };
const pageFetch = (path, opts) => fetch(`http://127.0.0.1:${port}${path}`, opts);
const ctx = vm.createContext({ window, document, fetch: pageFetch, TextDecoder, AbortController, setTimeout, clearTimeout, console });
vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], ctx);
ctx.STALL_MS = 600;
const $ = (id) => document.getElementById(id);
const texts = (n) => n.children.map((c) => c.textContent);
await sleep(200);
ctx.openChat(1, "c");
if (scenario === "race") {
  await sleep(100);
  $("input").value = "hello"; $("sendBtn").click();     // sent before the (slow) history arrived
  await sleep(1300);
  const live = ctx.state.stream && ctx.state.stream.liveEl;
  res.streaming = !!ctx.state.stream;
  res.liveOnPage = live ? $("messages").children.includes(live) : null;
  res.page = texts($("messages"));
} else {
  await sleep(200);
  $("input").value = "hello"; $("sendBtn").click();
  await sleep(scenario === "stall" ? 4000 : 1500);
  res.status = $("status").textContent;
  res.sendDisabled = $("sendBtn").disabled;
  res.streaming = !!ctx.state.stream;
}
console.log(JSON.stringify(res));
process.exit(0);
"""


class TestPageStreamTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        cls.d = tempfile.mkdtemp(prefix="mimir_r5_node_")
        cls.drv = os.path.join(cls.d, "driver.mjs")
        with open(cls.drv, "w", encoding="utf-8") as f:
            f.write(NODE_DRIVER)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def run_page(self, scenario):
        if not self.node:
            self.skipTest("Node.js is not installed")
        r = subprocess.run([self.node, self.drv, TEST_PAGE, scenario], capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_silent_connection_is_noticed_and_resumed(self):        # 19
        res = self.run_page("stall")
        self.assertGreaterEqual(res["eventsHits"], 2, res)
        self.assertEqual(res["lastEventIds"][1], "2", res)            # resumed after the last line it had
        self.assertFalse(res["streaming"], res)
        self.assertFalse(res["sendDisabled"], res)

    def test_late_history_keeps_the_live_reply(self):              # 20
        res = self.run_page("race")
        self.assertTrue(res["streaming"], res)
        self.assertTrue(res["liveOnPage"], res)
        self.assertTrue(any("hello" in t for t in res["page"]), res)  # my message is still shown
        self.assertTrue(any("line 1" in t for t in res["page"]), res)

    def test_expired_stream_says_how_it_ended(self):               # 22
        res = self.run_page("expired")
        self.assertIn("The PC stopped while writing", res["status"], res)

    def test_give_up_message_does_not_claim_it_is_saving(self):    # 22
        with open(TEST_PAGE, encoding="utf-8") as f:
            page = f.read()
        self.assertNotIn("it is still being saved", page)


if __name__ == "__main__":
    unittest.main()
