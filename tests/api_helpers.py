"""Shared helpers for the Phase 5 API tests (fake model, temporary userdata, a real HTTP server on a free port).
Owner: CORE. Other builders use it and never edit it (put extra helpers in your own test file).

    h = ApiHarness(replies=['Jinyun: "Again."'])
    r = h.request("GET", "/v1/status")            # r.status, r.headers, r.json (or r.body for non-JSON)
    events = h.sse("/v1/streams/s_x/events")       # [(id, event, data)] until a "done" event (or timeout)
    h.close()

Never uses the real userdata/, .env, llama-server or the GPU: userdata is a temporary copy of tests/fixtures/userdata
and the token file is a temporary file.
"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..")))
sys.path.insert(0, HERE)

from server.engine.config import load_config  # noqa: E402
from server.api.app import build_app, make_server  # noqa: E402
from test_persist import FakeLLM, EOS, J, S, G  # noqa: E402,F401

FIX = os.path.join(HERE, "fixtures", "userdata")
STORY_CHARACTER = "sty_jinyun01"     # character mode, Jinyun
STORY_STORY = "sty_namgung1"         # story mode, Jinyun, Soha, Gwak
STORY_MINOR = "sty_minor001"         # has someone under 18 (content level none)
PERSONA = "ply_hyun0001"


def temp_userdata():
    """A fresh copy of the fixture userdata in a new temporary folder. Returns its path."""
    d = tempfile.mkdtemp(prefix="mimir_api_")
    ud = os.path.join(d, "userdata")
    shutil.copytree(FIX, ud)
    os.makedirs(os.path.join(ud, "logs"), exist_ok=True)
    return ud


def test_config(api=None, memory_extract=False):
    """config.toml with staged replies off (as the other unit tests), background extraction off unless asked, and
    [api] overrides."""
    cfg = load_config()
    for mode in ("character", "story"):
        cfg["length"][mode]["normal"]["staged"] = False
    cfg.setdefault("memory", {})["extract"] = memory_extract
    cfg["api"] = {**(cfg.get("api") or {}), "port": 0, **(api or {})}
    return cfg


class Resp:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body
        ctype = headers.get("Content-Type", "")
        self.json = None
        if ctype.startswith("application/json") and body:
            self.json = json.loads(body.decode("utf-8"))

    def __repr__(self):
        return f"<Resp {self.status} {self.json if self.json is not None else self.body[:80]!r}>"


class ApiHarness:
    def __init__(self, replies=(), *, llm=None, start_worker=True, start_jobs=False, api=None, supervisor=None,
                 memory_extract=False, userdata=None):
        self.userdata = userdata or temp_userdata()
        self.token_file = os.path.join(os.path.dirname(self.userdata), "test.env")
        self.cfg = test_config(api, memory_extract=memory_extract)
        self.llm = llm if llm is not None else FakeLLM(replies)
        self.api = build_app(self.cfg, self.userdata, llm=self.llm, supervisor=supervisor,
                             token_file=self.token_file, start_worker=start_worker, start_jobs=start_jobs)
        self.server = make_server(self.api, port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                                       name="mimir-api-test", daemon=True)
        self.thread.start()

    @property
    def token(self):
        return self.api.token.value()

    def conn(self, timeout=10):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)

    def request(self, method, path, json_body=None, body=None, headers=None, auth=True, timeout=10):
        """One request on a new connection. json_body: sent as JSON. body: raw bytes (set Content-Type yourself)."""
        h = dict(headers or {})
        if auth and "Authorization" not in h:
            h["Authorization"] = f"Bearer {self.token}"
        data = body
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

    def sse(self, path, last_event_id=None, timeout=10, until="done", auth=True, max_events=10000):
        """Read Server-Sent Events from path until an event named `until` (or timeout / the server ends it).
        Returns [(id or None, event, data dict)]. Ping comments are skipped."""
        h = {"Accept": "text/event-stream"}
        if auth:
            h["Authorization"] = f"Bearer {self.token}"
        if last_event_id is not None:
            h["Last-Event-ID"] = str(last_event_id)
        c = self.conn(timeout)
        out = []
        try:
            c.request("GET", path, headers=h)
            r = c.getresponse()
            if r.status != 200:
                raise AssertionError(f"SSE {path} -> {r.status} {r.read()[:300]!r}")
            ev = {"id": None, "event": "message", "data": []}
            deadline = time.time() + timeout
            while time.time() < deadline and len(out) < max_events:
                line = r.readline()
                if not line:
                    break
                line = line.decode("utf-8").rstrip("\r\n")
                if line == "":
                    if ev["data"]:
                        data = json.loads("\n".join(ev["data"]))
                        out.append((ev["id"], ev["event"], data))
                        if ev["event"] == until:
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
        finally:
            c.close()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.api.close()
        shutil.rmtree(os.path.dirname(self.userdata), ignore_errors=True)
