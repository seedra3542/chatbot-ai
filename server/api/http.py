"""Shared HTTP helpers for the Mimir API (API.md). Standard library only.

Owner: CORE. Other builders import from here but never edit it (ask the orchestrator for a change).

- ApiError: raise it anywhere in a handler; the dispatcher turns it into the JSON error shape:
      {"error": {"code": "snake_case", "message": "Plain English.", "details": {...}}}
- error_from_exception(e): maps library/engine exceptions to ApiError (KeyError -> 404, ValueError -> 400, ...).
- Router: routes with path patterns like "/v1/chats/{chat_id:int}/messages/{message_id:int}".
- Request: what a handler gets (query, params, JSON body with a size limit, raw body for pictures and imports).
- Response / json_response / file_response / no_content / SSEResponse: what a handler returns.
- SSEWriter: writes Server-Sent Events on a chunked HTTP/1.1 response (used by SSEResponse).
- Paging: parse_paging, encode_cursor, decode_cursor, page().
- iso_time: every time the API sends is an ISO 8601 string with the PC's UTC offset.

Handlers: def handler(req: Request) -> Response. Route modules: def register(router: Router, api) -> None.
Logs never contain chat text, request bodies or query strings (search words are private too).
"""
import base64
import binascii
import datetime
import json
import re
import urllib.parse
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------------------------------- errors
STATUS_TEXT = {400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
               409: "Conflict", 410: "Gone", 411: "Length Required", 413: "Payload Too Large",
               415: "Unsupported Media Type", 421: "Misdirected Request", 422: "Unprocessable Content",
               429: "Too Many Requests",
               500: "Internal Server Error", 503: "Service Unavailable"}


class ApiError(Exception):
    """An error the phone sees. message is plain English and safe to show; details is JSON-safe extra data."""

    def __init__(self, status, code, message, details=None, headers=None):
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.message = message
        self.details = details or {}
        self.headers = headers or {}

    def to_json(self):
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}


def _msg(e):
    """The plain message of an exception (KeyError's str() adds quotes)."""
    if isinstance(e, KeyError) and e.args:
        return str(e.args[0])
    return str(e) or e.__class__.__name__


def error_from_exception(e):
    """Map an exception raised by the engine, memory or library code to an ApiError. Unknown exceptions become a
    500 internal_error whose message says nothing about the request (the dispatcher logs only the type)."""
    if isinstance(e, ApiError):
        return e
    # imported here so this module stays importable on its own
    from ..engine.models import DefinitionError, NotPlayable
    from ..library import catalog, images, settings
    if isinstance(e, catalog.NotFound):
        return ApiError(404, "not_found", _msg(e))
    if isinstance(e, catalog.InUse):
        return ApiError(409, "in_use", _msg(e), {"chats": list(getattr(e, "chat_ids", []) or []),
                                                  "stories": list(getattr(e, "stories", []) or [])})
    if isinstance(e, catalog.MissingFields):
        return ApiError(422, "missing_fields", _msg(e), {"missing": list(getattr(e, "missing", []) or [])})
    if isinstance(e, catalog.ImportRejected):
        return ApiError(422, "import_rejected", _msg(e))
    if isinstance(e, NotPlayable):
        return ApiError(409, "not_playable", _msg(e))
    if isinstance(e, images.ImageError):
        return ApiError(422, "bad_image", _msg(e))
    if isinstance(e, settings.SettingsError):
        return ApiError(400, "invalid_setting", _msg(e))
    if isinstance(e, DefinitionError):
        return ApiError(400, "invalid_definition", _msg(e))
    if isinstance(e, FileNotFoundError):
        return ApiError(404, "not_found", "That item does not exist.")
    if isinstance(e, KeyError):
        return ApiError(404, "not_found", _msg(e))
    if isinstance(e, ValueError):
        return ApiError(400, "bad_request", _msg(e))
    return ApiError(500, "internal_error", "Something went wrong on the PC. The server log has the error type.")


# ---------------------------------------------------------------------------------------------------- times
def iso_time(value):
    """An ISO 8601 string with the PC's UTC offset, e.g. "2026-12-07T10:15:00+01:00", or None.
    Accepts epoch seconds (the database) or a naive local ISO string (the JSON definitions)."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            dt = datetime.datetime.fromtimestamp(float(value))
        else:
            dt = datetime.datetime.fromisoformat(str(value))
        if dt.tzinfo is None:
            dt = dt.astimezone()             # naive = local time on this PC
        return dt.isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        return None


# ---------------------------------------------------------------------------------------------------- responses
@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    headers: dict = field(default_factory=dict)       # Content-Type etc. Content-Length is added by the server


def json_response(data, status=200, headers=None):
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    h = {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}
    h.update(headers or {})
    return Response(status, body, h)


def no_content():
    return Response(204, b"", {"Cache-Control": "no-store"})


def error_response(err):
    r = json_response(err.to_json(), err.status, err.headers)
    return r


_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9_.-]")


def file_response(data, content_type, *, filename=None, cache="no-store", etag=None):
    """Bytes as a download (filename given: Content-Disposition attachment) or inline (pictures).
    filename is cleaned to [A-Za-z0-9_.-] so it can never inject a header."""
    h = {"Content-Type": content_type, "Cache-Control": cache, "X-Content-Type-Options": "nosniff"}
    if filename:
        h["Content-Disposition"] = f'attachment; filename="{_SAFE_FILENAME.sub("_", filename)[:100]}"'
    if etag:
        h["ETag"] = f'"{etag}"'
    return Response(200, bytes(data), h)


class SSEResponse:
    """Return this from a handler to stream Server-Sent Events. run(writer: SSEWriter) is called on the request's
    thread after the headers are sent; it returns when the stream is finished. If the phone goes away, a write raises
    ClientGone; let it propagate (the server treats it as a normal end). Nothing about the reply being written depends
    on this connection: generation runs on the stream worker (stream.py)."""

    def __init__(self, run, headers=None):
        self.run = run
        self.headers = headers or {}


class ClientGone(Exception):
    """The phone closed the connection (or stopped reading for longer than the socket timeout)."""


class SSEWriter:
    """Writes SSE frames as HTTP/1.1 chunks. One write per frame, flushed at once.
        event(name, data, id=None)  ->  "id: 7\\nevent: line\\ndata: {...}\\n\\n"
        comment("ping")              ->  ": ping\\n\\n"   (keep-alive; carries no id)
        retry(ms)                    ->  "retry: 3000\\n\\n"
    """

    def __init__(self, wfile):
        self.wfile = wfile
        self.closed = False

    def _chunk(self, data):
        if self.closed:
            raise ClientGone()
        try:
            self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError) as e:
            self.closed = True
            raise ClientGone() from e

    def event(self, event, data, id=None):
        lines = []
        if id is not None:
            lines.append(f"id: {int(id)}")
        lines.append(f"event: {event}")
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        lines.append(f"data: {payload}")            # json.dumps never emits a raw newline
        self._chunk(("\n".join(lines) + "\n\n").encode("utf-8"))

    def comment(self, text="ping"):
        self._chunk(f": {text}\n\n".encode("utf-8"))

    def retry(self, ms):
        self._chunk(f"retry: {int(ms)}\n\n".encode("utf-8"))

    def finish(self):
        """End the chunked body (the server calls this after run() returns)."""
        if not self.closed:
            try:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                pass
            self.closed = True


# ---------------------------------------------------------------------------------------------------- requests
@dataclass
class Request:
    method: str
    path: str                       # without the query string, percent-decoded per segment by the router
    query: dict                     # name -> list of values (urllib.parse.parse_qs, keep_blank_values=True)
    headers: object                 # email.message.Message from http.server (case-insensitive get)
    params: dict                    # path parameters, already converted (int for {x:int})
    api: object = None              # the app.Api
    rfile: object = None
    client: tuple = ()
    route: str = ""                 # the matched pattern, for logs
    _body: bytes = None

    # ------------------------------------------------ query
    def arg(self, name, default=None):
        v = self.query.get(name)
        return v[-1] if v else default

    def int_arg(self, name, default=None, *, min=None, max=None):
        v = self.arg(name)
        if v is None or v == "":
            return default
        try:
            n = int(v)
        except ValueError:
            raise ApiError(400, "invalid_field", f"{name} must be a whole number", {"field": name}) from None
        if (min is not None and n < min) or (max is not None and n > max):
            raise ApiError(400, "invalid_field", f"{name} must be between {min} and {max}", {"field": name})
        return n

    def bool_arg(self, name, default=False):
        v = self.arg(name)
        if v is None or v == "":
            return default
        if v.lower() in ("1", "true", "yes", "on"):
            return True
        if v.lower() in ("0", "false", "no", "off"):
            return False
        raise ApiError(400, "invalid_field", f"{name} must be true or false", {"field": name})

    def choice_arg(self, name, choices, default=None):
        v = self.arg(name, default)
        if v is not None and v not in choices:
            raise ApiError(400, "invalid_field", f"{name} must be one of: {', '.join(choices)}", {"field": name})
        return v

    # ------------------------------------------------ headers
    @property
    def content_type(self):
        return (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()

    def header(self, name, default=None):
        return self.headers.get(name, default)

    # ------------------------------------------------ body
    def body(self, max_bytes):
        """The raw body (at most max_bytes). Needs Content-Length (411 otherwise); chunked uploads are refused."""
        if self._body is not None:
            return self._body
        if (self.headers.get("Transfer-Encoding") or "").lower() not in ("", "identity"):
            raise ApiError(411, "length_required", "Send the body with a Content-Length header (no chunked upload).")
        cl = self.headers.get("Content-Length")
        if cl is None:
            if self.method in ("POST", "PUT", "PATCH"):
                raise ApiError(411, "length_required", "Send the body with a Content-Length header.")
            self._body = b""
            return self._body
        try:
            n = int(cl)
        except ValueError:
            raise ApiError(400, "bad_request", "Content-Length is not a number.") from None
        if n < 0:
            raise ApiError(400, "bad_request", "Content-Length is not valid.")
        if n > max_bytes:
            raise ApiError(413, "payload_too_large", f"The body is too large (limit {max_bytes // 1024} KB).",
                           {"limit_bytes": max_bytes})
        data = self.rfile.read(n) if n else b""
        if len(data) != n:
            raise ApiError(400, "bad_request", "The body ended early.")
        self._body = data
        return data

    def json(self, required=True):
        """The JSON object body (limit [api] max_json_bytes). Empty body: {} unless required."""
        limit = 1024 * 1024
        if self.api is not None:
            limit = int(self.api.api_cfg.get("max_json_bytes", limit))
        raw = self.body(limit)
        if not raw:
            if required:
                raise ApiError(400, "bad_json", "This request needs a JSON body.")
            return {}
        if self.content_type not in ("", "application/json"):
            raise ApiError(415, "unsupported_media_type", "Send JSON with Content-Type: application/json.")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "bad_json", "The body is not valid JSON.") from None
        if not isinstance(data, dict):
            raise ApiError(400, "bad_json", "The JSON body must be an object.")
        return data

    def last_event_id(self):
        """For SSE resume: the Last-Event-ID header, else ?after=. 0 when neither is given."""
        v = self.headers.get("Last-Event-ID")
        if v is None or v == "":
            v = self.arg("after")
        if v is None or v == "":
            return 0
        try:
            n = int(v)
        except ValueError:
            raise ApiError(400, "invalid_field", "Last-Event-ID / after must be a whole number",
                           {"field": "after"}) from None
        return max(0, n)


def require_fields(data, *names):
    """ApiError 400 invalid_field naming the first missing field."""
    for n in names:
        if n not in data or data[n] is None:
            raise ApiError(400, "invalid_field", f"{n} is required", {"field": n})


def reject_unknown(data, allowed):
    """ApiError 400 unknown_field for keys not in allowed (so a typo is never silently ignored)."""
    extra = sorted(k for k in data if k not in allowed)
    if extra:
        raise ApiError(400, "unknown_field", f"unknown field(s): {', '.join(extra)}", {"fields": extra})


# ---------------------------------------------------------------------------------------------------- paging
def encode_cursor(state):
    """Opaque cursor for the next page: URL-safe base64 of compact JSON (no padding)."""
    raw = json.dumps(state, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor):
    """The dict inside a cursor, or ApiError 400 bad_cursor."""
    if cursor is None or cursor == "":
        return None
    try:
        pad = "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(cursor + pad).decode())
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise ApiError(400, "bad_cursor", "The cursor is not valid. Start again from the first page.") from None
    if not isinstance(data, dict):
        raise ApiError(400, "bad_cursor", "The cursor is not valid. Start again from the first page.")
    return data


def parse_paging(req, default_limit=None, max_limit=None):
    """(limit, cursor dict or None) from ?limit= and ?cursor=. Defaults come from [api] page_size / max_page_size."""
    cfg = req.api.api_cfg if req.api is not None else {}
    default_limit = default_limit or int(cfg.get("page_size", 30))
    max_limit = max_limit or int(cfg.get("max_page_size", 100))
    limit = req.int_arg("limit", default_limit, min=1, max=max_limit)
    return limit, decode_cursor(req.arg("cursor"))


def page(items, limit, cursor):
    """Offset paging over a full list (fine for libraries of a few hundred items).
    Returns {"items": [...], "next_cursor": str | None}. The cursor holds {"o": offset}."""
    off = 0
    if cursor:
        off = cursor.get("o", 0)
        if not isinstance(off, int) or off < 0:
            raise ApiError(400, "bad_cursor", "The cursor is not valid. Start again from the first page.")
    chunk = items[off:off + limit]
    nxt = encode_cursor({"o": off + limit}) if off + limit < len(items) else None
    return {"items": chunk, "next_cursor": nxt}


# ---------------------------------------------------------------------------------------------------- router
_PARAM = re.compile(r"\{([a-z_][a-z0-9_]*)(?::(int|str|id|picture|slot))?\}")
_TYPES = {
    "int": (r"[0-9]{1,15}", int),
    "str": (r"[^/]{1,200}", str),
    "id": (r"[a-z]{3}_[a-z0-9]{4,32}", str),            # definition ids: chr_ ply_ sty_ lor_
    "picture": (r"img_[0-9a-f]{12}\.png", str),
    "slot": (r"[a-z]+(?::[a-z]+)?", str),               # avatar, cover, gallery, expression:happy
}
AUTH_MODES = ("token", "none", "token_or_signature")


@dataclass
class Route:
    method: str
    pattern: str
    regex: object
    converters: dict
    handler: object
    auth: str


class Router:
    """Each route module calls router.add(...) in its register(router, api). A duplicate (method, pattern) raises,
    so two builders can never silently own the same endpoint."""

    def __init__(self):
        self.routes = []

    def add(self, method, pattern, handler, *, auth="token"):
        if auth not in AUTH_MODES:
            raise ValueError(f"auth must be one of {AUTH_MODES}")
        method = method.upper()
        if any(r.method == method and r.pattern == pattern for r in self.routes):
            raise ValueError(f"route {method} {pattern} is registered twice")
        conv = {}

        def repl(m):
            name, typ = m.group(1), m.group(2) or "str"
            rx, fn = _TYPES[typ]
            conv[name] = fn
            return f"(?P<{name}>{rx})"

        rx = "^" + _PARAM.sub(repl, re.escape(pattern).replace(r"\{", "{").replace(r"\}", "}")) + "$"
        self.routes.append(Route(method, pattern, re.compile(rx), conv, handler, auth))

    def get(self, pattern, handler, **kw):
        self.add("GET", pattern, handler, **kw)

    def post(self, pattern, handler, **kw):
        self.add("POST", pattern, handler, **kw)

    def put(self, pattern, handler, **kw):
        self.add("PUT", pattern, handler, **kw)

    def patch(self, pattern, handler, **kw):
        self.add("PATCH", pattern, handler, **kw)

    def delete(self, pattern, handler, **kw):
        self.add("DELETE", pattern, handler, **kw)

    def match(self, method, path):
        """(Route, params) or ApiError 404 / 405 (with an Allow header)."""
        allowed = []
        for r in self.routes:
            m = r.regex.match(path)
            if not m:
                continue
            if r.method != method.upper():
                allowed.append(r.method)
                continue
            return r, {k: r.converters[k](v) for k, v in m.groupdict().items()}
        if allowed:
            raise ApiError(405, "method_not_allowed", f"{method} is not allowed here.", {"allow": sorted(set(allowed))},
                           headers={"Allow": ", ".join(sorted(set(allowed)))})
        raise ApiError(404, "not_found", "There is no such endpoint.")


def split_target(target):
    """(path, query dict) from a request target. Each path segment is percent-decoded; a decoded '/' or a '..'
    segment is refused (paths are never built from user text anyway)."""
    parts = urllib.parse.urlsplit(target)
    segs = []
    for s in parts.path.split("/"):
        d = urllib.parse.unquote(s)
        if "/" in d or "\\" in d or d in (".", ".."):
            raise ApiError(400, "bad_request", "The path is not valid.")
        segs.append(d)
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=True, max_num_fields=50)
    return "/".join(segs) or "/", query
