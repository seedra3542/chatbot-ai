"""Phase 5 OPS tests: the llama-server supervisor (fake llama-server, no GPU), the run/stop entry point, the
one-instance lock, and the TEMPORARY /test page (static checks, plus a Node.js run of the page against a real test
server when Node is installed). Owner: OPS.

Never starts llama-server, never uses the real userdata/ or .env: everything runs on temporary copies.
"""
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from api_helpers import ApiHarness, PERSONA, STORY_CHARACTER, temp_userdata, test_config  # noqa: E402
from server.api import run  # noqa: E402
from server.api.run import (InstanceLock, ModelSupervisor, ModelUnavailable, StopWatcher, check_host,  # noqa: E402
                            port_in_use, preflight, request_stop, serve, server_running)
from server.engine.llm import LLMError  # noqa: E402

TEST_PAGE = os.path.join(os.path.dirname(HERE), "server", "api", "static", "test.html")


def wait_for(cond, timeout=5.0, step=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


# ---------------------------------------------------------------------- fakes
class FakeProc:
    def __init__(self):
        self.returncode = None

    def poll(self):
        return self.returncode


class FakeLlama:
    """Stands in for server/engine/llm.LlamaServer's lifecycle: start(log_path, model, timeout), stop(), healthy(),
    proc. gate: a threading.Event the load waits for (a slow load). fail: how many loads fail."""

    def __init__(self, gate=None, fail=0):
        self.proc = None
        self.starts = []
        self.stops = 0
        self.gate = gate
        self.fail = fail
        self.external_up = False         # a llama-server this process did not start answers on the port

    def start(self, log_path=None, model=None, timeout=120):
        self.starts.append({"log_path": log_path, "model": model, "timeout": timeout})
        if self.external_up:
            return False
        p = self.proc = FakeProc()       # like Popen: the process exists at once
        if self.gate is not None:
            while not self.gate.wait(0.005):
                if p.returncode is not None:
                    raise LLMError(f"llama-server exited with code {p.returncode}")
        if self.fail > 0:
            self.fail -= 1
            p.returncode = 1
            raise LLMError("llama-server exited with code 1")
        return True

    def stop(self):
        if self.proc is not None and self.proc.returncode is None:
            self.proc.returncode = 0
            self.stops += 1
        self.proc = None

    def healthy(self):
        return self.external_up or (self.proc is not None and self.proc.returncode is None)

    def crash(self):
        self.proc.returncode = 3


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


CFG = {"server": {"model": "models/x/gemma-test-Q5.gguf"}}


def make_sup(llm=None, *, has_work=None, clock=None, log=None, **kw):
    llm = llm or FakeLlama()
    lines = [] if log is None else log
    kw.setdefault("poll_seconds", 0.01)
    kw.setdefault("retry_delay", 0.0)
    sup = ModelSupervisor(CFG, llm, log_path=None, has_work=has_work or (lambda: False), clock=clock or Clock(),
                          log=lines.append, **kw)
    return sup, llm, lines


# ---------------------------------------------------------------------- supervisor
class SupervisorTest(unittest.TestCase):
    def setUp(self):
        self.sups = []

    def tearDown(self):
        for s in self.sups:
            s.stop()

    def sup(self, *a, **kw):
        s, llm, lines = make_sup(*a, **kw)
        self.sups.append(s)
        return s, llm, lines

    def test_status_before_start_is_stopped(self):
        s, _llm, _ = self.sup()
        st = s.status()
        self.assertEqual(set(st), {"state", "error", "model", "since", "restarts", "last_load_s"})
        self.assertEqual(st["state"], "stopped")
        self.assertEqual(st["model"], "gemma-test-Q5.gguf")
        with self.assertRaises(ModelUnavailable):
            s.ensure_ready(0.1)

    def test_start_is_non_blocking_then_ready(self):
        gate = threading.Event()
        s, llm, _ = self.sup(FakeLlama(gate=gate))
        t0 = time.monotonic()
        s.start()
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertTrue(wait_for(lambda: llm.starts))
        self.assertEqual(s.status()["state"], "starting")
        gate.set()
        s.ensure_ready(5)
        st = s.status()
        self.assertEqual(st["state"], "ready")
        self.assertIsNotNone(st["last_load_s"])
        self.assertEqual(st["restarts"], 0)
        self.assertEqual(len(llm.starts), 1)

    def test_passes_model_log_and_timeout(self):
        llm = FakeLlama()
        s = ModelSupervisor(CFG, llm, log_path="x.log", has_work=lambda: False, model="models/y/fallback.gguf",
                            load_timeout=123, poll_seconds=0.01)
        self.sups.append(s)
        s.start()
        s.ensure_ready(5)
        self.assertEqual(llm.starts[0], {"log_path": "x.log", "model": "models/y/fallback.gguf", "timeout": 123.0})
        self.assertEqual(s.status()["model"], "fallback.gguf")

    def test_last_load_seconds_uses_clock(self):
        gate = threading.Event()
        clock = Clock()
        s, llm, _ = self.sup(FakeLlama(gate=gate), clock=clock)
        s.start()
        self.assertTrue(wait_for(lambda: llm.starts))    # the load has begun (its start time is taken)
        clock.t += 7.5
        gate.set()
        s.ensure_ready(5)
        self.assertAlmostEqual(s.status()["last_load_s"], 7.5, places=1)

    def test_crash_restarts(self):
        s, llm, lines = self.sup()
        s.start()
        s.ensure_ready(5)
        llm.crash()
        self.assertTrue(wait_for(lambda: len(llm.starts) == 2 and s.status()["state"] == "ready"))
        self.assertEqual(s.status()["restarts"], 1)
        s.ensure_ready(1)
        self.assertTrue(any("stopped by itself" in l and "restart 1" in l for l in lines))

    def test_restart_cap_gives_error(self):
        s, llm, _ = self.sup(max_restarts_per_hour=2)
        s.start()
        s.ensure_ready(5)
        for n in (2, 3):
            llm.crash()
            self.assertTrue(wait_for(lambda: len(llm.starts) == n and s.status()["state"] == "ready"), n)
        llm.crash()                       # third crash within the hour: more than 2 restarts
        self.assertTrue(wait_for(lambda: s.status()["state"] == "error"))
        st = s.status()
        self.assertEqual(st["restarts"], 2)
        self.assertEqual(len(llm.starts), 3)
        self.assertIn("Restart Mimir", st["error"])
        with self.assertRaises(ModelUnavailable) as cm:
            s.ensure_ready(1)
        self.assertEqual(str(cm.exception), st["error"])
        time.sleep(0.1)                   # error is sticky: no more starts
        self.assertEqual(len(llm.starts), 3)

    def test_restart_window_is_one_hour(self):
        clock = Clock()
        s, llm, _ = self.sup(max_restarts_per_hour=1, clock=clock)
        s.start()
        s.ensure_ready(5)
        llm.crash()
        self.assertTrue(wait_for(lambda: len(llm.starts) == 2 and s.status()["state"] == "ready"))
        clock.t += 3601                   # the first restart is now more than an hour old
        llm.crash()
        self.assertTrue(wait_for(lambda: len(llm.starts) == 3 and s.status()["state"] == "ready"))
        self.assertEqual(s.status()["restarts"], 2)

    def test_no_restart_when_switched_off(self):
        s, llm, _ = self.sup(restart_on_crash=False)
        s.start()
        s.ensure_ready(5)
        llm.crash()
        self.assertTrue(wait_for(lambda: s.status()["state"] == "error"))
        self.assertEqual(len(llm.starts), 1)
        with self.assertRaises(ModelUnavailable):
            s.ensure_ready(1)

    def test_failed_load_is_retried_then_error(self):
        s, llm, _ = self.sup(FakeLlama(fail=10), max_restarts_per_hour=3)
        s.start()
        self.assertTrue(wait_for(lambda: s.status()["state"] == "error"))
        self.assertEqual(len(llm.starts), 4)  # first try + 3 restarts
        with self.assertRaises(ModelUnavailable):
            s.ensure_ready(1)

    def test_failed_first_load_recovers(self):
        s, llm, _ = self.sup(FakeLlama(fail=1))
        s.start()
        s.ensure_ready(5)
        self.assertEqual(len(llm.starts), 2)
        self.assertEqual(s.status()["restarts"], 1)

    def test_ensure_ready_timeout(self):
        gate = threading.Event()
        s, _llm, _ = self.sup(FakeLlama(gate=gate))
        s.start()
        t0 = time.monotonic()
        with self.assertRaises(ModelUnavailable) as cm:
            s.ensure_ready(0.2)
        self.assertLess(time.monotonic() - t0, 2)
        self.assertIn("too long", str(cm.exception))
        gate.set()
        s.ensure_ready(5)

    def test_idle_unload_and_reload_on_request(self):
        clock = Clock()
        s, llm, lines = self.sup(clock=clock, idle_unload_minutes=1)
        s.start()
        s.ensure_ready(5)
        clock.t += 59
        time.sleep(0.1)
        self.assertEqual(s.status()["state"], "ready")
        clock.t += 2
        self.assertTrue(wait_for(lambda: s.status()["state"] == "unloaded"))
        self.assertEqual(llm.stops, 1)
        self.assertIsNone(llm.proc)
        s.ensure_ready(5)                 # the next reply reloads it
        self.assertEqual(s.status()["state"], "ready")
        self.assertEqual(len(llm.starts), 2)
        self.assertEqual(s.status()["restarts"], 0)   # an unload is not a crash
        self.assertTrue(any("unloading" in l for l in lines))

    def test_touch_restarts_idle_timer(self):
        clock = Clock()
        s, _llm, _ = self.sup(clock=clock, idle_unload_minutes=1)
        s.start()
        s.ensure_ready(5)
        clock.t += 50
        s.touch()
        clock.t += 50
        time.sleep(0.1)
        self.assertEqual(s.status()["state"], "ready")
        clock.t += 11
        self.assertTrue(wait_for(lambda: s.status()["state"] == "unloaded"))

    def test_has_work_blocks_unload_and_reloads(self):
        clock = Clock()
        work = {"busy": True}
        s, llm, _ = self.sup(clock=clock, idle_unload_minutes=1, has_work=lambda: work["busy"])
        s.start()
        s.ensure_ready(5)
        clock.t += 600
        time.sleep(0.15)
        self.assertEqual(s.status()["state"], "ready")
        work["busy"] = False
        self.assertTrue(wait_for(lambda: s.status()["state"] == "unloaded"))
        work["busy"] = True               # e.g. pending memory jobs: reload without a reply asking
        self.assertTrue(wait_for(lambda: s.status()["state"] == "ready"))
        self.assertEqual(len(llm.starts), 2)

    def test_has_work_error_never_unloads(self):
        clock = Clock()

        def broken():
            raise RuntimeError("database is locked")
        s, _llm, lines = self.sup(clock=clock, idle_unload_minutes=1, has_work=broken)
        s.start()
        s.ensure_ready(5)
        clock.t += 600
        time.sleep(0.15)
        self.assertEqual(s.status()["state"], "ready")
        self.assertTrue(any("has_work check failed: RuntimeError" in l for l in lines))
        self.assertFalse(any("locked" in l for l in lines))

    def test_zero_idle_minutes_never_unloads(self):
        clock = Clock()
        s, llm, _ = self.sup(clock=clock, idle_unload_minutes=0)
        s.start()
        s.ensure_ready(5)
        clock.t += 10 ** 6
        time.sleep(0.1)
        self.assertEqual(s.status()["state"], "ready")
        self.assertEqual(llm.stops, 0)

    def test_stop_stops_llama_and_thread(self):
        s, llm, _ = self.sup()
        s.start()
        s.ensure_ready(5)
        thread = s._thread
        s.stop()
        self.assertEqual(s.status()["state"], "stopped")
        self.assertIsNone(llm.proc)
        self.assertFalse(thread.is_alive())
        with self.assertRaises(ModelUnavailable):
            s.ensure_ready(1)

    def test_stop_during_a_slow_load_is_quick(self):
        gate = threading.Event()          # never set: the load would wait forever
        s, llm, _ = self.sup(FakeLlama(gate=gate))
        s.start()
        self.assertTrue(wait_for(lambda: llm.proc is not None))
        t0 = time.monotonic()
        s.stop()
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual(s.status()["state"], "stopped")

    def test_stop_wakes_waiting_ensure_ready(self):
        gate = threading.Event()
        s, _llm, _ = self.sup(FakeLlama(gate=gate))
        s.start()
        errors = []

        def waiter():
            try:
                s.ensure_ready(30)
            except ModelUnavailable as e:
                errors.append(e)
        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.05)
        s.stop()
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(errors), 1)

    def test_external_server_is_watched_by_health(self):
        llm = FakeLlama()
        llm.external_up = True            # e.g. left running by the command-line chat
        s, _llm, _ = self.sup(llm)
        s.start()
        s.ensure_ready(5)
        self.assertIsNone(llm.proc)
        llm.external_up = False           # it went away
        self.assertTrue(wait_for(lambda: len(llm.starts) == 2 and s.status()["state"] == "ready"))
        self.assertIsNotNone(llm.proc)    # now our own process
        self.assertEqual(s.status()["restarts"], 1)

    def test_on_ready_called_once(self):
        calls = []
        s, llm, _ = self.sup(on_ready=lambda: calls.append(1))
        s.start()
        s.ensure_ready(5)
        llm.crash()
        self.assertTrue(wait_for(lambda: len(llm.starts) == 2 and s.status()["state"] == "ready"))
        self.assertEqual(calls, [1])

    def test_since_changes_with_state(self):
        gate = threading.Event()
        s, _llm, _ = self.sup(FakeLlama(gate=gate))
        s.start()
        first = s.status()["since"]
        time.sleep(0.02)
        gate.set()
        s.ensure_ready(5)
        self.assertGreater(s.status()["since"], first)
        self.assertLess(abs(s.status()["since"] - time.time()), 5)

    def test_rotates_llama_log(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        log = os.path.join(d, "llama-server.log")
        with open(log, "w") as f:
            f.write("old run\n")
        llm = FakeLlama()
        s = ModelSupervisor(CFG, llm, log_path=log, has_work=lambda: False, poll_seconds=0.01)
        self.sups.append(s)
        s.start()
        s.ensure_ready(5)
        with open(log + ".prev") as f:
            self.assertEqual(f.read(), "old run\n")

    def test_status_endpoint_follows_supervisor(self):
        gate = threading.Event()
        s, _llm, _ = self.sup(FakeLlama(gate=gate))
        h = ApiHarness(supervisor=s)
        self.addCleanup(h.close)
        s.start()
        r = h.request("GET", "/v1/status")
        self.assertEqual(r.json["state"], "loading")
        self.assertEqual(r.json["model"]["state"], "starting")
        gate.set()
        s.ensure_ready(5)
        r = h.request("GET", "/v1/status")
        self.assertEqual(r.json["state"], "ready")
        self.assertEqual(r.json["model"]["model"], "gemma-test-Q5.gguf")


# ---------------------------------------------------------------------- run / stop
def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class RunTest(unittest.TestCase):
    def setUp(self):
        self.userdata = temp_userdata()
        self.tmp = os.path.dirname(self.userdata)
        self.token_file = os.path.join(self.tmp, "test.env")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def start_server(self, api=None, memory_extract=False, llm=None):
        cfg = test_config(api, memory_extract=memory_extract)
        started = threading.Event()
        out = io.StringIO()
        result = {}
        llm = llm or _ChatFakeLlama()

        def go():
            result["code"] = serve(cfg, self.userdata, llm=llm, token_file=self.token_file, port=0, out=out,
                                   started=started, stop_poll=0.05,
                                   supervisor_kwargs={"poll_seconds": 0.02, "retry_delay": 0.0})
        t = threading.Thread(target=go, daemon=True)
        t.start()
        self.assertTrue(started.wait(15), out.getvalue())
        return t, started, out, result, llm

    def http(self, port, method, path, token=None, body=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h = {}
        if token:
            h["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, (json.loads(raw) if raw and r.getheader("Content-Type", "").startswith("application/json")
                          else raw)

    def stop_server(self, t, result):
        out = io.StringIO()
        code = request_stop(self.userdata, wait=15, out=out, kill=self.fail_kill)
        t.join(15)
        self.assertFalse(t.is_alive())
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(result.get("code"), 0)
        return out.getvalue()

    def fail_kill(self, pid):
        raise AssertionError(f"taskkill fallback used for {pid}")

    def test_serve_start_status_and_clean_stop(self):
        t, started, out, result, llm = self.start_server()
        api = started.api
        token = api.token.value()
        self.assertIn("A new access token was created", out.getvalue())
        self.assertNotIn(token, out.getvalue())          # where it is, never the token itself
        self.assertTrue(server_running(self.userdata))
        with open(os.path.join(self.userdata, "run", "mimir.pid")) as f:
            self.assertEqual(int(f.read()), os.getpid())
        self.assertTrue(wait_for(lambda: self.http(started.port, "GET", "/v1/status", token)[1]["state"] == "ready",
                                 10))
        code, body = self.http(started.port, "GET", "/v1/ping")
        self.assertEqual((code, body), (200, {"ok": True}))
        stop_text = self.stop_server(t, result)
        self.assertIn("Mimir stopped", stop_text)
        self.assertFalse(server_running(self.userdata))
        self.assertFalse(os.path.exists(os.path.join(self.userdata, "run", "mimir.pid")))
        self.assertFalse(os.path.exists(os.path.join(self.userdata, "run", "stop.request")))
        self.assertIsNone(llm.proc)                       # llama-server stopped
        backups = os.listdir(os.path.join(self.userdata, "backups"))
        self.assertTrue(any("exit" in b for b in backups), backups)
        # the exit backup is complete (it needs the database open, so it must run before the database closes)
        exit_dir = os.path.join(self.userdata, "backups", next(b for b in backups if "exit" in b))
        self.assertEqual(sorted(os.listdir(exit_dir)), ["definitions.zip", "mimir.db"])
        self.assertNotIn("exit backup failed", out.getvalue())
        with open(os.path.join(self.userdata, "logs", "api.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertNotIn(token, log)
        self.assertIn("model: model ready", log)
        self.assertIn("server stopped", log)
        # the port is free again
        with self.assertRaises(ConnectionError):
            self.http(started.port, "GET", "/v1/ping")

    def test_second_server_refused(self):
        t, started, _out, result, _llm = self.start_server()
        out = io.StringIO()
        code = serve(test_config(), self.userdata, llm=_ChatFakeLlama(), token_file=self.token_file, port=0,
                     out=out)
        self.assertEqual(code, 2)
        self.assertIn("already running", out.getvalue())
        self.assertIn(str(os.getpid()), out.getvalue())
        self.assertTrue(server_running(self.userdata))    # the first one is untouched
        self.stop_server(t, result)

    def test_port_in_use_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(8)
        self.addCleanup(s.close)
        port = s.getsockname()[1]
        self.assertTrue(port_in_use("127.0.0.1", port))
        out = io.StringIO()
        code = serve(test_config(), self.userdata, llm=_ChatFakeLlama(), token_file=self.token_file, port=port,
                     out=out)
        self.assertEqual(code, 2)
        self.assertIn("already in use", out.getvalue())
        self.assertFalse(server_running(self.userdata))   # the lock was released again
        self.assertFalse(port_in_use("127.0.0.1", _free_port()))

    def test_non_loopback_host_refused(self):
        for host in ("0.0.0.0", "192.168.1.5", "100.64.0.1", ""):
            with self.assertRaises(SystemExit):
                check_host({"host": host})
            with self.assertRaises(SystemExit):
                serve(test_config({"host": host}), self.userdata, llm=_ChatFakeLlama(), token_file=self.token_file,
                      port=0, out=io.StringIO())
        self.assertEqual(check_host({"host": "127.0.0.1"}), "127.0.0.1")
        self.assertFalse(os.path.exists(self.token_file))  # refused before anything was made

    def test_existing_token_kept_and_not_announced(self):
        from server.api.auth import write_token
        write_token(self.token_file, "k" * 43)
        t, started, out, result, _llm = self.start_server()
        self.assertNotIn("new access token", out.getvalue())
        self.assertEqual(started.api.token.value(), "k" * 43)
        self.stop_server(t, result)

    def test_stop_when_not_running(self):
        out = io.StringIO()
        self.assertEqual(request_stop(self.userdata, wait=1, out=out, kill=self.fail_kill), 0)
        self.assertIn("not running", out.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.userdata, "run", "stop.request")))

    def test_main_stop_command(self):
        out = io.StringIO()
        self.assertEqual(run.main(["stop", "--userdata", self.userdata, "--wait", "1"], out=out), 0)
        self.assertIn("not running", out.getvalue())

    def test_stop_falls_back_to_kill(self):
        lock = InstanceLock(self.userdata)          # a "server" that holds the lock but never answers stop requests
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)
        killed = []

        def kill(pid):
            killed.append(pid)
            lock.release()                           # the process ends: Windows frees the lock
        out = io.StringIO()
        code = request_stop(self.userdata, wait=0.3, out=out, kill=kill, poll=0.02)
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(killed, [os.getpid()])
        self.assertIn("did not stop within", out.getvalue())

    def test_stop_reports_failure_when_kill_does_not_help(self):
        lock = InstanceLock(self.userdata)
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)
        out = io.StringIO()
        start = time.monotonic()
        orig = run.time.monotonic
        # skip the 10 s wait after the kill by making time run fast inside request_stop
        offset = {"v": 0.0}

        def fast():
            offset["v"] += 1.0
            return orig() + offset["v"]
        run.time.monotonic = fast
        try:
            code = request_stop(self.userdata, wait=0.1, out=out, kill=lambda pid: None, poll=0.001)
        finally:
            run.time.monotonic = orig
        self.assertEqual(code, 1)
        self.assertIn("still running", out.getvalue())
        self.assertLess(time.monotonic() - start, 5)

    def test_lock_released_frees_new_start(self):
        a = InstanceLock(self.userdata)
        self.assertTrue(a.acquire())
        b = InstanceLock(self.userdata)
        self.assertFalse(b.acquire())
        a.release()
        self.assertTrue(b.acquire())
        b.release()

    def test_stale_pid_file_does_not_block(self):
        os.makedirs(os.path.join(self.userdata, "run"), exist_ok=True)
        with open(os.path.join(self.userdata, "run", "mimir.pid"), "w") as f:
            f.write("999999")                        # left by a crashed server
        self.assertFalse(server_running(self.userdata))
        lock = InstanceLock(self.userdata)
        self.assertTrue(lock.acquire())
        lock.release()

    def test_old_stop_request_is_ignored(self):
        os.makedirs(os.path.join(self.userdata, "run"), exist_ok=True)
        path = os.path.join(self.userdata, "run", "stop.request")
        with open(path, "w") as f:
            f.write("stop\n")
        fired = threading.Event()
        w = StopWatcher(self.userdata, fired.set, poll_seconds=0.01)
        w.start()
        self.addCleanup(w.close)
        time.sleep(0.1)
        self.assertFalse(fired.is_set())
        with open(path, "w") as f:
            f.write("stop\n")
        self.assertTrue(fired.wait(2))
        self.assertFalse(os.path.exists(path))

    def test_preflight_names_missing_files(self):
        cfg = {"server": {"exe": "tools/nope/llama-server.exe", "model": "models/nope.gguf"}}
        problems = preflight(cfg, None)
        self.assertEqual(len(problems), 2)
        self.assertIn("llama-server was not found", problems[0])
        self.assertIn("model file was not found", problems[1])

    def test_jobs_start_only_after_model_ready(self):
        gate = threading.Event()
        llm = _ChatFakeLlama(gate=gate)
        t, started, _out, result, _ = self.start_server(memory_extract=True, llm=llm)
        api = started.api
        time.sleep(0.1)
        self.assertIsNone(api.runner)                 # still loading: no extraction attempts wasted
        gate.set()
        self.assertTrue(wait_for(lambda: api.runner is not None, 5))
        self.stop_server(t, result)

    def test_idle_unload_then_reply_reloads(self):
        """Integration with STREAM and CHATS: an unloaded model is loaded again for the next reply."""
        t, started, _out, result, llm = self.start_server(api={"idle_unload_minutes": 0.002})   # 0.12 s
        api, port = started.api, started.port
        token = api.token.value()
        self.assertTrue(wait_for(lambda: api.supervisor.status()["state"] == "unloaded", 10))
        code, body = self.http(port, "GET", "/v1/status", token)
        self.assertEqual((body["state"], body["model"]["state"]), ("ready", "unloaded"))
        code, body = self.http(port, "POST", "/v1/chats", token, {"story_id": STORY_CHARACTER,
                                                                   "persona_id": PERSONA})
        self.assertEqual(code, 201, body)
        chat_id = body["chat"]["id"]
        code, body = self.http(port, "POST", f"/v1/chats/{chat_id}/messages", token,
                               {"text": "Hello.", "client_message_id": "ops-1"})
        self.assertIn(code, (200, 202), body)
        sid = body["stream"]["stream_id"]
        self.assertTrue(wait_for(lambda: self.http(port, "GET", f"/v1/streams/{sid}", token)[1]["stream"]["status"]
                                 not in ("queued", "running"), 10))
        info = self.http(port, "GET", f"/v1/streams/{sid}", token)[1]["stream"]
        self.assertEqual(info["status"], "done", info)
        self.assertGreaterEqual(len(llm.starts), 2)    # loaded again for the reply
        self.stop_server(t, result)


class _ChatFakeLlama(FakeLlama):
    """FakeLlama plus the chat side of FakeLLM (the engine's stream/count calls), for a whole server."""

    def __init__(self, gate=None, fail=0):
        super().__init__(gate=gate, fail=fail)
        from test_persist import FakeLLM
        self._chat = FakeLLM([])

    def count(self, text):
        return self._chat.count(text)

    def stream(self, *a, **kw):
        return self._chat.stream(*a, **kw)


# ---------------------------------------------------------------------- test page
class TestPageStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(TEST_PAGE, encoding="utf-8") as f:
            cls.page = f.read()
        cls.script = "\n".join(re.findall(r"<script>(.*?)</script>", cls.page, re.S))

    def test_marked_temporary_in_code_and_ui(self):
        self.assertIn("TEMPORARY TEST PAGE", self.page)         # comment
        self.assertIn('class="temp">TEMPORARY test page', self.page)   # visible banner
        self.assertIn("(temporary)", re.search(r"<title>(.*?)</title>", self.page).group(1))

    def test_no_flag_or_content_level(self):
        low = self.page.lower()
        for word in ("adult", "18+", "content level", "content_level", "contentlevel", "explicit", "mature",
                     "innocence", "romance"):
            self.assertNotIn(word, low, word)

    def test_never_renders_html(self):
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                    "setAttribute(\"on", "javascript:"):
            self.assertNotIn(bad, self.script, bad)
        self.assertIn("textContent", self.script)

    def test_only_v1_paths_and_this_server(self):
        self.assertNotRegex(self.page, r"https?://")              # nothing from other sites
        self.assertNotIn("EventSource(", self.script)             # cannot send the token header
        self.assertNotIn("src=", self.page)                       # no external scripts or images
        paths = re.findall(r"""["'](/[^"'\s]*)["']""", self.script)
        self.assertTrue(paths)
        for p in paths:                 # full paths, or suffixes added after "/v1/chats/" + id
            self.assertTrue(p.startswith("/v1/") or re.fullmatch(r"/[a-z]+", p), p)
        # every fetch goes through the two guarded places: api() and the stream reader
        self.assertEqual(self.script.count("fetch("), 2)
        self.assertGreaterEqual(self.script.count('indexOf("/v1/") !== 0'), 2)

    def test_uses_the_contract_endpoints(self):
        for needle in ('"/v1/chats"', 'kind: kind, status: "ready"', 'allTitles("story")', 'allTitles("persona")',
                       '"/messages"', '"/regenerate"', '"/v1/streams/"', '"/stop"', 'client_message_id',
                       'Last-Event-ID', "getReader()", "randomUUID", "getRandomValues", "localStorage",
                       '"Bearer "'):
            self.assertIn(needle, self.script, needle)

    def test_token_never_in_url(self):
        self.assertNotRegex(self.script, r"[?&]token=")
        self.assertNotRegex(self.script, r"q\(\{[^}]*token")

    def test_phone_friendly(self):
        self.assertIn('name="viewport"', self.page)
        self.assertIn("width=device-width", self.page)

    def test_script_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "page.js")
        with open(p, "w", encoding="utf-8") as f:
            f.write(self.script)
        r = subprocess.run([node, "--check", p], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_served_at_test_with_csp(self):
        h = ApiHarness()
        self.addCleanup(h.close)
        r = h.request("GET", "/test", auth=False)
        self.assertEqual(r.status, 200)
        self.assertIn("default-src 'self'", r.headers.get("Content-Security-Policy", ""))
        with open(TEST_PAGE, "rb") as f:
            self.assertEqual(r.body, f.read())


# ---------------------------------------------------------------------- the page itself, run in Node
NODE_DRIVER = r"""
// Runs the TEMPORARY test page's script in Node with a tiny fake DOM, against a real Mimir test server.
const fs = require("fs");
const [, , pagePath, base, token, storyId, personaId, mode] = process.argv;
const page = fs.readFileSync(pagePath, "utf8");
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

class ClassList {
  constructor(o) { this.o = o; }
  _get() { return (this.o.className || "").split(/\s+/).filter(Boolean); }
  add(c) { const s = this._get(); if (!s.includes(c)) s.push(c); this.o.className = s.join(" "); }
  remove(c) { this.o.className = this._get().filter(x => x !== c).join(" "); }
  toggle(c, on) { if (on === undefined) on = !this.contains(c); on ? this.add(c) : this.remove(c); return on; }
  contains(c) { return this._get().includes(c); }
}
class El {
  constructor(tag, id) {
    this.tagName = tag.toUpperCase(); this.id = id || ""; this.className = ""; this.children = [];
    this.parentNode = null; this._text = ""; this._value = undefined; this.disabled = false; this.dataset = {};
    this.style = {}; this.listeners = {}; this.classList = new ClassList(this);
  }
  get firstChild() { return this.children[0] || null; }
  appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
  insertBefore(c, ref) {
    c.parentNode = this;
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(c); else this.children.splice(i, 0, c);
    return c;
  }
  removeChild(c) { this.children = this.children.filter(x => x !== c); c.parentNode = null; return c; }
  set textContent(v) { this.children = []; this._text = String(v); }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(""); }
  set innerHTML(v) { throw new Error("innerHTML used"); }
  get value() {
    if (this._value !== undefined) return this._value;
    if (this.tagName === "SELECT") return this.children.length ? this.children[0].value : "";
    return "";
  }
  set value(v) { this._value = v; }
  addEventListener(n, f) { (this.listeners[n] = this.listeners[n] || []).push(f); }
  click() { if (!this.disabled) (this.listeners.click || []).forEach(f => f({})); }
}
const ids = {};
for (const m of page.matchAll(/<(\w+)[^>]*\sid="([^"]+)"/g)) ids[m[2]] = new El(m[1], m[2]);
const store = new Map([["mimir_test_token", token]]);
global.document = {
  getElementById: id => ids[id] || null,
  createElement: t => new El(t),
  body: { scrollHeight: 1000 },
};
global.window = {
  localStorage: { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, v),
                  removeItem: k => store.delete(k) },
  crypto: globalThis.crypto, scrollTo: () => {}, innerHeight: 800, scrollY: 0,
};
const realFetch = globalThis.fetch;
const calls = [];
let dropped = false;
global.fetch = (path, opts) => {
  const h = (opts && opts.headers) || {};
  calls.push({ method: (opts && opts.method) || "GET", path, auth: h.Authorization === "Bearer " + token,
               lastEventId: h["Last-Event-ID"] || null });
  const p = realFetch(base + path, opts);
  if (mode !== "drop" || dropped || !path.endsWith("/events")) return p;
  // "drop": the first event stream breaks after its first line event, like a phone losing signal
  dropped = true;
  return p.then(r => {
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let seen = "";
    const body = new ReadableStream({
      async pull(ctrl) {
        const c = await reader.read();
        if (c.done) { ctrl.close(); return; }
        seen += dec.decode(c.value, { stream: true });
        ctrl.enqueue(c.value);
        if (/event: line[\s\S]*?\n\n/.test(seen)) { reader.cancel(); ctrl.error(new TypeError("network lost")); }
      }
    });
    return { ok: r.ok, status: r.status, body };
  });
};

const until = async (cond, what, ms = 15000) => {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (cond()) return; await new Promise(r => setTimeout(r, 20)); }
  throw new Error("timed out waiting for " + what + "; status: " + ids.status.textContent + "; text: " + ids.messages.textContent + "; calls: " + JSON.stringify(calls));
};
const hidden = id => ids[id].classList.contains("hidden");

(async () => {
  new Function(script)();
  await until(() => !hidden("listView"), "the chat list");
  ids.newChatBtn.click();
  await until(() => ids.storySel.children.length && ids.personaSel.children.length, "the story list");
  const stories = ids.storySel.children.map(o => o.value);
  ids.storySel.value = storyId;
  ids.personaSel.value = personaId;
  ids.startBtn.click();
  await until(() => !hidden("chatView"), "the new chat");
  await until(() => ids.messages.children.length >= 1, "the opening");
  ids.input.value = "*I bow* Teach me. (keep it short)";
  ids.sendBtn.click();
  if (mode === "stop") {
    await until(() => ids.messages.textContent.includes("LINE-1"), "the first streamed line");
    ids.stopBtn.click();
    await until(() => ids.stopBtn.disabled === true && /Stopped/.test(ids.status.textContent), "the stop");
    await new Promise(r => setTimeout(r, 300));     // the history reload after done
    console.log(JSON.stringify({ text: ids.messages.textContent, status: ids.status.textContent, calls }));
    process.exit(0);
  }
  if (mode === "drop") {
    await until(() => ids.stopBtn.disabled === true && ids.messages.textContent.includes("LINE-4"),
                "the whole reply after the drop");
    await new Promise(r => setTimeout(r, 300));
    console.log(JSON.stringify({ text: ids.messages.textContent, status: ids.status.textContent, calls }));
    process.exit(0);
  }
  await until(() => ids.stopBtn.disabled === true && ids.messages.textContent.includes("FIRST-REPLY"),
              "the first reply");
  const afterSend = ids.messages.textContent;
  ids.regenBtn.click();
  await until(() => ids.messages.textContent.includes("SECOND-REPLY") && ids.stopBtn.disabled === true,
              "the regenerated reply");
  console.log(JSON.stringify({ stories, afterSend, afterRegen: ids.messages.textContent,
                               title: ids.title.textContent, status: ids.status.textContent, calls }));
  process.exit(0);
})().catch(e => { console.error(String(e && e.stack || e)); process.exit(1); });
"""


SLOW_LINES = ["Again. From the first stance, LINE-1.", "Slower this time, LINE-2.", "Keep your elbow in, LINE-3.",
              "Now the third form, LINE-4.", "Breathe before you strike, LINE-5.", "Your feet are late, LINE-6.",
              "Watch my blade, not my eyes, LINE-7.", "Enough for one morning, LINE-8."]


def slow_reply(n):
    return "\n".join(f'Jinyun: "{t}"' for t in SLOW_LINES[:n])


class SlowLLM:
    """FakeLLM whose chat replies arrive one line at a time with a pause (so a reply can be stopped or dropped)."""

    def __init__(self, replies, pause=0.25):
        from test_persist import FakeLLM
        self._f = FakeLLM([])
        self.replies = list(replies)
        self.pause = pause

    def count(self, text):
        return self._f.count(text)

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        if json_schema is not None or slot == 1:
            yield from self._f.stream(prompt, slot=slot, n_predict=n_predict, sampling=sampling,
                                      json_schema=json_schema)
            return
        from test_persist import EOS
        r = self.replies.pop(0) if self.replies else 'Jinyun: "Again."'
        for line in r.split("\n"):
            time.sleep(self.pause)
            yield line + "\n", None
        yield "", EOS


class TestPageInNodeTest(unittest.TestCase):
    """Runs the page's own script (with a minimal fake DOM) against a real test server: open the list, start a
    chat, send a message and see the streamed reply, Regenerate, Stop, and a dropped connection resumed with
    Last-Event-ID. Needs Node.js 18+ (fetch, ReadableStream); skipped without it."""

    def drive(self, h, mode="basic"):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        drv = os.path.join(d, "driver.js")
        with open(drv, "w", encoding="utf-8") as f:
            f.write(NODE_DRIVER)
        r = subprocess.run([node, drv, TEST_PAGE, f"http://127.0.0.1:{h.port}", h.token, STORY_CHARACTER, PERSONA,
                            mode], capture_output=True, text=True, encoding="utf-8", timeout=90)
        self.assertEqual(r.returncode, 0, (r.stderr or "") + (r.stdout or ""))
        out = json.loads(r.stdout.strip().splitlines()[-1])
        for c in out["calls"]:
            self.assertTrue(c["path"].startswith("/v1/"), c)
            self.assertTrue(c["auth"], c)
        return out

    def saved_messages(self, h):
        chats = h.request("GET", "/v1/chats").json["items"]
        self.assertEqual(len(chats), 1)
        return h.request("GET", f"/v1/chats/{chats[0]['id']}/messages").json["items"]

    def test_page_starts_chat_streams_reply_and_regenerates(self):
        h = ApiHarness(replies=['Jinyun: "FIRST-REPLY. Again."', 'Jinyun: "SECOND-REPLY. Better."'])
        self.addCleanup(h.close)
        out = self.drive(h)
        self.assertIn(STORY_CHARACTER, out["stories"])
        self.assertIn("FIRST-REPLY", out["afterSend"])
        self.assertIn("Teach me.", out["afterSend"])
        self.assertIn("SECOND-REPLY", out["afterRegen"])
        self.assertNotIn("FIRST-REPLY", out["afterRegen"])   # the new version replaces it on the active branch
        used = {(c["method"], re.sub(r"/\d+(?=/|$)", "/N", c["path"].split("?")[0])) for c in out["calls"]}
        for need in [("GET", "/v1/chats"), ("GET", "/v1/titles"), ("POST", "/v1/chats"),
                     ("GET", "/v1/chats/N/messages"), ("POST", "/v1/chats/N/messages"),
                     ("POST", "/v1/chats/N/regenerate")]:
            self.assertIn(need, used)
        self.assertTrue(any(c["path"].startswith("/v1/streams/") and c["path"].endswith("/events")
                            for c in out["calls"]))
        # the reply was saved by the server (not just shown)
        self.assertTrue(any("SECOND-REPLY" in m["text"] for m in self.saved_messages(h)))

    def test_stop_button_keeps_lines_so_far(self):
        h = ApiHarness(llm=SlowLLM([slow_reply(8)], pause=0.3))
        self.addCleanup(h.close)
        out = self.drive(h, "stop")
        self.assertIn("LINE-1", out["text"])
        self.assertNotIn("LINE-8", out["text"])
        self.assertIn("Stopped", out["status"])
        self.assertTrue(any(c["method"] == "POST" and c["path"].startswith("/v1/streams/")
                            and c["path"].endswith("/stop") for c in out["calls"]))
        reply = [m for m in self.saved_messages(h) if m["role"] == "model"][-1]
        self.assertIn("LINE-1", reply["text"])
        self.assertNotIn("LINE-8", reply["text"])

    def test_dropped_stream_resumes_with_last_event_id(self):
        h = ApiHarness(llm=SlowLLM([slow_reply(4)], pause=0.2))
        self.addCleanup(h.close)
        out = self.drive(h, "drop")
        events = [c for c in out["calls"] if c["path"].endswith("/events")]
        self.assertGreaterEqual(len(events), 2, events)
        self.assertIsNone(events[0]["lastEventId"])
        self.assertIsNotNone(events[1]["lastEventId"])      # resumed after the last event seen
        text = out["text"]
        for i in range(1, 5):
            self.assertEqual(text.count(f"LINE-{i}"), 1, text)   # every line once: nothing lost or repeated
        self.assertTrue(any("LINE-4" in m["text"] for m in self.saved_messages(h)))


if __name__ == "__main__":
    unittest.main()
