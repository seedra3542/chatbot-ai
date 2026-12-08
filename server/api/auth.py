"""Access token for the Mimir API (API.md, "Auth"). Owner: CORE.

- The token lives in the project's .env file as MIMIR_API_TOKEN=<token> ([api] token_file in config.toml; tests use a
  temporary file). .env is in .gitignore and is never committed.
- It is 43 URL-safe characters from secrets.token_urlsafe(32) (256 random bits).
- Changing it: python -m server.api.admin token --rotate (on this PC only). The running server notices the file
  changed (its modification time) on the next request, so the old token stops working at once.
- Every API request except GET /v1/ping and GET /test needs "Authorization: Bearer <token>". The check uses
  hmac.compare_digest.
- Pictures can also be fetched with a signed URL (<img src> cannot send a header): ?exp=<unix time>&sig=<hex>, where
  sig = HMAC-SHA256(key=token, msg="<path>|<exp>"). Rotating the token invalidates every signed URL.
- The token is never written to a log, never sent back by the API, and never put in a URL.
- More than MAX_FAILED_AUTH wrong tokens within a minute: requests with a wrong token get 429 too_many_attempts
  until the minute has passed (FailedAuthLimiter). The right token and a valid signed picture link always get
  through (checked first, in constant time), so a program sending wrong tokens cannot lock the phone out. A missing
  header and an expired picture link do not count (a page of old picture links must not lock the phone out).
- Signed picture links are stable: exp is rounded up to a whole multiple of the link lifetime (plus one more), so the
  same picture has the same URL for at least the lifetime and the phone's image cache works. A link lives between
  one and two lifetimes.
"""
import hashlib
import hmac
import os
import secrets
import tempfile
import threading
import time

from .http import ApiError

ENV_KEY = "MIMIR_API_TOKEN"
MIN_TOKEN_CHARS = 32
MAX_FAILED_AUTH = 20          # wrong tokens allowed per FAILED_AUTH_WINDOW seconds
FAILED_AUTH_WINDOW = 60.0


def new_token():
    return secrets.token_urlsafe(32)


def _read_env(path):
    """(lines, token or None). Lines keep everything else in the file as it is."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return [], None
    token = None
    for line in lines:
        k, sep, v = line.partition("=")
        if sep and k.strip() == ENV_KEY:
            token = v.strip().strip('"').strip("'")
    return lines, token


def write_token(path, token):
    """Put MIMIR_API_TOKEN=<token> in the env file (atomic; other lines are kept)."""
    lines, _ = _read_env(path)
    out, done = [], False
    for line in lines:
        k, sep, _v = line.partition("=")
        if sep and k.strip() == ENV_KEY:
            if not done:
                out.append(f"{ENV_KEY}={token}")
                done = True
            continue
        out.append(line)
    if not done:
        out.append(f"{ENV_KEY}={token}")
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out) + "\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return token


class TokenStore:
    """Reads the token from the env file, again whenever the file changes. ensure() creates one if there is none."""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        self._lock = threading.Lock()
        self._mtime = None
        self._token = None

    def ensure(self):
        """Make sure a token exists. Returns True if a new one was created (the caller tells the person where it
        is; it is never printed into a log file)."""
        with self._lock:
            _lines, tok = _read_env(self.path)
            if tok and len(tok) >= MIN_TOKEN_CHARS:
                return False
            write_token(self.path, new_token())
            self._mtime = None
            return True

    def rotate(self):
        with self._lock:
            tok = write_token(self.path, new_token())
            self._mtime = None
            return tok

    def value(self):
        """The current token, or None when the file has no usable token (then every request is refused)."""
        with self._lock:
            try:
                st = os.stat(self.path)
                # the file is replaced on every write (new file id), so a rotation is seen even within one mtime tick
                m = (st.st_mtime_ns, st.st_ino, st.st_size)
            except FileNotFoundError:
                self._mtime, self._token = None, None
                return None
            if m != self._mtime:
                _lines, tok = _read_env(self.path)
                self._token = tok if tok and len(tok) >= MIN_TOKEN_CHARS else None
                self._mtime = m
            return self._token

    # ------------------------------------------------ checks
    def check_bearer(self, header_value):
        tok = self.value()
        if not tok:
            raise ApiError(503, "no_token", "The PC has no access token yet. Run: python -m server.api.admin token "
                                            "--rotate")
        scheme, _, given = (header_value or "").partition(" ")
        if scheme.lower() != "bearer" or not given:
            raise ApiError(401, "unauthorized", "Send the access token as: Authorization: Bearer <token>.",
                           headers={"WWW-Authenticate": 'Bearer realm="mimir"'})
        if not hmac.compare_digest(given.strip().encode(), tok.encode()):
            raise ApiError(401, "unauthorized", "The access token is wrong or was changed on the PC.",
                           headers={"WWW-Authenticate": 'Bearer realm="mimir", error="invalid_token"'})

    def sign(self, path, ttl_seconds, now=None):
        """'exp=<unix>&sig=<hex>' for a picture path like /v1/pictures/character/chr_x/img_x.png (no query).
        exp is the end of the next whole lifetime bucket, so the URL stays the same for at least ttl_seconds and is
        valid for at least ttl_seconds (at most twice that)."""
        tok = self.value() or ""
        t = now or time.time()
        ttl = int(ttl_seconds)
        exp = (int(t) // ttl + 2) * ttl if ttl >= 1 else int(t + ttl_seconds)   # ttl <= 0: already expired (tests)
        sig = hmac.new(tok.encode(), f"{path}|{exp}".encode(), hashlib.sha256).hexdigest()
        return f"exp={exp}&sig={sig}"

    def check_signature(self, path, exp, sig, now=None):
        """True when sig is a valid, unexpired signature of path."""
        tok = self.value()
        if not tok or not exp or not sig:
            return False
        try:
            e = int(exp)
        except ValueError:
            return False
        if e < (now or time.time()):
            return False
        want = hmac.new(tok.encode(), f"{path}|{e}".encode(), hashlib.sha256).hexdigest()
        # bytes, not str: compare_digest raises TypeError for a str with non-ASCII characters (a decoded %C3%A9)
        return hmac.compare_digest(want.encode("ascii"), str(sig).encode("utf-8", "replace"))


class FailedAuthLimiter:
    """Counts wrong tokens for the whole server (behind Tailscale Serve every request comes from 127.0.0.1, so a
    per-address count would mean nothing). Over the limit, requests with a wrong token are refused with 429 until the
    oldest failure is a window old; check_request lets the right token and valid picture links through first, so the
    limit never locks out the phone. The token has 256 random bits, so this is about noise, not guessing."""

    def __init__(self, limit=MAX_FAILED_AUTH, window=FAILED_AUTH_WINDOW, clock=time.monotonic):
        self.limit = int(limit)
        self.window = float(window)
        self.clock = clock
        self._lock = threading.Lock()
        self._fails = []

    def _trim(self, now):
        cut = now - self.window
        while self._fails and self._fails[0] <= cut:
            self._fails.pop(0)

    def check(self):
        """ApiError 429 too_many_attempts while over the limit."""
        with self._lock:
            now = self.clock()
            self._trim(now)
            if len(self._fails) >= self.limit:
                wait = max(1, int(self._fails[0] + self.window - now + 0.999))
                raise ApiError(429, "too_many_attempts", "Too many wrong tokens. Wait a minute and try again.",
                               {"retry_after_s": wait}, headers={"Retry-After": str(wait)})

    def failed(self):
        with self._lock:
            now = self.clock()
            self._trim(now)
            self._fails.append(now)
            del self._fails[:-self.limit]


def check_request(req, mode):
    """Called by the dispatcher before the handler. mode: token | none | token_or_signature.
    The right token or a valid signature is checked FIRST and always gets through; only a failed check meets the
    limiter (429 while it is over its limit), so wrong tokens from anywhere cannot lock out the phone."""
    if mode == "none":
        return
    store = req.api.token
    limiter = getattr(req.api, "auth_limiter", None)
    if mode == "token_or_signature" and req.headers.get("Authorization") is None:
        if store.check_signature(req.path, req.arg("exp"), req.arg("sig")):
            return
        if limiter is not None:
            limiter.check()
        raise ApiError(401, "unauthorized", "The picture link has expired or is not valid. Fetch the item again.")
    header = req.headers.get("Authorization")
    try:
        store.check_bearer(header)
    except ApiError as e:
        if limiter is not None and e.status == 401:
            limiter.check()                  # over the limit: 429 instead of another 401
            if header:
                limiter.failed()
        raise
