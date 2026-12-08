"""Phase 5 API core: router, errors, auth, dispatcher, SSE writer, paging, session pool. Fake model, no GPU.
Owner: CORE (the designer wrote the skeleton tests; CORE adds status, ping, /test and admin tests)."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from api_helpers import ApiHarness, PERSONA, STORY_CHARACTER, STORY_STORY  # noqa: E402
from server.api import auth  # noqa: E402
from server.api.http import (ApiError, Router, SSEResponse, decode_cursor, encode_cursor, iso_time,  # noqa: E402
                             json_response, split_target)


class RouterTests(unittest.TestCase):
    def test_match_and_convert(self):
        r = Router()
        r.get("/v1/chats/{chat_id:int}/messages/{message_id:int}", lambda req: None)
        r.get("/v1/pictures/{kind}/{def_id:id}/{name:picture}", lambda req: None, auth="token_or_signature")
        route, p = r.match("GET", "/v1/chats/3/messages/12")
        self.assertEqual(p, {"chat_id": 3, "message_id": 12})
        route, p = r.match("GET", "/v1/pictures/character/chr_jinyun01/img_0123456789ab.png")
        self.assertEqual(p["def_id"], "chr_jinyun01")
        with self.assertRaises(ApiError) as e:
            r.match("GET", "/v1/pictures/character/chr_jinyun01/../../x.png")
        self.assertEqual(e.exception.status, 404)
        with self.assertRaises(ApiError) as e:
            r.match("POST", "/v1/chats/3/messages/12")
        self.assertEqual((e.exception.status, e.exception.code), (405, "method_not_allowed"))

    def test_duplicate_route_refused(self):
        r = Router()
        r.get("/v1/x", lambda req: None)
        with self.assertRaises(ValueError):
            r.get("/v1/x", lambda req: None)

    def test_split_target_refuses_encoded_traversal(self):
        with self.assertRaises(ApiError):
            split_target("/v1/pictures/character/chr_a1b2/..%2f..%2fsettings.json")
        path, q = split_target("/v1/library/search?q=jin+yun&limit=5")
        self.assertEqual((path, q["q"], q["limit"]), ("/v1/library/search", ["jin yun"], ["5"]))

    def test_cursor_round_trip_and_bad_cursor(self):
        self.assertEqual(decode_cursor(encode_cursor({"o": 30})), {"o": 30})
        with self.assertRaises(ApiError) as e:
            decode_cursor("!!!not-a-cursor")
        self.assertEqual(e.exception.code, "bad_cursor")

    def test_iso_time(self):
        self.assertRegex(iso_time(1765100000.5) or "", r"^2025-12-0[67]T\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertRegex(iso_time("2026-12-06T12:00:00"), r"^2026-12-06T12:00:00[+-]\d\d:\d\d$")
        self.assertIsNone(iso_time(""))


class TokenTests(unittest.TestCase):
    def test_ensure_rotate_and_signature(self):
        import tempfile
        d = tempfile.mkdtemp()
        p = os.path.join(d, ".env")
        with open(p, "w", encoding="utf-8") as f:
            f.write("OTHER=1\n")
        ts = auth.TokenStore(p)
        self.assertTrue(ts.ensure())
        self.assertFalse(ts.ensure())
        t1 = ts.value()
        self.assertGreaterEqual(len(t1), 43)
        with open(p, encoding="utf-8") as f:
            self.assertIn("OTHER=1", f.read())               # other lines are kept
        q = ts.sign("/v1/pictures/placeholder", 60)
        exp, sig = [x.split("=", 1)[1] for x in q.split("&")]
        self.assertTrue(ts.check_signature("/v1/pictures/placeholder", exp, sig))
        self.assertFalse(ts.check_signature("/v1/pictures/other", exp, sig))
        self.assertFalse(ts.check_signature("/v1/pictures/placeholder", str(int(time.time()) - 5), sig))
        time.sleep(0.02)
        t2 = ts.rotate()
        self.assertNotEqual(t1, t2)
        self.assertEqual(ts.value(), t2)
        self.assertFalse(ts.check_signature("/v1/pictures/placeholder", exp, sig))   # rotation invalidates links


class DispatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h = ApiHarness()
        api = cls.h.api

        def boom(req):
            raise RuntimeError("secret chat text must not reach the log")

        def echo(req):
            return json_response({"got": req.json(), "params": req.params})

        def sse(req):
            def run(w):
                for i in range(1, 4):
                    w.event("line", {"n": i}, id=i)
                w.comment("ping")
                w.event("done", {"ok": True}, id=4)
            return SSEResponse(run)

        def missing(req):
            raise KeyError("message 99 is not in this chat")

        api.router.get("/v1/_test/boom", boom)
        api.router.post("/v1/_test/echo/{n:int}", echo)
        api.router.get("/v1/_test/sse", sse)
        api.router.get("/v1/_test/open", lambda req: json_response({"ok": True}), auth="none")
        api.router.get("/v1/_test/missing", missing)

    @classmethod
    def tearDownClass(cls):
        cls.h.close()

    def test_auth_required(self):
        r = self.h.request("GET", "/v1/_test/missing", auth=False)
        self.assertEqual((r.status, r.json["error"]["code"]), (401, "unauthorized"))
        r = self.h.request("GET", "/v1/_test/missing", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(r.status, 401)
        self.assertEqual(self.h.request("GET", "/v1/_test/open", auth=False).status, 200)

    def test_error_shape_and_mapping(self):
        r = self.h.request("GET", "/v1/_test/missing")
        self.assertEqual(r.status, 404)
        self.assertEqual(set(r.json["error"]), {"code", "message", "details"})
        self.assertEqual(r.json["error"]["message"], "message 99 is not in this chat")
        r = self.h.request("GET", "/v1/nothing/here")
        self.assertEqual((r.status, r.json["error"]["code"]), (404, "not_found"))

    def test_internal_error_hides_message_and_log_has_no_text(self):
        r = self.h.request("GET", "/v1/_test/boom")
        self.assertEqual((r.status, r.json["error"]["code"]), (500, "internal_error"))
        self.assertNotIn("secret", r.body.decode())
        with open(os.path.join(self.h.userdata, "logs", "api.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertIn("RuntimeError", log)
        self.assertNotIn("secret", log)

    def test_json_body_and_limits(self):
        r = self.h.request("POST", "/v1/_test/echo/7", json_body={"a": 1})
        self.assertEqual(r.json, {"got": {"a": 1}, "params": {"n": 7}})
        r = self.h.request("POST", "/v1/_test/echo/7", body=b"[1,2]", headers={"Content-Type": "application/json"})
        self.assertEqual(r.json["error"]["code"], "bad_json")
        big = b'{"a":"' + b"x" * (1024 * 1024 + 10) + b'"}'
        r = self.h.request("POST", "/v1/_test/echo/7", body=big, headers={"Content-Type": "application/json"})
        self.assertEqual((r.status, r.json["error"]["code"]), (413, "payload_too_large"))

    def test_query_not_logged(self):
        self.h.request("GET", "/v1/_test/missing?q=my+private+search")
        with open(os.path.join(self.h.userdata, "logs", "api.log"), encoding="utf-8") as f:
            self.assertNotIn("private", f.read())

    def test_sse_chunked(self):
        ev = self.h.sse("/v1/_test/sse")
        self.assertEqual([e[1] for e in ev], ["line", "line", "line", "done"])
        self.assertEqual([e[0] for e in ev], [1, 2, 3, 4])

    def test_signed_picture_route_mode(self):
        hits = []
        self.h.api.router.get("/v1/_test/pic/{name:picture}",
                              lambda req: hits.append(1) or json_response({"ok": True}), auth="token_or_signature")
        path = "/v1/_test/pic/img_0123456789ab.png"
        q = self.h.api.token.sign(path, 60)
        self.assertEqual(self.h.request("GET", f"{path}?{q}", auth=False).status, 200)
        self.assertEqual(self.h.request("GET", f"{path}?exp=1&sig=00", auth=False).status, 401)
        self.assertEqual(self.h.request("GET", path).status, 200)                 # the Bearer token works too

    def test_never_binds_outside_localhost(self):
        from server.api.app import make_server
        with self.assertRaises(ValueError):
            make_server(self.h.api, host="0.0.0.0", port=0)


class SessionPoolTests(unittest.TestCase):
    def setUp(self):
        self.h = ApiHarness(start_worker=False)

    def tearDown(self):
        self.h.close()

    def test_create_use_and_busy(self):
        pool = self.h.api.sessions
        cid = pool.create(STORY_STORY, PERSONA)
        with pool.use(cid) as s:
            self.assertEqual(s.chat_id, cid)
            self.assertEqual(s.account_settings.get("adult_confirmed"), False)
            got = []

            def other():
                try:
                    with pool.use(cid, wait=0.1):
                        got.append("entered")
                except ApiError as e:
                    got.append(e.code)
            t = threading.Thread(target=other)
            t.start()
            t.join()
            self.assertEqual(got, ["chat_busy"])
        with self.assertRaises(ApiError) as e:
            with pool.use(99999):
                pass
        self.assertEqual(e.exception.code, "chat_not_found")

    def test_create_refuses_unknown_scenario_and_missing_story(self):
        pool = self.h.api.sessions
        with self.assertRaises(ValueError):
            pool.create(STORY_CHARACTER, PERSONA, scenario_id="nope")
        with self.assertRaises(ApiError) as e:
            pool.create("sty_doesnotexist", PERSONA)
        self.assertEqual(e.exception.status, 404)

    def test_picture_ref_is_signed(self):
        ref = self.h.api.picture_ref("character", "chr_jinyun01", "img_0123456789ab.png")
        self.assertEqual(set(ref), {"name", "thumb", "medium", "full"})
        self.assertIn("&sig=", ref["thumb"])
        self.assertNotIn(self.h.token, ref["full"])
        self.assertIsNone(self.h.api.picture_ref("character", "chr_jinyun01", ""))

    def test_public_settings_never_hold_the_adult_flag(self):
        pub = self.h.api.public_account_settings()
        self.assertNotIn("adult_confirmed", pub)
        self.assertNotIn("adult_confirmed_at", pub)



# ---------------------------------------------------------------------------------------------------- CORE additions
class FakeSupervisor:
    """Same interface as run.ModelSupervisor; the test sets state / error by hand."""

    def __init__(self, state="ready", error=None):
        self.state, self.error = state, error
        self.since = time.time() - 30

    def status(self):
        return {"state": self.state, "error": self.error, "model": "fake-model.gguf", "since": self.since,
                "restarts": 2, "last_load_s": 7.94}

    def ensure_ready(self, timeout=None):
        pass

    def touch(self):
        pass

    def start(self):
        pass

    def stop(self):
        pass


def _no_secret_keys(test, obj):
    text = repr(obj).lower()
    for bad in ("adult", "content_level", "explicit", "mature"):
        test.assertNotIn(bad, text)


class StatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sup = FakeSupervisor()
        cls.h = ApiHarness(supervisor=cls.sup)

    @classmethod
    def tearDownClass(cls):
        cls.h.close()

    def tearDown(self):
        self.sup.state, self.sup.error = "ready", None
        self.h.api.streams.__dict__.pop("queue_info", None)

    def status(self):
        r = self.h.request("GET", "/v1/status")
        self.assertEqual(r.status, 200, r)
        return r.json

    def test_ready_shape(self):
        st = self.status()
        self.assertEqual(set(st), {"state", "api_version", "error", "uptime_s", "model", "queue"})
        self.assertEqual((st["state"], st["api_version"], st["error"]), ("ready", 1, None))
        self.assertEqual(set(st["model"]), {"state", "model", "since", "restarts", "last_load_s"})
        self.assertEqual(st["model"]["state"], "ready")
        self.assertEqual(st["model"]["model"], "fake-model.gguf")
        self.assertEqual(st["model"]["restarts"], 2)
        self.assertEqual(st["model"]["last_load_s"], 7.9)
        self.assertRegex(st["model"]["since"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual(st["queue"], {"running": None, "running_chat_id": None, "waiting": 0})
        self.assertGreaterEqual(st["uptime_s"], 0)
        _no_secret_keys(self, st)

    def test_each_supervisor_state(self):
        cases = [("starting", None, "loading"), ("ready", None, "ready"), ("unloaded", None, "ready"),
                 ("error", "llama-server crashed too often.", "error"), ("stopped", None, "error")]
        for sup_state, err, want in cases:
            with self.subTest(sup_state=sup_state):
                self.sup.state, self.sup.error = sup_state, err
                st = self.status()
                self.assertEqual(st["state"], want)
                self.assertEqual(st["model"]["state"], sup_state)
                if want == "error":
                    self.assertTrue(st["error"])
                    if err:
                        self.assertEqual(st["error"], err)
                else:
                    self.assertIsNone(st["error"])

    def test_busy_while_a_reply_runs(self):
        self.h.api.streams.queue_info = lambda: {"running": "s_0123456789abcdef", "running_chat_id": 3, "waiting": 2}
        st = self.status()
        self.assertEqual(st["state"], "busy")
        self.assertEqual(st["queue"], {"running": "s_0123456789abcdef", "running_chat_id": 3, "waiting": 2})
        self.sup.state = "starting"                     # loading wins over busy (the reply waits for the model)
        self.assertEqual(self.status()["state"], "loading")
        self.sup.state = "error"
        self.assertEqual(self.status()["state"], "error")

    def test_status_needs_the_token(self):
        self.assertEqual(self.h.request("GET", "/v1/status", auth=False).status, 401)

    def test_ping_without_token(self):
        r = self.h.request("GET", "/v1/ping", auth=False)
        self.assertEqual((r.status, r.json), (200, {"ok": True}))
        self.assertEqual(self.h.request("GET", "/v1/ping").json, {"ok": True})
        self.sup.state = "error"
        self.assertEqual(self.h.request("GET", "/v1/ping", auth=False).json, {"ok": True})   # says nothing more

    def test_test_page(self):
        for path in ("/test", "/test/"):
            with self.subTest(path=path):
                r = self.h.request("GET", path, auth=False)
                self.assertEqual(r.status, 200)
                self.assertEqual(r.headers["Content-Type"], "text/html; charset=utf-8")
                self.assertEqual(r.headers["Cache-Control"], "no-store")
                csp = r.headers["Content-Security-Policy"]
                for part in ("default-src 'self'", "connect-src 'self'", "frame-ancestors 'none'",
                             "base-uri 'none'", "form-action 'none'", "img-src 'self' data:"):
                    self.assertIn(part, csp)
                self.assertEqual(r.headers["X-Frame-Options"], "DENY")
                self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
                self.assertIn(b"<html", r.body.lower())
                self.assertEqual(int(r.headers["Content-Length"]), len(r.body))
        self.assertEqual(self.h.request("POST", "/test", auth=False).status, 405)

    def test_logs_hold_no_query_strings_or_token(self):
        self.h.request("GET", "/v1/status?q=my+secret+words")
        self.h.request("GET", "/test?token=hidden-value", auth=False)
        self.h.request("GET", "/v1/ping?x=private-thing", auth=False)
        with open(os.path.join(self.h.userdata, "logs", "api.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertIn("GET /v1/status 200", log)
        self.assertIn("GET /test 200", log)
        for bad in ("secret", "hidden-value", "private-thing", "?", self.h.token):
            self.assertNotIn(bad, log)


class TestPageSwitchTests(unittest.TestCase):
    def test_off_switch(self):
        h = ApiHarness(start_worker=False, api={"test_page": False})
        try:
            for path in ("/test", "/test/"):
                r = h.request("GET", path, auth=False)
                self.assertEqual((r.status, r.json["error"]["code"]), (404, "not_found"))
            self.assertEqual(h.request("GET", "/v1/ping", auth=False).status, 200)
        finally:
            h.close()


class AdminTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix="mimir_admin_")
        self.env = os.path.join(self.dir, ".env")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_admin(self, *args):
        import io
        from server.api import admin
        out = io.StringIO()
        code = admin.main(["token", *args, "--token-file", self.env], out=out)
        return code, out.getvalue()

    def test_show_without_a_token(self):
        code, text = self.run_admin("--show")
        self.assertEqual(code, 1)
        self.assertIn("--rotate", text)
        self.assertFalse(os.path.exists(self.env))          # --show never creates one

    def test_rotate_then_show(self):
        with open(self.env, "w", encoding="utf-8") as f:
            f.write("OTHER=keep me\n")
        code, text = self.run_admin("--rotate")
        self.assertEqual(code, 0)
        new = text.splitlines()[1].strip()
        self.assertGreaterEqual(len(new), 43)
        code, shown = self.run_admin("--show")
        self.assertEqual((code, shown.strip()), (0, new))   # only the token, easy to copy
        with open(self.env, encoding="utf-8") as f:
            content = f.read()
        self.assertIn("OTHER=keep me", content)
        self.assertEqual(content.count("MIMIR_API_TOKEN="), 1)

    def test_bad_arguments(self):
        import contextlib
        import io
        from server.api import admin
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(admin.main(["token"], out=io.StringIO()), 2)                   # needs --show or --rotate
            self.assertEqual(admin.main(["token", "--show", "--rotate"], out=io.StringIO()), 2)
            self.assertEqual(admin.main([], out=io.StringIO()), 2)

    def test_rotate_locks_out_the_old_token_at_once(self):
        h = ApiHarness(start_worker=False)
        try:
            old = h.token
            hdr = {"Authorization": f"Bearer {old}"}
            self.assertEqual(h.request("GET", "/v1/status", headers=hdr).status, 200)
            self.env = h.token_file
            code, text = self.run_admin("--rotate")
            self.assertEqual(code, 0)
            new = text.splitlines()[1].strip()
            self.assertNotEqual(new, old)
            r = h.request("GET", "/v1/status", headers=hdr)          # same running server, no restart
            self.assertEqual((r.status, r.json["error"]["code"]), (401, "unauthorized"))
            self.assertEqual(h.request("GET", "/v1/status", headers={"Authorization": f"Bearer {new}"}).status, 200)
            with open(os.path.join(h.userdata, "logs", "api.log"), encoding="utf-8") as f:
                log = f.read()
            self.assertNotIn(old, log)
            self.assertNotIn(new, log)
        finally:
            h.close()


class AuthLimiterTests(unittest.TestCase):
    def test_limiter_window(self):
        now = [100.0]
        lim = auth.FailedAuthLimiter(limit=3, window=60, clock=lambda: now[0])
        for _ in range(3):
            lim.check()
            lim.failed()
        with self.assertRaises(ApiError) as e:
            lim.check()
        self.assertEqual((e.exception.status, e.exception.code), (429, "too_many_attempts"))
        self.assertIn("Retry-After", e.exception.headers)
        now[0] += 61
        lim.check()                                          # the window passed

    def test_wrong_tokens_lock_out_for_a_while(self):
        h = ApiHarness(start_worker=False)
        try:
            now = [1000.0]
            h.api.auth_limiter = auth.FailedAuthLimiter(clock=lambda: now[0])
            for _ in range(10):                              # a missing header does not count
                self.assertEqual(h.request("GET", "/v1/status", auth=False).status, 401)
            for _ in range(auth.MAX_FAILED_AUTH):
                self.assertEqual(h.request("GET", "/v1/status", headers={"Authorization": "Bearer nope"}).status,
                                 401)
            # wrong tokens wait now; the right token still gets through (Phase 5 review: no lockout of the phone)
            r = h.request("GET", "/v1/status", headers={"Authorization": "Bearer nope"})
            self.assertEqual((r.status, r.json["error"]["code"]), (429, "too_many_attempts"))
            self.assertTrue(r.headers.get("Retry-After"))
            self.assertEqual(h.request("GET", "/v1/status").status, 200)
            self.assertEqual(h.request("GET", "/v1/ping", auth=False).status, 200)   # no-auth routes still answer
            now[0] += auth.FAILED_AUTH_WINDOW + 1
            self.assertEqual(h.request("GET", "/v1/status").status, 200)
        finally:
            h.close()

    def test_expired_picture_links_do_not_count(self):
        h = ApiHarness(start_worker=False)
        try:
            h.api.router.get("/v1/_test/pic/{name:picture}", lambda req: json_response({"ok": True}),
                             auth="token_or_signature")
            for _ in range(auth.MAX_FAILED_AUTH + 5):
                r = h.request("GET", "/v1/_test/pic/img_0123456789ab.png?exp=1&sig=00", auth=False)
                self.assertEqual(r.status, 401)
            self.assertEqual(h.request("GET", "/v1/status").status, 200)
        finally:
            h.close()


class HostCheckTests(unittest.TestCase):
    def test_host_allowed(self):
        from server.api.app import host_allowed
        for ok in ("127.0.0.1:8780", "127.0.0.1", "localhost:8780", "LOCALHOST", "[::1]:8780", "::1",
                   "mypc.tail1234.ts.net", "mypc.tail1234.ts.net:443", "mypc.tail1234.ts.net.", "100.101.102.103",
                   None, ""):
            self.assertTrue(host_allowed(ok), ok)
        for bad in ("evil.example", "evil.example:8780", "localhost.evil.example", "ts.net.evil.example",
                    "mypc"):
            self.assertFalse(host_allowed(bad), bad)
        self.assertTrue(host_allowed("mypc:8780", extra=["MyPC"]))

    def test_wrong_host_refused(self):
        h = ApiHarness(start_worker=False)
        try:
            r = h.request("GET", "/v1/ping", auth=False, headers={"Host": "rebind.evil.example"})
            self.assertEqual((r.status, r.json["error"]["code"]), (421, "wrong_host"))
            r = h.request("GET", "/test", auth=False, headers={"Host": "rebind.evil.example:8780"})
            self.assertEqual(r.status, 421)
            r = h.request("GET", "/v1/status", headers={"Host": "mypc.tail1234.ts.net"})
            self.assertEqual(r.status, 200)
        finally:
            h.close()


class ServerErrorTests(unittest.TestCase):
    def test_dropped_connection_is_quiet_and_other_errors_logged_without_text(self):
        import contextlib
        import io
        h = ApiHarness(start_worker=False)
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                try:
                    raise ConnectionResetError("reset by phone")
                except ConnectionResetError:
                    h.server.handle_error(None, ("127.0.0.1", 1))
                try:
                    raise RuntimeError("secret chat text")
                except RuntimeError:
                    h.server.handle_error(None, ("127.0.0.1", 1))
            self.assertEqual(err.getvalue(), "")
            with open(os.path.join(h.userdata, "logs", "api.log"), encoding="utf-8") as f:
                log = f.read()
            self.assertIn("RuntimeError", log)
            self.assertNotIn("ConnectionResetError", log)
            self.assertNotIn("secret", log)
        finally:
            h.close()


if __name__ == "__main__":
    unittest.main()
