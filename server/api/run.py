"""Run the Mimir server: llama-server supervision and the API (API.md, "Running it"). Owner: OPS.

    .venv/Scripts/python -m server.api.run            start (llama-server + API on 127.0.0.1:[api] port)
    .venv/Scripts/python -m server.api.run --fallback use the smaller fallback model
    .venv/Scripts/python -m server.api.run stop       ask a running server to stop cleanly

One-click versions: scripts/start_mimir.bat and scripts/stop_mimir.bat (scripts/README.md).

main() does, in this order: load config; refuse a non-loopback [api] host; take the one-instance lock
(userdata/run/mimir.lock, held for the whole run, released by Windows if the process dies) and check the port is free;
make sure a token exists (auth.TokenStore.ensure(); if a new one was made, print where it is, never the token itself
and never into a log); build_app(cfg, userdata, supervisor=sup) with a ModelSupervisor; api.core.purge_trash();
api.core.maybe_backup(); sup.start() (non-blocking: the API answers /v1/status "loading" while the model loads);
make_server(api).serve_forever() until stopped; then api.close() (which makes the exit backup,
api.core.maybe_backup(label="exit"), after the reply worker stopped and before the database closes), sup.stop().

Stopping: Ctrl+C in the server window, or `python -m server.api.run stop`, which writes userdata/run/stop.request.
The server checks for that file twice a second and shuts down cleanly. If it has not stopped after --wait seconds
(30), the stop command ends the process tree with taskkill /T /F (that also ends llama-server). There is no shutdown
endpoint in the HTTP API.

Background jobs (memory extraction) start only after the model is ready the first time, so they do not spend their
attempts while llama-server is still loading.

Running the command-line chat (server.chat_cli) and this server on the same userdata at the same time is not
supported: both would write the same chats.
"""
import argparse
import collections
import os
import socket
import subprocess
import sys
import threading
import time

RUN_DIR = "run"                 # under userdata
PORT_TAKEN = ("Another program is using the model's port on this PC, so Mimir did not start the model. Close that "
              "program (or change [server] port in config.toml) and start Mimir again.")
LOCK_FILE = "mimir.lock"
PID_FILE = "mimir.pid"
STOP_FILE = "stop.request"


class ModelUnavailable(Exception):
    """The model could not be made ready. str(e) is plain English, safe to show on the phone."""


class ModelSupervisor:
    """Starts and watches llama-server (server/engine/llm.LlamaServer) for the API.

    States (status()["state"]):
      starting  llama-server is loading the model
      ready     answering /health
      unloading being stopped after [api] idle_unload_minutes without work (a reply waits, then reloads it)
      unloaded  stopped on purpose after [api] idle_unload_minutes without work; the next reply reloads it
      error     could not start, or crashed more than [api] max_restarts_per_hour times in an hour
      stopped   not started yet, or stop() was called

    has_work(): True while a reply is queued or running, or background jobs are pending or running. The supervisor
    never unloads while it is True, and reloads an unloaded model when it becomes True (pending extraction jobs).

    Rules:
    - A load that fails, or a llama-server that exits by itself, counts as a crash. With restart_on_crash it is
      restarted, at most max_restarts_per_hour times in any hour; one more crash gives state "error", which stays
      until Mimir is restarted (ensure_ready then raises ModelUnavailable at once).
    - If a llama-server started with Mimir's key was already answering on the port (start() returned False, e.g. one
      left running by the command-line chat), it is watched instead: 3 failed checks in a row (it no longer answers,
      or no longer proves it holds Mimir's key) count as a crash, and the restart starts a server this process owns.
      Anything else on the port (llm.PortTaken) gives state "error" at once: no prompt is ever sent to it.
    - ensure_ready() never trusts a stale "ready": when the llama-server process it started has already exited (the
      watch thread has not noticed yet) or it is being unloaded, it waits for the restart or reload instead.
    - Error texts are fixed plain sentences (never llama-server output), so they are safe for /v1/status.

    Extra keyword arguments (not in the API contract, for tests): poll_seconds (watch loop period), retry_delay
    (pause before a crash restart), on_ready (called once, without the lock, the first time the model is ready),
    log (a callable taking one line of facts; never text from a chat).
    """

    HEALTH_FAILS = 3

    def __init__(self, cfg, llm, *, log_path, has_work, idle_unload_minutes=0.0, restart_on_crash=True,
                 max_restarts_per_hour=5, load_timeout=300.0, model=None, clock=time.monotonic,
                 poll_seconds=1.0, retry_delay=2.0, on_ready=None, log=None):
        self.cfg = cfg
        self.llm = llm
        self.log_path = log_path
        self.has_work = has_work
        self.idle_unload_minutes = float(idle_unload_minutes or 0)
        self.restart_on_crash = bool(restart_on_crash)
        self.max_restarts_per_hour = int(max_restarts_per_hour)
        self.load_timeout = float(load_timeout)
        self.model = model
        self.clock = clock
        self.poll_seconds = float(poll_seconds)
        self.retry_delay = float(retry_delay)
        self.on_ready = on_ready
        self._log = log or (lambda line: None)

        self._cond = threading.Condition()
        self._state = "stopped"
        self._error = None
        self._since = time.time()
        self._restarts = 0
        self._restart_times = collections.deque()
        self._last_load_s = None
        self._last_used = clock()
        self._want_load = False          # ensure_ready asked for a reload of an unloaded model
        self._stopping = False
        self._thread = None
        self._health_fails = 0
        self._ready_once = False

    # ------------------------------------------------------------------ public
    def start(self):
        """Start llama-server in the background and the watch thread. Returns at once."""
        with self._cond:
            if self._thread is not None:
                return
            self._stopping = False
            self._set_state("starting")
            self._thread = threading.Thread(target=self._watch, name="mimir-model-supervisor", daemon=True)
            self._thread.start()

    def stop(self):
        """Stop the watch thread and the llama-server this process started."""
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
            thread = self._thread
        self._stop_llm()                 # also ends a load in progress: llm.start() sees the process exit
        if thread is not None and thread is not threading.current_thread():
            thread.join(30)
        self._stop_llm()
        with self._cond:
            self._thread = None
            self._set_state("stopped")
            self._cond.notify_all()

    def status(self):
        with self._cond:
            return {"state": self._state, "error": self._error, "model": self._model_name(), "since": self._since,
                    "restarts": self._restarts, "last_load_s": self._last_load_s}

    def ensure_ready(self, timeout=None):
        """Block until the model answers (loading or reloading it if needed). Raises ModelUnavailable."""
        wait = self.load_timeout + 60.0 if timeout is None else float(timeout)
        deadline = time.monotonic() + wait
        with self._cond:
            while True:
                if self._state == "ready":
                    if self._proc_alive_locked():
                        self._last_used = self.clock()
                        return
                    self._cond.notify_all()      # wake the watch thread: it restarts the dead process
                if self._stopping or self._state == "stopped":
                    raise ModelUnavailable("The model is not running. Start Mimir again on the PC.")
                if self._state == "error":
                    raise ModelUnavailable(self._error or "The model could not be started. Check the PC.")
                if self._state == "unloaded":
                    self._want_load = True
                    self._cond.notify_all()
                left = deadline - time.monotonic()
                if left <= 0:
                    raise ModelUnavailable("The model took too long to load. Try again in a moment.")
                self._cond.wait(min(left, 0.5))

    def touch(self):
        """The model was just used: restart the idle timer."""
        with self._cond:
            self._last_used = self.clock()

    # ------------------------------------------------------------------ internals
    def _proc_alive_locked(self):
        """False when the llama-server process this supervisor started has exited (a crash the watch thread has not
        seen yet). A server this process did not start (no proc) is watched by the watch thread only."""
        proc = getattr(self.llm, "proc", None)
        if proc is None:
            return True
        try:
            return proc.poll() is None
        except Exception:
            return False

    def _model_name(self):
        m = self.model or (self.cfg.get("server") or {}).get("model") or ""
        return os.path.basename(m)

    def _set_state(self, state, error=None):
        """Call with the lock held."""
        if state != self._state or error != self._error:
            self._state = state
            self._error = error
            self._since = time.time()
            self._cond.notify_all()

    def _stop_llm(self):
        try:
            self.llm.stop()
        except Exception as e:           # a process that is already gone, or a race with the watch thread
            self._log(f"llama-server stop: {type(e).__name__}")

    def _safe_has_work(self):
        try:
            return bool(self.has_work())
        except Exception as e:           # e.g. the database is busy: assume there is work (never unload by mistake)
            self._log(f"has_work check failed: {type(e).__name__}")
            return True

    def _sleep(self, seconds):
        """Wait up to seconds, waking early on stop() or ensure_ready(). Returns False when stopping."""
        with self._cond:
            if not self._stopping:
                self._cond.wait(seconds)
            return not self._stopping

    def _rotate_log(self):
        """Keep the previous llama-server log (llm.start() overwrites the file), so a crash can be looked at."""
        if not self.log_path:
            return
        try:
            if os.path.exists(self.log_path):
                os.replace(self.log_path, self.log_path + ".prev")
        except OSError:
            pass

    def _load(self):
        """Start llama-server and wait until it answers. True when ready. Called on the watch thread only."""
        with self._cond:
            if self._stopping:
                return False
            self._set_state("starting")
            self._health_fails = 0
        self._rotate_log()
        t0 = self.clock()
        try:
            self.llm.start(log_path=self.log_path, model=self.model, timeout=self.load_timeout)
        except Exception as e:           # LLMError (exited, never ready) or e.g. a missing file
            with self._cond:
                if self._stopping:
                    return False
                if type(e).__name__ == "PortTaken":   # never retried: nothing is sent to another program
                    self._set_state("error", PORT_TAKEN)
            self._log(f"model load failed after {self.clock() - t0:.1f}s: {type(e).__name__}")
            return False
        took = self.clock() - t0
        with self._cond:
            stopping = self._stopping
            if not stopping:
                self._last_load_s = round(took, 2)
                self._last_used = self.clock()
                self._want_load = False
                self._set_state("ready")
                first = not self._ready_once
                self._ready_once = True
        if stopping:
            self._stop_llm()
            return False
        self._log(f"model ready in {took:.1f}s ({self._model_name()})")
        if first and self.on_ready is not None:
            try:
                self.on_ready()
            except Exception as e:
                self._log(f"on_ready failed: {type(e).__name__}")
        return True

    def _crashed(self, reason):
        """Count a crash and decide: True = restart now, False = gave up (state error). Watch thread only."""
        self._stop_llm()                 # clean up the dead process handle
        now = self.clock()
        with self._cond:
            while self._restart_times and now - self._restart_times[0] > 3600:
                self._restart_times.popleft()
            if not self.restart_on_crash:
                self._set_state("error", "The model stopped by itself. Restart Mimir on the PC.")
                self._log(f"llama-server {reason}; restart_on_crash is off")
                return False
            if len(self._restart_times) >= self.max_restarts_per_hour:
                self._set_state("error", "The model keeps stopping by itself. Restart Mimir on the PC and check "
                                         "logs/llama-server.log.")
                self._log(f"llama-server {reason}; {len(self._restart_times)} restarts in the last hour, giving up")
                return False
            self._restart_times.append(now)
            self._restarts += 1
            self._set_state("starting")
            self._log(f"llama-server {reason}; restart {self._restarts}")
        return True

    def _process_gone(self):
        """True when the llama-server we rely on is no longer running."""
        proc = getattr(self.llm, "proc", None)
        if proc is not None:
            return proc.poll() is not None
        # not our process (a llama-server with Mimir's key was already answering on the port): it must still answer
        # and still hold Mimir's key, or it counts as gone
        owned = getattr(self.llm, "owned", None)
        if (owned() if owned is not None else self.llm.healthy()):
            self._health_fails = 0
            return False
        self._health_fails += 1
        return self._health_fails >= self.HEALTH_FAILS

    def _watch(self):
        try:
            if not self._load():
                self._after_failed_load("could not start")
            while True:
                with self._cond:
                    if self._stopping:
                        return
                    state = self._state
                    want = self._want_load
                if state == "ready":
                    if self._process_gone():
                        if self._crashed("stopped by itself") and self._sleep(self.retry_delay):
                            if not self._load():
                                self._after_failed_load("could not restart")
                        continue
                    if self._idle_expired():
                        self._unload()
                        continue
                elif state == "unloaded":
                    if want or self._safe_has_work():
                        self._log("reloading the model")
                        if not self._load():
                            self._after_failed_load("could not reload")
                        continue
                elif state == "error":
                    pass                 # sticky until Mimir is restarted
                if not self._sleep(self.poll_seconds):
                    return
        except Exception as e:           # never leave the API thinking the model is fine when the watcher died
            self._log(f"supervisor error: {type(e).__name__}")
            with self._cond:
                if not self._stopping:
                    self._set_state("error", "The model watcher stopped. Restart Mimir on the PC.")

    def _after_failed_load(self, reason):
        """A failed load counts as a crash: retry while allowed, else state error."""
        while True:
            with self._cond:
                if self._stopping or self._state == "error":
                    return
            if not self._crashed(reason):
                return
            if not self._sleep(self.retry_delay):
                return
            if self._load():
                return

    def _idle_expired(self):
        if self.idle_unload_minutes <= 0:
            return False
        with self._cond:
            idle = self.clock() - self._last_used
        if idle < self.idle_unload_minutes * 60:
            return False
        return not self._safe_has_work()

    def _unload(self):
        # "unloading" first, under the lock: from now on ensure_ready() waits (and then reloads) instead of handing
        # out a llama-server that is being stopped
        with self._cond:
            if self._stopping or self._state != "ready":
                return
            self._set_state("unloading")
        if self._safe_has_work():        # a reply arrived between the idle check and now: keep the model
            with self._cond:
                if self._state == "unloading":
                    self._set_state("ready")
                    self._last_used = self.clock()
            return
        self._log(f"unloading the model after {self.idle_unload_minutes:g} idle minutes")
        self._stop_llm()
        with self._cond:
            if not self._stopping:
                self._set_state("unloaded")


# ---------------------------------------------------------------------- one instance, stop requests
def run_dir(userdata):
    d = os.path.join(userdata, RUN_DIR)
    os.makedirs(d, exist_ok=True)
    return d


class InstanceLock:
    """An exclusive lock on userdata/run/mimir.lock for as long as the server runs. The operating system releases it
    when the process ends, even after a crash, so a stale PID file never blocks a new start."""

    def __init__(self, userdata):
        self.dir = run_dir(userdata)
        self.path = os.path.join(self.dir, LOCK_FILE)
        self.pid_path = os.path.join(self.dir, PID_FILE)
        self._f = None

    def acquire(self):
        """True when this process now holds the lock; False when another server holds it."""
        f = open(self.path, "a+b")
        try:
            _lock_file(f)
        except OSError:
            f.close()
            return False
        self._f = f
        with open(self.pid_path, "w", encoding="utf-8") as p:
            p.write(str(os.getpid()))
        return True

    def release(self):
        if self._f is None:
            return
        try:
            os.remove(self.pid_path)
        except OSError:
            pass
        try:
            _unlock_file(self._f)
        except OSError:
            pass
        self._f.close()
        self._f = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()


def _lock_file(f):
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(f):
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def server_running(userdata):
    """True when a server holds the instance lock for this userdata."""
    lock = InstanceLock(userdata)
    # probe without touching the PID file: open and try the lock directly
    try:
        f = open(lock.path, "a+b")
    except OSError:
        return False
    try:
        _lock_file(f)
    except OSError:
        f.close()
        return True
    try:
        _unlock_file(f)
    except OSError:
        pass
    f.close()
    return False


def read_pid(userdata):
    try:
        with open(os.path.join(run_dir(userdata), PID_FILE), encoding="utf-8") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def port_in_use(host, port):
    """True when something already listens on host:port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        return s.connect_ex((host, int(port))) == 0
    except OSError:
        return False
    finally:
        s.close()


class StopWatcher:
    """Polls for userdata/run/stop.request and calls on_stop() once when it appears (then deletes it)."""

    def __init__(self, userdata, on_stop, poll_seconds=0.5):
        self.path = os.path.join(run_dir(userdata), STOP_FILE)
        self.on_stop = on_stop
        self.poll_seconds = poll_seconds
        self._done = threading.Event()
        self._thread = None

    def clear(self):
        try:
            os.remove(self.path)
        except OSError:
            pass

    def start(self):
        self.clear()                     # a request left over from an earlier run must not stop this one
        self._thread = threading.Thread(target=self._loop, name="mimir-stop-watch", daemon=True)
        self._thread.start()

    def _loop(self):
        while not self._done.wait(self.poll_seconds):
            if os.path.exists(self.path):
                self.clear()
                self._done.set()
                self.on_stop()
                return

    def close(self):
        self._done.set()


def _taskkill(pid):
    """End a process and everything it started (llama-server too). Windows only."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False)
    else:
        import signal
        os.kill(int(pid), signal.SIGTERM)


def request_stop(userdata, wait=30.0, out=None, kill=_taskkill, poll=0.25):
    """Ask the running server to stop. Returns an exit code: 0 stopped (or was not running), 1 could not stop."""
    out = out or sys.stdout
    if not server_running(userdata):
        out.write("Mimir is not running.\n")
        return 0
    pid = read_pid(userdata)
    with open(os.path.join(run_dir(userdata), STOP_FILE), "w", encoding="utf-8") as f:
        f.write("stop\n")
    out.write("Asked Mimir to stop. Waiting...\n")
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not server_running(userdata):
            out.write("Mimir stopped.\n")
            return 0
        time.sleep(poll)
    if pid is None:
        out.write("Mimir did not stop and its process id is unknown. Close its window instead.\n")
        return 1
    out.write(f"Mimir did not stop within {wait:g} seconds. Ending process {pid} and llama-server.\n")
    try:
        kill(pid)
    except Exception as e:
        out.write(f"Could not end the process ({type(e).__name__}).\n")
        return 1
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not server_running(userdata):
            out.write("Mimir stopped.\n")
            try:
                os.remove(os.path.join(run_dir(userdata), STOP_FILE))
            except OSError:
                pass
            return 0
        time.sleep(poll)
    out.write("Mimir is still running. Close its window or restart the PC.\n")
    return 1


# ---------------------------------------------------------------------- the server
def check_host(api_cfg):
    from .app import LOCAL_HOSTS
    host = str(api_cfg.get("host") or "")
    if host not in LOCAL_HOSTS:
        raise SystemExit(f"[api] host must be 127.0.0.1 (it is {host!r}). Mimir only listens on this PC; Tailscale "
                         "Serve makes it reachable from the phone. Fix config.toml and start again.")
    return host


def check_llama_host(cfg):
    """llama-server must listen on this PC only too ([server] host)."""
    from .app import LOCAL_HOSTS
    host = str((cfg.get("server") or {}).get("host") or "")
    if host not in LOCAL_HOSTS:
        raise SystemExit(f"[server] host must be 127.0.0.1 (it is {host!r}). llama-server only listens on this PC. "
                         "Fix config.toml and start again.")
    return host


def preflight(cfg, model):
    """Plain-English problems that stop a start before anything is loaded ([] when fine)."""
    from ..engine.config import ROOT
    problems = []
    exe = os.path.join(ROOT, cfg["server"]["exe"])
    if not os.path.exists(exe):
        problems.append(f"llama-server was not found at {exe}. See README.md (setup).")
    m = os.path.join(ROOT, model or cfg["server"]["model"])
    if not os.path.exists(m):
        problems.append(f"The model file was not found at {m}. See README.md (setup).")
    return problems


def serve(cfg, userdata, *, model=None, llm=None, token_file=None, port=None, out=None, started=None,
          stop_poll=0.5, supervisor_kwargs=None):
    """Run the server until stopped (stop.request, Ctrl+C or the server shutting down). Returns an exit code.
    started: an optional threading.Event set when the HTTP server is listening (tests). Tests pass a fake llm,
    a temporary userdata, a temporary token_file and port 0."""
    from . import app as app_mod
    from .auth import TokenStore
    from ..engine.config import ROOT
    from ..engine.llm import LlamaServer

    out = out or sys.stdout
    api_cfg = {**app_mod.API_DEFAULTS, **(cfg.get("api") or {})}
    host = check_host(api_cfg)
    check_llama_host(cfg)
    port = api_cfg["port"] if port is None else port
    userdata = os.path.abspath(userdata)
    os.makedirs(os.path.join(userdata, "logs"), exist_ok=True)

    lock = InstanceLock(userdata)
    if not lock.acquire():
        pid = read_pid(userdata)
        out.write(f"Mimir is already running{f' (process {pid})' if pid else ''}. Stop it first with "
                  "scripts/stop_mimir.bat or: .venv/Scripts/python -m server.api.run stop\n")
        return 2
    try:
        if port and port_in_use(host, port):
            out.write(f"Port {port} on {host} is already in use by another program. Close it, or change [api] port "
                      "in config.toml.\n")
            return 2

        tf = token_file or api_cfg["token_file"]
        tf = tf if os.path.isabs(tf) else os.path.join(ROOT, tf)
        if TokenStore(tf).ensure():
            out.write(f"A new access token was created in {tf}.\n"
                      "Show it with: .venv/Scripts/python -m server.api.admin token --show\n")

        llm = llm or LlamaServer(cfg)
        holder = {}

        def has_work():
            api = holder.get("api")
            if api is None:
                return False
            if api.streams is not None and api.streams.busy():
                return True
            if api.runner is None:       # extraction off (or not started yet): old job rows are not work
                return False
            return bool(api.store.jobs(status="pending") or api.store.jobs(status="running"))

        def start_jobs():
            api = holder.get("api")
            if api is not None and not api._closed and cfg.get("memory", {}).get("extract", False):
                api.core.start_jobs()
                api.runner = api.core.runner

        log_lines = []

        def sup_log(line):
            api = holder.get("api")
            if api is not None:
                api.log.write("model: " + line)
            else:
                log_lines.append(line)

        sup = ModelSupervisor(
            cfg, llm, log_path=os.path.join(userdata, "logs", "llama-server.log"), has_work=has_work,
            idle_unload_minutes=float(api_cfg["idle_unload_minutes"]),
            restart_on_crash=bool(api_cfg["restart_on_crash"]),
            max_restarts_per_hour=int(api_cfg["max_restarts_per_hour"]),
            load_timeout=float(api_cfg["model_load_timeout_seconds"]), model=model,
            on_ready=start_jobs, log=sup_log, **(supervisor_kwargs or {}))

        api = app_mod.build_app(cfg, userdata, llm=llm, supervisor=sup, token_file=tf, start_jobs=False,
                                create_token=False)
        holder["api"] = api
        for line in log_lines:
            api.log.write("model: " + line)
        server = None
        watcher = None
        try:
            api.core.purge_trash()
            api.core.maybe_backup()
            sup.start()
            try:
                server = app_mod.make_server(api, host=host, port=port)
            except OSError:              # taken between the check above and now
                out.write(f"Port {port} on {host} is already in use by another program. Close it, or change "
                          "[api] port in config.toml.\n")
                return 2
            watcher = StopWatcher(userdata, server.shutdown, poll_seconds=stop_poll)
            watcher.start()
            bound = server.server_address[1]
            api.log.write(f"server started on {host}:{bound}")
            out.write(f"Mimir is running on http://{host}:{bound}/ (test page: /test). The model is loading.\n"
                      "Stop it with Ctrl+C here, or scripts/stop_mimir.bat.\n")
            out.flush()
            if started is not None:
                started.port = bound
                started.api = api
                started.set()
            try:
                server.serve_forever(poll_interval=0.25)
            except KeyboardInterrupt:
                out.write("Stopping Mimir...\n")
        finally:
            if watcher is not None:
                watcher.close()
            if server is not None:
                server.server_close()
            def exit_backup():           # needs the database, so close() runs it before the database closes
                try:
                    api.core.maybe_backup(label="exit")
                except Exception as e:
                    out.write(f"The exit backup failed ({type(e).__name__}).\n")

            api.close(before_db_close=exit_backup)
            sup.stop()
            api.log.write("server stopped")
            out.write("Mimir stopped.\n")
        return 0
    finally:
        lock.release()


def main(argv=None, out=None):
    from ..engine.config import ROOT, load_config

    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog="python -m server.api.run",
                                 description="Run the Mimir server (llama-server and the API on 127.0.0.1).")
    ap.add_argument("command", nargs="?", choices=("start", "stop"), default="start",
                    help="start (default) or stop a running server")
    ap.add_argument("--fallback", action="store_true", help="use the smaller fallback model")
    ap.add_argument("--userdata", default=os.path.join(ROOT, "userdata"))
    ap.add_argument("--wait", type=float, default=30.0, help="stop: seconds to wait before ending the process")
    a = ap.parse_args(argv)

    if a.command == "stop":
        return request_stop(a.userdata, wait=a.wait, out=out)

    from .app import API_DEFAULTS
    cfg = load_config()
    check_host({**API_DEFAULTS, **(cfg.get("api") or {})})
    model = cfg["server"]["fallback_model"] if a.fallback else None
    problems = preflight(cfg, model)
    if problems:
        for p in problems:
            out.write(p + "\n")
        return 1
    return serve(cfg, a.userdata, model=model, out=out)


if __name__ == "__main__":
    raise SystemExit(main())
