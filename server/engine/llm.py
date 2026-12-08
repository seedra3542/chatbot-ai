"""llama-server client and launcher. Mimir never runs inference itself; llama-server does.

Access to llama-server (Phase 5 review):
- llama-server listens on 127.0.0.1 only, and it is started with an API key (--api-key-file). The key is a random
  token in [server] api_key_file (default .llama-server.key in the project folder, next to .env; .gitignore keeps it
  out of git). It is made the first time Mimir starts llama-server. Every request Mimir sends carries it as
  "Authorization: Bearer <key>", so a web page or another program on this PC cannot use the model or the chat slot.
- CORS is limited to same-origin requests (--cors-origins localhost, no credentials), /slots is off (--no-slots) and
  /metrics is off (llama-server's default; the live measurement script turns it on with llama-server's own
  LLAMA_ARG_ENDPOINT_METRICS environment variable, and it still needs the key).
- start() never uses a server it cannot prove is Mimir's: if something already answers on the port, it must refuse a
  wrong key and accept Mimir's key (a llama-server started by Mimir with the same key file, e.g. by the command-line
  chat). Anything else raises PortTaken, and nothing is sent to it.
"""
import http.client
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from .config import ROOT

KEY_MIN_CHARS = 32
DEFAULT_KEY_FILE = ".llama-server.key"


class LLMError(Exception):
    """fatal=True: the server refused the request itself (HTTP 4xx), so retrying cannot help."""

    def __init__(self, message, fatal=False):
        super().__init__(message)
        self.fatal = fatal


class PortTaken(LLMError):
    """Something that is not a llama-server Mimir started answers on [server] host:port. Mimir sends it nothing."""

    def __init__(self, message):
        super().__init__(message, fatal=True)


def _http_error(e):
    if isinstance(e, urllib.error.HTTPError):
        try:
            msg = json.loads(e.read()).get("error", {}).get("message", str(e))
        except Exception:
            msg = str(e)
        return LLMError(f"llama-server refused the request ({e.code}): {msg}", fatal=400 <= e.code < 500)
    return LLMError(f"llama-server request failed: {e}")


def _lost(e):
    """A connection that broke while talking to llama-server (it crashed or was stopped): a non-fatal LLMError, so the
    engine reports "lost contact with the model" and the job runner waits and retries."""
    return LLMError(f"lost the connection to llama-server ({type(e).__name__})")


def read_key(path):
    """The key in a key file, or None when the file is missing or holds no usable key."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f.read().splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    return line if len(line) >= KEY_MIN_CHARS else None
    except OSError:
        return None
    return None


def ensure_key(path):
    """Read the key file, or create it with a new random key. Returns the key."""
    key = read_key(path)
    if key:
        return key
    key = secrets.token_urlsafe(32)
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(key + "\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return key


class LlamaServer:
    def __init__(self, cfg):
        s = cfg["server"]
        self.cfg = cfg
        self.base = f"http://{s['host']}:{s['port']}"
        kf = s.get("api_key_file") or DEFAULT_KEY_FILE
        self.key_file = kf if os.path.isabs(kf) else os.path.join(ROOT, kf)
        self.proc = None
        self._key = None

    # ------------------------------------------------------------------ the API key
    def key(self, create=False):
        """Mimir's llama-server key (read once from the key file; create=True makes the file if needed)."""
        if self._key is None:
            self._key = ensure_key(self.key_file) if create else read_key(self.key_file)
        return self._key

    def _headers(self, extra=None):
        h = {"Content-Type": "application/json", **(extra or {})}
        k = self.key()
        if k:
            h["Authorization"] = f"Bearer {k}"
        return h

    # ------------------------------------------------------------------ lifecycle
    def args(self, model=None):
        s = self.cfg["server"]
        model = model or s["model"]
        return [os.path.join(ROOT, s["exe"]), "-m", os.path.join(ROOT, model),
                "--host", s["host"], "--port", str(s["port"]),
                "-np", str(s["slots"]), "-c", str(s["slots"] * s["ctx_per_slot"]), "--no-kv-unified",
                "-ngl", "all", "--fit", "off", "-fa", "on",
                "--load-mode", "none", "--no-mmproj",
                "--reasoning", "off", "--reasoning-budget", "0",
                "--cache-ram", str(s["cache_ram_mib"]), "-cms", str(s["checkpoint_min_step"]),
                "--no-webui", "--api-key-file", self.key_file,
                "--cors-origins", "localhost", "--no-cors-credentials", "--no-slots"]

    def healthy(self):
        try:
            with urllib.request.urlopen(self.base + "/health", timeout=2) as r:
                return json.loads(r.read()).get("status") == "ok"
        except Exception:
            return False

    def _probe(self, key):
        """HTTP status of a cheap request that needs the key (POST /tokenize), or None when nothing answers."""
        req = urllib.request.Request(self.base + "/tokenize", data=b'{"content": ""}',
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                r.read()
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except (OSError, http.client.HTTPException, ValueError):
            return None

    def _port_open(self):
        """True when something accepts connections on [server] host:port (one connect; a free port is refused)."""
        s = self.cfg["server"]
        try:
            with socket.create_connection((s["host"], int(s["port"])), timeout=2):
                return True
        except OSError:
            return False

    def owned(self):
        """True when the server on the port is a llama-server started with Mimir's key: it refuses a wrong key and
        accepts the right one. A server without a key (or with another key) is not Mimir's."""
        key = self.key()
        if not key:
            return False
        if self._probe("not-" + secrets.token_hex(16)) != 401:
            return False
        return self._probe(key) == 200

    def start(self, log_path=None, model=None, timeout=120):
        """Start llama-server. Returns True when this process started it, False when a llama-server started with
        Mimir's key already answers on the port (it is used as it is). Raises PortTaken when anything else answers
        there, and LLMError when the server exits or never becomes ready."""
        self.key(create=True)
        if self._port_open():
            if self.owned():
                return False
            raise PortTaken(f"Another program is already using {self.base} and it is not a llama-server Mimir "
                            "started. Close it (or change [server] port in config.toml) and start Mimir again.")
        log = open(log_path or os.devnull, "w", encoding="utf-8")
        self.proc = subprocess.Popen(self.args(model), stdout=log, stderr=subprocess.STDOUT,
                                     creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.proc.poll() is not None:
                raise LLMError(f"llama-server exited with code {self.proc.returncode}")
            if self.healthy():
                return True
            time.sleep(0.5)
        self.stop()
        raise LLMError("llama-server did not become ready")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    # ------------------------------------------------------------------ requests
    def _post(self, path, body, timeout=120):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.URLError as e:
            raise _http_error(e) from e
        except (OSError, http.client.HTTPException, ValueError) as e:     # cut off mid-answer, or a broken answer
            raise _lost(e) from e

    def tokenize(self, text, special=True):
        """Token ids for text. special=True parses control tokens like <|turn>."""
        return self._post("/tokenize", {"content": text, "add_special": False, "parse_special": special})["tokens"]

    def count(self, text):
        return len(self.tokenize(text))

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        """Yield (text_piece, final_dict_or_None). Closing the generator closes the HTTP connection,
        which makes llama-server cancel the task."""
        body = {"prompt": prompt, "stream": True, "n_predict": n_predict, "cache_prompt": True,
                "id_slot": slot, "seed": seed, **sampling}
        if grammar:
            body["grammar"] = grammar
        if json_schema is not None:
            body["json_schema"] = json_schema
        if stop:
            body["stop"] = stop
        req = urllib.request.Request(self.base + "/completion", data=json.dumps(body).encode(),
                                     headers=self._headers())
        try:
            resp = urllib.request.urlopen(req, timeout=600)
        except urllib.error.URLError as e:
            raise _http_error(e) from e
        except (OSError, http.client.HTTPException) as e:   # e.g. RemoteDisconnected: urllib does not wrap it
            raise _lost(e) from e
        if on_open:
            on_open(resp)      # lets another thread close the connection at once (background job cancel)
        try:
            while True:
                # errors while reading the body (llama-server crashed or was stopped mid-reply) become a non-fatal
                # LLMError; GeneratorExit (the caller closed the stream) is not caught here
                try:
                    raw = resp.readline()
                except (OSError, http.client.HTTPException) as e:
                    raise _lost(e) from e
                if not raw:
                    return
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    data = json.loads(line[5:].strip())
                except ValueError as e:
                    raise _lost(e) from e
                if data.get("stop"):
                    yield data.get("content", ""), data
                    return
                yield data.get("content", ""), None
        finally:
            resp.close()
