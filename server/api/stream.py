"""Reply queue, worker thread and Server-Sent Events (API.md, "Streaming"). Owner: STREAM.

How it works:
- One worker thread runs one reply at a time for the whole server (FIFO queue, at most [api] max_queue waiting).
- A reply is a generator of engine Events from a PersistentSession action (turn, regenerate, continue_reply, ...).
  The worker drives it to the end and appends each event to the stream's in-memory buffer with a sequence id (1, 2,
  3, ...). HTTP readers only read that buffer, so a phone that disconnects changes nothing: the reply finishes and is
  saved. Only stop_stream() (POST /v1/streams/{id}/stop) or a server shutdown stops it (sess.request_stop(): the
  lines already written are kept, as in the CLI).
- client_message_id: every request that writes a reply carries one. It is recorded in the api_requests table
  (schema 4, server/memory/db.py) with a hash of the request. The same id again returns the first request's stream
  (duplicate=True) and runs nothing; the same id with a different request is 409 client_message_id_reused.
  Rows still queued/running when the server starts are marked 'interrupted' (the session marks the reply 'partial').
- A chat has at most one queued or running reply: another submit for that chat is 409 chat_busy.
- Before running: api.supervisor.ensure_ready() (emits a 'loading' event first if the model is not ready, or if the
  wait takes longer than LOADING_AFTER_S, e.g. a crash the supervisor had not noticed yet). The wait runs on a helper
  thread and the worker watches the item meanwhile: a stop (POST /stop, or the server shutting down) ends the item
  'cancelled' at once, without waiting for the model load to finish. Then
  api.sessions.cancel_prewarms(except_chat_id), api.supervisor.touch(); then
  `with api.sessions.use(chat_id, wait=None) as sess:` run(sess) and drive it. touch() again at the end.
- Stop race: Session._begin_turn() clears the stop flag, so a stop asked for after the worker picked the item but
  before the session started is re-applied: a per-stream `stop_requested` flag makes the worker call
  sess.request_stop() again after every event, and stop_stream() keeps re-applying it for a few seconds.
- Buffers are kept [api] stream_keep_minutes after the end, then dropped (GET events -> 410 stream_expired).

SSE event names and data (every data object also has "stream_id"; ids are the per-stream sequence numbers):
  queued   {"position": int}                      position 1 = next to run. Sent again when it changes.
  loading  {"expected_seconds": float | None}     the model is loading (first start, after a crash or idle unload)
  started  {"chat_id": int, "action": str}
  line     {"index": int, "message_id": int | None, "block": {...}}
           index: 0-based line number in this stream. block: Block.to_dict(). message_id: the reply message being
           written (the chat's active leaf when it is a model message that this stream is writing), None for
           side-note answers and notes shown before the reply starts.
  notice   {"message": str}                       an engine "error" Event, e.g. "(Nothing to regenerate.)"; the
                                                  stream still ends with done.
  done     {"status": "done" | "stopped" | "cancelled" | "failed", "user_message_id": int | None,
            "reply_message_id": int | None, "lines": int, "error": {"code", "message"} | None,
            "result": dict | None, "status_line": str | None}
                                                  always the last event. result comes from the submitter's finish().
                                                  status_line: the reply's status line (the scene before it, as the
                                                  CLI prints it; "" when the story has none), None without a reply.
Comments ": ping" every [api] ping_seconds keep the connection open (no id).
Stats from the engine are NOT sent (they can hold text); done carries only the fields above.

Privacy: the api_requests.error column and api.log hold only error codes, ids, counts and times; never chat text,
engine stats or exception messages.
"""
import collections
import hashlib
import http.client
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from .http import ApiError, SSEResponse, error_from_exception, iso_time, json_response

ACTIONS = ("send", "regenerate", "continue", "resume", "resend", "auto", "edit")
STATUSES = ("queued", "running", "done", "stopped", "cancelled", "failed", "interrupted")
FINAL = ("done", "stopped", "cancelled", "failed", "interrupted")
EVENT_NAMES = ("queued", "loading", "started", "line", "notice", "done")
CLIENT_ID_RE = r"^[A-Za-z0-9_-]{1,64}$"
STREAM_ID_RE = r"^s_[0-9a-f]{16}$"

_CLIENT_ID = re.compile(CLIENT_ID_RE)
_STREAM_ID = re.compile(STREAM_ID_RE)

# Messages for error codes read back from api_requests (the table keeps only the code, never a message).
_STORED_ERROR_TEXT = {
    "model_unavailable": "The model could not be started.",
    "generation_failed": "No reply was written.",
    "internal_error": "Something went wrong on the PC. The server log has the error type.",
}


@dataclass
class Submitted:
    """What submit() returns; to_json() is the "stream" object in API responses."""
    stream_id: str
    chat_id: int
    action: str
    status: str                 # one of STATUSES
    position: int               # 1 = next to run; 0 when running or finished
    duplicate: bool = False     # True: this client_message_id was seen before, nothing new was queued

    def to_json(self):
        return {"stream_id": self.stream_id, "chat_id": self.chat_id, "action": self.action, "status": self.status,
                "position": self.position, "duplicate": self.duplicate,
                "events_url": f"/v1/streams/{self.stream_id}/events"}


@dataclass
class StreamEvent:
    id: int                     # sequence number, 1-based, per stream
    event: str                  # one of EVENT_NAMES
    data: dict = field(default_factory=dict)


@dataclass
class _Item:
    """One reply in memory: its queue state and its event buffer. Guarded by StreamManager._cond."""
    stream_id: str
    chat_id: int
    action: str
    run: object
    finish: object
    created: float
    status: str = "queued"
    position: int = 0
    events: list = field(default_factory=list)
    stop_requested: bool = False
    sess: object = None
    user_message_id: int = None
    reply_message_id: int = None
    error: dict = None
    lines: int = 0
    finished: float = None
    status_line: str = None

    def submitted(self, duplicate=False):
        return Submitted(self.stream_id, self.chat_id, self.action, self.status, self.position, duplicate)


def request_hash(action, request):
    """sha256 of the canonical JSON of the action and its request fields (tells a retry from a reused id)."""
    raw = json.dumps({"action": action, "request": request}, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class StreamManager:
    """api.streams. Thread-safe. Created by app.build_app; start() is called by build_app (start_worker=True)."""

    STOP_WAIT_S = 3.0           # stop_stream() waits this long for a running reply to end (re-applying the stop)
    LOADING_AFTER_S = 0.5       # a model wait longer than this gets a 'loading' event even if the state said ready

    def __init__(self, api):
        self.api = api
        cfg = api.api_cfg
        self.max_queue = int(cfg["max_queue"])
        self.keep_seconds = float(cfg["stream_keep_minutes"]) * 60
        self.ping_seconds = float(cfg["ping_seconds"])
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._items = {}                          # stream_id -> _Item (queued, running and recently finished)
        self._queue = collections.deque()         # stream_ids waiting, in order
        self._running = None                      # stream_id being written
        self._thread = None
        self._stopping = False

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        """Mark api_requests rows left queued/running by an earlier run as 'interrupted'; start the worker thread."""
        with self._cond:
            if self._thread is not None:
                return
            self._stopping = False
            with self.api.db.transaction() as c:
                c.execute("UPDATE api_requests SET status='interrupted', finished=? "
                          "WHERE status IN ('queued','running') AND action != 'create_chat'", (time.time(),))
            self._thread = threading.Thread(target=self._loop, name="mimir-stream-worker", daemon=True)
            self._thread.start()

    def stop(self, timeout=10.0):
        """Shutdown: cancel queued items (done status cancelled), stop the running reply (kept, as a stop), wait for
        the worker up to timeout seconds."""
        with self._cond:
            self._stopping = True
            waiting = [self._items[s] for s in self._queue]
            self._queue.clear()
            for item in waiting:
                self._end_locked(item, "cancelled")
            running = self._items.get(self._running) if self._running else None
            if running is not None:
                running.stop_requested = True
                sess = running.sess
            else:
                sess = None
            self._cond.notify_all()
        for item in waiting:
            self._save_row(item)
        if sess is not None:
            try:
                sess.request_stop()
            except Exception:
                pass
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)
        with self._cond:
            if self._thread is t and (t is None or not t.is_alive()):
                self._thread = None

    # ------------------------------------------------------------------ submitting
    def submit(self, chat_id, action, client_message_id, run, *, request, finish=None):
        """Queue a reply.
        chat_id: int (the caller checked the chat exists).
        action: one of ACTIONS.
        client_message_id: str matching CLIENT_ID_RE (else ApiError 400 invalid_field).
        run: Callable[[PersistentSession], Iterator[engine.Event]], e.g. lambda s: s.turn(text). Called on the worker
             thread inside `with api.sessions.use(chat_id, wait=None)`. It may raise ApiError / ValueError / KeyError
             (validation at run time): the stream then ends with done status "failed" and the mapped error.
        request: dict, the JSON-safe request fields that define it (e.g. {"text": ...}); hashed with the action to
             tell a retry from a reused id. Never logged.
        finish: optional Callable[[PersistentSession, dict], dict] called on the worker thread after the generator
             ends, still under the chat lock, with {"status", "user_message_id", "reply_message_id", "lines"}; its
             JSON-safe return value is done.result (e.g. the edit result).
        Returns Submitted. Raises ApiError 409 chat_busy (another reply queued or running for this chat), 409
        client_message_id_reused, 503 queue_full."""
        if action not in ACTIONS:
            raise ValueError(f"unknown stream action {action!r}")
        if not isinstance(client_message_id, str) or not _CLIENT_ID.match(client_message_id):
            raise ApiError(400, "invalid_field", "client_message_id must be 1 to 64 letters, digits, - or _.",
                           {"field": "client_message_id"})
        chat_id = int(chat_id)
        h = request_hash(action, request)
        db = self.api.db
        with self._cond:
            self._expire_locked()
            row = db.one("SELECT stream_id, action, request_hash, status FROM api_requests "
                         "WHERE chat_id=? AND client_message_id=?", (chat_id, client_message_id))
            if row is not None:
                if row["request_hash"] != h or row["action"] != action:
                    raise ApiError(409, "client_message_id_reused",
                                   "This client_message_id was already used for a different request. Make a new one.",
                                   {"field": "client_message_id"})
                item = self._items.get(row["stream_id"])
                if item is not None:
                    return item.submitted(duplicate=True)
                return Submitted(row["stream_id"], chat_id, row["action"], row["status"], 0, True)
            if self._chat_active_locked(chat_id) is not None:
                raise ApiError(409, "chat_busy", "A reply is queued or being written in this chat. Wait for it or "
                                                 "stop it first.", {"chat_id": chat_id})
            if self._stopping:
                raise ApiError(503, "queue_full", "The server is stopping. Try again in a moment.")
            if len(self._queue) >= self.max_queue:
                raise ApiError(503, "queue_full", "Too many replies are waiting. Try again in a moment.",
                               {"max_queue": self.max_queue})
            sid = self._new_id_locked()
            now = time.time()
            with db.transaction() as c:
                c.execute("INSERT INTO api_requests(chat_id, client_message_id, action, request_hash, stream_id, "
                          "status, created) VALUES (?,?,?,?,?, 'queued', ?)",
                          (chat_id, client_message_id, action, h, sid, now))
            item = _Item(sid, chat_id, action, run, finish, now)
            self._items[sid] = item
            self._queue.append(sid)
            item.position = len(self._queue)
            self._emit_locked(item, "queued", {"position": item.position})
            self._cond.notify_all()
            return item.submitted()

    def _new_id_locked(self):
        while True:
            sid = "s_" + secrets.token_hex(8)
            if sid not in self._items and self.api.db.one("SELECT 1 FROM api_requests WHERE stream_id=?",
                                                         (sid,)) is None:
                return sid

    # ------------------------------------------------------------------ reading
    def info(self, stream_id):
        """{"stream_id", "chat_id", "action", "status", "position", "user_message_id", "reply_message_id",
        "error", "last_event_id", "created", "finished"} or None if unknown (not in memory and not in
        api_requests)."""
        with self._cond:
            self._expire_locked()
            item = self._items.get(stream_id)
            if item is not None:
                return {"stream_id": item.stream_id, "chat_id": item.chat_id, "action": item.action,
                        "status": item.status, "position": item.position,
                        "user_message_id": item.user_message_id, "reply_message_id": item.reply_message_id,
                        "error": dict(item.error) if item.error else None,
                        "last_event_id": item.events[-1].id if item.events else 0,
                        "created": iso_time(item.created), "finished": iso_time(item.finished)}
        if not isinstance(stream_id, str) or not _STREAM_ID.match(stream_id):
            return None
        row = self.api.db.one("SELECT * FROM api_requests WHERE stream_id=?", (stream_id,))
        if row is None:
            return None
        code = row["error"] or ""
        err = {"code": code, "message": _STORED_ERROR_TEXT.get(code, "The reply could not be written.")} \
            if code else None
        return {"stream_id": row["stream_id"], "chat_id": row["chat_id"], "action": row["action"],
                "status": row["status"], "position": 0, "user_message_id": row["user_message_id"],
                "reply_message_id": row["reply_message_id"], "error": err, "last_event_id": None,
                "created": iso_time(row["created"]), "finished": iso_time(row["finished"])}

    def check(self, stream_id):
        """ApiError 404 stream_not_found / 410 stream_expired unless the stream's events can be read."""
        with self._cond:
            self._expire_locked()
            if stream_id in self._items:
                return
        if isinstance(stream_id, str) and _STREAM_ID.match(stream_id) and \
                self.api.db.one("SELECT 1 FROM api_requests WHERE stream_id=?", (stream_id,)) is not None:
            raise ApiError(410, "stream_expired", "This stream finished too long ago to replay. Load the messages "
                                                  "instead.")
        raise ApiError(404, "stream_not_found", "There is no such stream.")

    def events_since(self, stream_id, after, timeout):
        """(events: list[StreamEvent] with id > after, finished: bool). Blocks up to timeout seconds while there is
        nothing new and the stream is not finished. finished is True when no event will follow the returned ones.
        Raises ApiError 404 stream_not_found / 410 stream_expired."""
        self.check(stream_id)
        deadline = time.monotonic() + max(0.0, float(timeout))
        after = int(after or 0)
        with self._cond:
            while True:
                item = self._items.get(stream_id)
                if item is None:                      # expired while we waited
                    break
                evs = [e for e in item.events if e.id > after]
                done = item.status in FINAL
                if evs or done:
                    return evs, done
                left = deadline - time.monotonic()
                if left <= 0:
                    return [], False
                self._cond.wait(left)
        self.check(stream_id)
        return [], True

    def stop_stream(self, stream_id):
        """Queued: removed (done status cancelled). Running: sess.request_stop() (lines so far are kept; done status
        stopped). Finished: nothing. Returns the status after the call. ApiError 404 stream_not_found."""
        was_queued = False
        with self._cond:
            item = self._items.get(stream_id)
            if item is not None and item.status == "queued":
                self._queue.remove(stream_id)
                self._end_locked(item, "cancelled")
                self._announce_positions_locked()
                was_queued = True
            elif item is not None and item.status == "running":
                item.stop_requested = True
                self._cond.notify_all()           # wakes the worker if it is waiting for the model to load
        if item is None:
            info = self.info(stream_id)
            if info is None:
                raise ApiError(404, "stream_not_found", "There is no such stream.")
            return info["status"]
        if was_queued:
            self._save_row(item)
            return item.status
        # running: re-apply the stop until the reply ends (Session._begin_turn clears an early stop)
        deadline = time.monotonic() + self.STOP_WAIT_S
        while True:
            with self._cond:
                if item.status in FINAL:
                    return item.status
                sess = item.sess
            if sess is not None:
                try:
                    sess.request_stop()
                except Exception:
                    pass
            left = deadline - time.monotonic()
            if left <= 0:
                with self._cond:
                    return item.status
            with self._cond:
                if item.status not in FINAL:
                    self._cond.wait(min(0.1, left))

    def active_for_chat(self, chat_id):
        """{"stream_id", "status", "position"} of this chat's queued or running reply, or None."""
        with self._cond:
            item = self._chat_active_locked(int(chat_id))
            if item is None:
                return None
            return {"stream_id": item.stream_id, "status": item.status, "position": item.position}

    def queue_info(self):
        """{"running": stream_id | None, "running_chat_id": int | None, "waiting": int}"""
        with self._cond:
            item = self._items.get(self._running) if self._running else None
            return {"running": item.stream_id if item else None, "running_chat_id": item.chat_id if item else None,
                    "waiting": len(self._queue)}

    def queue_streams(self):
        """{"running": Stream | None, "waiting": [Stream]} (API.md Stream objects) for GET /v1/queue."""
        with self._cond:
            item = self._items.get(self._running) if self._running else None
            return {"running": item.submitted().to_json() if item else None,
                    "waiting": [self._items[s].submitted().to_json() for s in self._queue]}

    def busy(self):
        """True while a reply is running or waiting."""
        with self._cond:
            return self._running is not None or bool(self._queue)

    # ------------------------------------------------------------------ internals (call with _cond held)
    def _chat_active_locked(self, chat_id):
        if self._running:
            item = self._items.get(self._running)
            if item is not None and item.chat_id == chat_id:
                return item
        for sid in self._queue:
            item = self._items[sid]
            if item.chat_id == chat_id:
                return item
        return None

    def _emit_locked(self, item, name, data):
        seq = item.events[-1].id + 1 if item.events else 1
        item.events.append(StreamEvent(seq, name, {"stream_id": item.stream_id, **data}))
        self._cond.notify_all()

    def _emit(self, item, name, data):
        with self._cond:
            self._emit_locked(item, name, data)

    def _announce_positions_locked(self):
        for i, sid in enumerate(self._queue, start=1):
            item = self._items[sid]
            if item.position != i:
                item.position = i
                self._emit_locked(item, "queued", {"position": i})

    def _end_locked(self, item, status, error=None, result=None):
        item.status = status
        item.position = 0
        item.error = error
        item.finished = time.time()
        if self._running == item.stream_id:       # free the chat before the phone hears "done" (it may send again)
            self._running = None
        self._emit_locked(item, "done", {"status": status, "user_message_id": item.user_message_id,
                                         "reply_message_id": item.reply_message_id, "lines": item.lines,
                                         "error": error, "result": result, "status_line": item.status_line})

    def _expire_locked(self):
        if self.keep_seconds < 0:
            return
        cutoff = time.time() - self.keep_seconds
        for sid in [s for s, it in self._items.items()
                    if it.status in FINAL and it.finished is not None and it.finished < cutoff]:
            del self._items[sid]

    def _save_row(self, item):
        """Write the item's final state to api_requests (error: the code only, never a message)."""
        code = (item.error or {}).get("code", "") if item.error else ""
        try:
            with self.api.db.transaction() as c:
                c.execute("UPDATE api_requests SET status=?, user_message_id=?, reply_message_id=?, error=?, "
                          "finished=? WHERE stream_id=?",
                          (item.status, item.user_message_id, item.reply_message_id, code, item.finished,
                           item.stream_id))
        except Exception as e:                       # e.g. the chat (and its rows) was deleted meanwhile
            self.api.log.error("STREAM", "save", e)

    def _set_row_status(self, item, status):
        try:
            with self.api.db.transaction() as c:
                c.execute("UPDATE api_requests SET status=? WHERE stream_id=?", (status, item.stream_id))
        except Exception as e:
            self.api.log.error("STREAM", "save", e)

    # ------------------------------------------------------------------ the worker
    def _loop(self):
        while True:
            with self._cond:
                while not self._queue and not self._stopping:
                    self._cond.wait(30)
                    self._expire_locked()
                if self._stopping:
                    return
                sid = self._queue.popleft()
                item = self._items[sid]
                item.status = "running"
                item.position = 0
                self._running = sid
                self._announce_positions_locked()
            try:
                self._process(item)
            except Exception as e:                   # never let one reply kill the worker
                self.api.log.error("STREAM", "worker", e)
                with self._cond:
                    if item.status not in FINAL:
                        self._end_locked(item, "failed", {"code": "internal_error",
                                                          "message": _STORED_ERROR_TEXT["internal_error"]})
                self._save_row(item)
            finally:
                with self._cond:
                    if self._running == item.stream_id:
                        self._running = None
                    item.sess = None
                    self._cond.notify_all()

    def _process(self, item):
        api = self.api
        t0 = time.monotonic()
        self._set_row_status(item, "running")
        sup = api.supervisor
        # 1-2: the model must be loaded
        try:
            st = sup.status() or {}
            loading = st.get("state") != "ready"
            if loading:
                self._emit(item, "loading", {"expected_seconds": st.get("last_load_s")})
            if self._wait_model(item, sup, float(api.api_cfg["model_load_timeout_seconds"]), loading,
                                st.get("last_load_s")) == "cancelled":
                with self._cond:
                    self._end_locked(item, "cancelled")
                self._save_row(item)
                self._log(item, t0)
                return
        except Exception as e:
            from .run import ModelUnavailable
            if isinstance(e, ModelUnavailable):
                err = {"code": "model_unavailable", "message": str(e) or _STORED_ERROR_TEXT["model_unavailable"]}
            else:
                api.log.error("STREAM", "supervisor", e)
                err = {"code": "model_unavailable", "message": _STORED_ERROR_TEXT["model_unavailable"]}
            self._complete(item, "failed", err, None, t0)
            return
        with self._cond:
            if item.stop_requested:                  # stopped while the model was loading: nothing was written
                self._end_locked(item, "cancelled")
                cancelled = True
            else:
                cancelled = False
        if cancelled:
            self._save_row(item)
            self._log(item, t0)
            return
        # 3-4
        try:
            api.sessions.cancel_prewarms(item.chat_id)
        except Exception as e:
            api.log.error("STREAM", "prewarm", e)
        sup.touch()
        self._emit(item, "started", {"chat_id": item.chat_id, "action": item.action})
        # 5-9
        status, err, result = "done", None, None
        try:
            with api.sessions.use(item.chat_id, wait=None) as sess:
                with self._cond:
                    item.sess = sess
                    stop_now = item.stop_requested
                if stop_now:
                    sess.request_stop()
                status, err = self._drive(item, sess)
                self._work_out_ids(item, sess)
                item.status_line = self._status_line(item, sess)
                if item.finish is not None:
                    try:
                        result = item.finish(sess, {"status": status, "user_message_id": item.user_message_id,
                                                    "reply_message_id": item.reply_message_id, "lines": item.lines})
                    except Exception as e:
                        api.log.error("STREAM", "finish", e)
                        result = None
        except Exception as e:                      # use() refused (chat gone, not playable) or a bug
            err = self._error(e)
            status = "failed"
        finally:
            with self._cond:
                item.sess = None
        self._complete(item, status, err, result, t0)

    def _wait_model(self, item, sup, timeout, loading_sent, expected):
        """sup.ensure_ready(timeout) on a helper thread, so that a stop does not have to wait for a model load.
        Returns "ready" or "cancelled" (stop asked for, or the server is stopping); raises what ensure_ready raised.
        A wait that turns out longer than LOADING_AFTER_S gets the 'loading' event if it was not sent."""
        box = {}

        def wait():
            try:
                sup.ensure_ready(timeout)
            except BaseException as e:       # handed to the worker
                box["error"] = e
            finally:
                with self._cond:
                    box["done"] = True
                    self._cond.notify_all()

        threading.Thread(target=wait, name="mimir-stream-model-wait", daemon=True).start()
        started = time.monotonic()
        with self._cond:
            while "done" not in box:
                if item.stop_requested or self._stopping:
                    return "cancelled"
                if not loading_sent and time.monotonic() - started >= self.LOADING_AFTER_S:
                    loading_sent = True
                    self._emit_locked(item, "loading", {"expected_seconds": expected})
                self._cond.wait(0.1)
        if "error" in box:
            raise box["error"]
        return "ready"

    def _drive(self, item, sess):
        """Run the generator to its end. Returns (status, error)."""
        store = self.api.store
        leaf_before = store.chat(item.chat_id)["active_message_id"]
        last_error, user_stop, err = None, False, None
        gen = None
        try:
            gen = item.run(sess)
            for ev in gen:
                if ev.kind == "line":
                    mid = self._reply_id(item, leaf_before)
                    if mid is not None:
                        item.reply_message_id = mid
                    block = ev.block.to_dict() if hasattr(ev.block, "to_dict") else dict(ev.block or {})
                    with self._cond:
                        self._emit_locked(item, "line", {"index": item.lines, "message_id": mid, "block": block})
                        item.lines += 1
                elif ev.kind == "error":
                    last_error = ev.text or ""
                    self._emit(item, "notice", {"message": last_error})
                elif ev.kind == "done":
                    if (ev.stats or {}).get("user_stop"):
                        user_stop = True
                # "noop" and the done stats are never forwarded (stats can hold rejected line text)
                if item.stop_requested:
                    sess.request_stop()
        except Exception as e:
            err = self._error(e)
        finally:
            if gen is not None and hasattr(gen, "close"):
                try:
                    gen.close()
                except Exception as e:
                    self.api.log.error("STREAM", "close", e)
        if err is not None:
            return "failed", err
        if item.stop_requested or user_stop:
            return "stopped", None
        if last_error is not None and item.lines == 0:
            return "failed", {"code": "generation_failed", "message": last_error}
        return "done", None

    def _reply_id(self, item, leaf_before):
        """The reply this stream is writing: the active leaf when it is a model message that is new in this stream,
        still being written, or being continued. None for a side-note answer (saved off the branch at the end)."""
        store = self.api.store
        ch = store.chat(item.chat_id)
        leaf = ch["active_message_id"] if ch else None
        if leaf is None:
            return None
        m = store.message(leaf)
        if m is None or m["role"] != "model":
            return None
        if leaf != leaf_before or m["status"] == "pending" or item.action == "continue":
            return leaf
        return None

    def _work_out_ids(self, item, sess):
        """reply_message_id: the reply this stream wrote (from its line events), if it still exists; its parent is
        user_message_id when that is a player message. No reply: user_message_id is the active leaf when that is a
        player message (e.g. stopped before the first line: the message stays, unanswered)."""
        store = self.api.store
        if item.reply_message_id is not None:
            r = store.message(item.reply_message_id)
            if r is None or r["deleted_at"] is not None:
                item.reply_message_id = None
            else:
                p = store.message(r["parent_id"]) if r["parent_id"] is not None else None
                item.user_message_id = p["id"] if p is not None and p["role"] == "user" else None
                return
        ch = store.chat(item.chat_id)
        leaf = ch["active_message_id"] if ch else None
        m = store.message(leaf) if leaf is not None else None
        if m is not None and m["role"] == "user":
            item.user_message_id = leaf

    def _status_line(self, item, sess):
        """The written reply's status line: the scene before it (state up to its parent), as the CLI prints it before
        a reply. None when there is no reply; "" when the story has no status fields or anything goes wrong."""
        if item.reply_message_id is None:
            return None
        try:
            from ..memory import panel as panel_mod
            store = self.api.store
            r = store.message(item.reply_message_id)
            parent = r["parent_id"] if r is not None else None
            active = {m["id"] for m in store.path(item.chat_id, parent)} if parent is not None else set()
            text = panel_mod.status_line(sess.story, store.state(item.chat_id, active=active))
            return text if isinstance(text, str) else ""
        except Exception:                                # a status line never fails a reply
            return ""

    def _error(self, e):
        from ..engine.llm import LLMError
        if isinstance(e, (LLMError, ConnectionError, http.client.HTTPException)):
            # the model server went away in the middle (normally the engine reports this itself): not a bug
            return {"code": "model_unavailable", "message": "Mimir lost contact with the model. Try again in a "
                                                            "moment."}
        err = error_from_exception(e)
        if not isinstance(e, ApiError) and err.status >= 500:
            self.api.log.error("STREAM", "run", e)
        return {"code": err.code, "message": err.message}

    def _complete(self, item, status, err, result, t0):
        with self._cond:
            self._end_locked(item, status, err, result)
        self._save_row(item)
        try:
            self.api.supervisor.touch()
        except Exception:
            pass
        self._log(item, t0)

    def _log(self, item, t0):
        code = (item.error or {}).get("code", "-") if item.error else "-"
        self.api.log.write(f"STREAM {item.stream_id} chat={item.chat_id} {item.action} {item.status} "
                           f"lines={item.lines} error={code} {(time.monotonic() - t0) * 1000:.0f}ms")


# ---------------------------------------------------------------------------------------------------- endpoints
def _stream_id(req):
    sid = req.params["stream_id"]
    if not _STREAM_ID.match(sid):
        raise ApiError(404, "stream_not_found", "There is no such stream.")
    return sid


def register(router, api):
    """GET /v1/streams/{stream_id}, GET /v1/streams/{stream_id}/events (SSE), POST /v1/streams/{stream_id}/stop,
    GET /v1/queue."""

    def get_stream(req):
        info = req.api.streams.info(_stream_id(req))
        if info is None:
            raise ApiError(404, "stream_not_found", "There is no such stream.")
        return json_response({"stream": info})

    def events(req):
        mgr = req.api.streams
        sid = _stream_id(req)
        after = req.last_event_id()
        mgr.check(sid)                               # 404 / 410 as a normal JSON error, before the stream starts
        ping = max(0.05, mgr.ping_seconds)

        def run(w):
            w.retry(3000)
            last = after
            while True:
                try:
                    evs, finished = mgr.events_since(sid, last, ping)
                except ApiError:
                    return                           # expired while reading: end the stream
                for e in evs:
                    w.event(e.event, e.data, id=e.id)
                    last = e.id
                if finished:
                    return
                if not evs:
                    w.comment("ping")

        return SSEResponse(run)

    def stop(req):
        mgr = req.api.streams
        sid = _stream_id(req)
        mgr.stop_stream(sid)
        info = mgr.info(sid)
        if info is None:
            raise ApiError(404, "stream_not_found", "There is no such stream.")
        return json_response({"stream": info})

    def queue(req):
        return json_response(req.api.streams.queue_streams())

    router.get("/v1/streams/{stream_id}", get_stream)
    router.get("/v1/streams/{stream_id}/events", events)
    router.post("/v1/streams/{stream_id}/stop", stop)
    router.get("/v1/queue", queue)
