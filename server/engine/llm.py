"""llama-server client and launcher. Mimir never runs inference itself; llama-server does."""
import json
import os
import subprocess
import time
import urllib.error
import urllib.request

from .config import ROOT


class LLMError(Exception):
    """fatal=True: the server refused the request itself (HTTP 4xx), so retrying cannot help."""

    def __init__(self, message, fatal=False):
        super().__init__(message)
        self.fatal = fatal


def _http_error(e):
    if isinstance(e, urllib.error.HTTPError):
        try:
            msg = json.loads(e.read()).get("error", {}).get("message", str(e))
        except Exception:
            msg = str(e)
        return LLMError(f"llama-server refused the request ({e.code}): {msg}", fatal=400 <= e.code < 500)
    return LLMError(f"llama-server request failed: {e}")


class LlamaServer:
    def __init__(self, cfg):
        s = cfg["server"]
        self.cfg = cfg
        self.base = f"http://{s['host']}:{s['port']}"
        self.proc = None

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
                "--metrics", "--no-webui"]

    def healthy(self):
        try:
            with urllib.request.urlopen(self.base + "/health", timeout=2) as r:
                return json.loads(r.read()).get("status") == "ok"
        except Exception:
            return False

    def start(self, log_path=None, model=None, timeout=120):
        """Start llama-server unless one is already answering on the port."""
        if self.healthy():
            return False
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
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.URLError as e:
            raise _http_error(e) from e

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
                                     headers={"Content-Type": "application/json"})
        try:
            resp = urllib.request.urlopen(req, timeout=600)
        except urllib.error.URLError as e:
            raise _http_error(e) from e
        if on_open:
            on_open(resp)      # lets another thread close the connection at once (background job cancel)
        try:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = json.loads(line[5:].strip())
                if data.get("stop"):
                    yield data.get("content", ""), data
                    return
                yield data.get("content", ""), None
        finally:
            resp.close()
