"""The Mimir API application (API.md). Owner: CORE.

    api = build_app(cfg, userdata, llm=None, supervisor=None)     # wires everything, starts the stream worker
    server = make_server(api)                                    # ThreadingHTTPServer on [api] host/port (127.0.0.1)
    server.serve_forever()
    ...
    api.close()

Route modules (ROUTE_MODULES) each expose register(router, api). Adding endpoints never needs an edit here.
The real entry point with llama-server, crash restarts and idle unloading is server/api/run.py (OPS).

Security (never change): the server binds to 127.0.0.1 only (Tailscale Serve reaches it on this PC); every endpoint
except GET /v1/ping, GET /test and GET /test/ needs the Bearer token; logs hold no chat text, bodies or query strings.
"""
import importlib
import ipaddress
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import chat_cli
from ..engine.config import ROOT
from ..library import settings as account
from ..library.catalog import Catalog
from . import auth
from .http import (ApiError, ClientGone, Request, Response, Router, SSEResponse, SSEWriter, error_from_exception,
                   error_response, split_target)
from .sessions import SessionPool

API_VERSION = 1
ROUTE_MODULES = ("routes_core", "routes_library", "routes_chats", "stream")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")

API_DEFAULTS = {
    "host": "127.0.0.1",
    "port": 8780,
    "token_file": ".env",
    "max_json_bytes": 1024 * 1024,
    "max_image_bytes": 10 * 1024 * 1024,
    "max_import_bytes": 50 * 1024 * 1024,
    "page_size": 30,
    "max_page_size": 100,
    "max_queue": 8,
    "stream_keep_minutes": 30,
    "ping_seconds": 15,
    "picture_url_hours": 24,
    "socket_timeout_seconds": 60,
    "session_cache": 8,
    "idle_unload_minutes": 0,
    "restart_on_crash": True,
    "max_restarts_per_hour": 5,
    "model_load_timeout_seconds": 300,
    "test_page": True,
    "thumb_px": 256,
    "medium_px": 768,
    "max_stored_px": 2048,
    "recent_searches_kept": 20,
}

# Host header names the server answers to (DNS rebinding guard): loopback names, Tailscale MagicDNS names and any IP
# literal (rebinding needs a host NAME). [api] allowed_hosts (optional list) adds more, e.g. a MagicDNS short name.
ALLOWED_HOST_NAMES = ("localhost",)
ALLOWED_HOST_SUFFIXES = (".ts.net",)


def host_allowed(value, extra=()):
    """True when a Host header value (with or without a port) names this server. A missing Host is allowed
    (HTTP/1.0 clients on this PC)."""
    if value is None:
        return True
    v = value.strip().lower()
    if not v:
        return True
    if v.startswith("["):                                  # [::1]:8780
        name = v[1:v.find("]")] if "]" in v else v[1:]
    elif v.count(":") == 1:
        name = v.split(":", 1)[0]
    else:
        name = v
    name = name.rstrip(".")
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if name in ALLOWED_HOST_NAMES or name.endswith(ALLOWED_HOST_SUFFIXES):
        return True
    return name in {str(x).strip().lower().rstrip(".") for x in (extra or ())}


# Account settings the API may show or change. adult_confirmed / adult_confirmed_at are NEVER in this list.
PUBLIC_ACCOUNT_KEYS = ("slash_commands", "show_speaker_images", "auto_progress", "clean_font", "chat_defaults")


class StaticSupervisor:
    """Stands in for run.ModelSupervisor when nothing manages llama-server (unit tests, or a server started by hand).
    Same interface: status(), ensure_ready(timeout), touch(), start(), stop()."""

    def __init__(self, model_name="", state="ready", error=None):
        self.model_name = model_name
        self.state = state
        self.error = error
        self.since = time.time()

    def status(self):
        return {"state": self.state, "error": self.error, "model": self.model_name, "since": self.since,
                "restarts": 0, "last_load_s": None}

    def ensure_ready(self, timeout=300):
        if self.state != "ready":
            from .run import ModelUnavailable
            raise ModelUnavailable(self.error or "The model is not available.")

    def touch(self):
        pass

    def start(self):
        pass

    def stop(self):
        pass


class ApiLog:
    """userdata/logs/api.log: one line per request: time, method, route pattern, status, milliseconds.
    Never the raw path's query string, a body, a header value or chat text."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def write(self, line):
        try:
            with self._lock, open(self.path, "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
        except OSError:
            pass

    def request(self, method, route, status, ms):
        self.write(f"{method} {route or '-'} {status} {ms:.0f}ms")

    def error(self, method, route, exc):
        # only the type and where it happened (file:line of the innermost frames), never the message: messages can
        # carry chat text
        tb = traceback.extract_tb(exc.__traceback__)[-3:]
        where = " < ".join(f"{os.path.basename(f.filename)}:{f.lineno}" for f in reversed(tb))
        self.write(f"ERROR {method} {route or '-'} {exc.__class__.__name__} at {where}")


def _has_body(headers):
    """True when the request says it has a body: a Content-Length other than 0, or any Transfer-Encoding other than
    identity (chunked bodies are refused unread, so their bytes must never be read as the next request)."""
    if headers.get("Content-Length") not in (None, "0"):
        return True
    return (headers.get("Transfer-Encoding") or "").strip().lower() not in ("", "identity")


class Api:
    """Everything a handler needs, as req.api:
    cfg, api_cfg ([api] merged over API_DEFAULTS), userdata, core (chat_cli.App: db, store, lib, playable, ...),
    db, store, catalog (library Catalog), llm, runner (JobRunner or None), sessions (SessionPool),
    streams (stream.StreamManager), supervisor (run.ModelSupervisor or StaticSupervisor), token (auth.TokenStore),
    log (ApiLog), router (Router), started_at."""

    def __init__(self, cfg, userdata, llm=None, supervisor=None, token_file=None):
        self.cfg = cfg
        self.api_cfg = {**API_DEFAULTS, **(cfg.get("api") or {})}
        self.userdata = os.path.abspath(userdata)
        os.makedirs(os.path.join(self.userdata, "logs"), exist_ok=True)
        self.core = chat_cli.App(cfg, self.userdata, llm=llm)
        self.db = self.core.db
        self.store = self.core.store
        self.llm = self.core.llm
        self.catalog = Catalog(self.userdata)
        self.runner = None
        self.sessions = SessionPool(self, max_cached=self.api_cfg["session_cache"])
        self.streams = None
        self.supervisor = supervisor or StaticSupervisor(os.path.basename(cfg["server"]["model"]))
        tf = token_file or self.api_cfg["token_file"]
        self.token = auth.TokenStore(tf if os.path.isabs(tf) else os.path.join(ROOT, tf))
        self.log = ApiLog(os.path.join(self.userdata, "logs", "api.log"))
        self.auth_limiter = auth.FailedAuthLimiter()
        self.allowed_hosts = tuple(self.api_cfg.get("allowed_hosts") or ())
        self.router = Router()
        self.started_at = time.time()
        self._closed = False

    # ------------------------------------------------------------------ helpers shared by route modules
    def account_settings(self):
        """The full account settings (INTERNAL: contains the 18+ flag; never serialise this)."""
        return account.load_settings(self.userdata)

    def public_account_settings(self):
        """The account settings the phone may see: never adult_confirmed or adult_confirmed_at."""
        s = account.load_settings(self.userdata)
        return {k: s[k] for k in PUBLIC_ACCOUNT_KEYS}

    def picture_url(self, kind, def_id, name, size="thumb"):
        """Signed relative URL of a definition's picture: kind character | persona | story, size full | medium |
        thumb. None for an empty name. Valid for [api] picture_url_hours."""
        if not name:
            return None
        path = f"/v1/pictures/{kind}/{def_id}/{name}"
        sig = self.token.sign(path, float(self.api_cfg["picture_url_hours"]) * 3600)
        return f"{path}?size={size}&{sig}"

    def picture_ref(self, kind, def_id, name):
        """API.md PictureRef: {"name", "thumb", "medium", "full"} (signed URLs), or None for an empty name."""
        if not name:
            return None
        return {"name": name, **{s: self.picture_url(kind, def_id, name, s) for s in ("thumb", "medium", "full")}}

    def placeholder_ref(self):
        return {"name": None, **{s: self.placeholder_url(s) for s in ("thumb", "medium", "full")}}

    def placeholder_url(self, size="thumb"):
        path = "/v1/pictures/placeholder"
        return f"{path}?size={size}&{self.token.sign(path, float(self.api_cfg['picture_url_hours']) * 3600)}"

    def model_version(self):
        return self.core.model_version()

    # ------------------------------------------------------------------ dispatch
    def dispatch(self, h):
        """Handle one request on the http.server handler h."""
        t0 = time.perf_counter()
        method = h.command
        route_name, status = "", 500
        try:
            try:
                if not host_allowed(h.headers.get("Host"), self.allowed_hosts):
                    raise ApiError(421, "wrong_host", "This server does not answer to that host name.")
                path, query = split_target(h.path)
                route, params = self.router.match(method, path)
                route_name = route.pattern
                req = Request(method, path, query, h.headers, params, api=self, rfile=h.rfile,
                              client=h.client_address, route=route.pattern)
                auth.check_request(req, route.auth)
                resp = route.handler(req)
                # a body the handler did not read must not be taken as the next request on this connection
                if req._body is None and _has_body(h.headers):
                    h.close_connection = True
            except Exception as e:                       # every handler error becomes the JSON error shape
                err = error_from_exception(e)
                if err.status >= 500 and not isinstance(e, ApiError):
                    self.log.error(method, route_name, e)
                if _has_body(h.headers):
                    h.close_connection = True            # the body may be unread
                resp = error_response(err)
            if isinstance(resp, SSEResponse):
                status = 200
                self._send_sse(h, resp)
            else:
                status = resp.status
                self._send(h, resp)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ClientGone):
            h.close_connection = True
        finally:
            self.log.request(method, route_name, status, (time.perf_counter() - t0) * 1000)

    @staticmethod
    def _security_headers(h):
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Referrer-Policy", "no-referrer")
        h.send_header("X-Frame-Options", "DENY")

    def _send(self, h, resp):
        body = resp.body if h.command != "HEAD" else b""
        h.send_response(resp.status)
        for k, v in resp.headers.items():
            h.send_header(k, v)
        self._security_headers(h)
        if h.close_connection:
            h.send_header("Connection", "close")
        h.send_header("Content-Length", str(len(resp.body)))
        h.end_headers()
        if body:
            h.wfile.write(body)

    def _send_sse(self, h, resp):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream; charset=utf-8")
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-Accel-Buffering", "no")
        h.send_header("Transfer-Encoding", "chunked")
        for k, v in resp.headers.items():
            h.send_header(k, v)
        self._security_headers(h)
        h.end_headers()
        h.wfile.flush()
        w = SSEWriter(h.wfile)
        try:
            resp.run(w)
        except ClientGone:
            h.close_connection = True
        finally:
            w.finish()

    # ------------------------------------------------------------------ shutdown
    def close(self, before_db_close=None):
        """Stop the stream worker (a running reply is stopped and kept), the job runner and the database.
        before_db_close: an optional callable run after the worker and jobs stopped but while the database is still
        open (run.py uses it for the exit backup)."""
        if self._closed:
            return
        self._closed = True
        if self.streams is not None:
            try:
                self.streams.stop()
            except Exception as e:
                self.log.error("CLOSE", "streams", e)
        if self.runner is not None:
            self.runner.stop()
        if before_db_close is not None:
            try:
                before_db_close()
            except Exception as e:
                self.log.error("CLOSE", "before_db_close", e)
        self.db.close()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Mimir"
    sys_version = ""
    api = None                      # set by make_server

    def setup(self):
        self.timeout = float(self.api.api_cfg["socket_timeout_seconds"])
        super().setup()

    def log_message(self, format, *args):      # the default logs the raw path (query strings): never
        pass

    def _go(self):
        self.api.dispatch(self)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _go


class MimirHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    api = None                      # set by make_server

    def handle_error(self, request, client_address):
        """The default prints a traceback to stderr. A phone that drops the connection is normal (say nothing);
        anything else gets one api.log line with the type and place only."""
        exc = sys.exc_info()[1]
        if exc is None or isinstance(exc, (ConnectionError, TimeoutError)):
            return
        if self.api is not None:
            self.api.log.error("-", "server", exc)


def build_app(cfg, userdata, *, llm=None, supervisor=None, token_file=None, start_worker=True, start_jobs=True,
              create_token=True):
    """Create the Api, register every route module, create the stream manager and start what was asked for.
    llm: a LlamaServer-like object (tests pass a fake). Does NOT start llama-server (run.py's supervisor does)."""
    api = Api(cfg, userdata, llm=llm, supervisor=supervisor, token_file=token_file)
    if create_token:
        api.token.ensure()
    from . import stream as stream_mod
    api.streams = stream_mod.StreamManager(api)
    for name in ROUTE_MODULES:
        importlib.import_module(f"{__package__}.{name}").register(api.router, api)
    if start_jobs and cfg.get("memory", {}).get("extract", False):
        api.core.start_jobs()
        api.runner = api.core.runner
    if start_worker:
        api.streams.start()
    return api


def make_server(api, host=None, port=None):
    """A ThreadingHTTPServer bound to [api] host (must be a loopback address) and port (0 = any free port)."""
    host = host or api.api_cfg["host"]
    if host not in LOCAL_HOSTS:
        raise ValueError(f"[api] host must be 127.0.0.1 (got {host!r}). Mimir only listens on this PC; Tailscale "
                         "Serve makes it reachable from the phone.")
    port = api.api_cfg["port"] if port is None else port
    handler = type("MimirHandler", (_Handler,), {"api": api})
    server = MimirHTTPServer((host, int(port)), handler)
    server.api = api
    return server
