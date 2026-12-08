"""Core endpoints (API.md, "Status" and "Test page"). Owner: CORE.

  GET /v1/ping     no auth. {"ok": true}. Nothing else (no version, no state).
  GET /v1/status   {"state": "loading" | "ready" | "busy" | "error", "api_version": 1, "error": str | None,
                    "uptime_s": float, "model": {"state", "model", "since", "restarts", "last_load_s"},
                    "queue": api.streams.queue_info()}
                   loading = supervisor state starting; error = supervisor state error or stopped; busy = a reply
                   is running; ready otherwise (also when the model is unloaded after idling: "model.state" says
                   "unloaded" or "unloading" and the next reply reloads it).
                   Never includes the content level or the 18+ flag.
  GET /test, GET /test/   no auth. server/api/static/test.html (the TEMPORARY test page, owned by OPS), only when
                   [api] test_page is true (else 404). Headers: Content-Type text/html; charset=utf-8,
                   Cache-Control no-store, Content-Security-Policy "default-src 'self'; script-src 'unsafe-inline'
                   'self'; style-src 'unsafe-inline' 'self'; img-src 'self' data:; connect-src 'self';
                   frame-ancestors 'none'; base-uri 'none'; form-action 'none'".
"""
import os
import time

from .http import ApiError, Response, iso_time, json_response

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
TEST_PAGE = os.path.join(STATIC_DIR, "test.html")
TEST_PAGE_CSP = ("default-src 'self'; script-src 'unsafe-inline' 'self'; style-src 'unsafe-inline' 'self'; "
                 "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                 "form-action 'none'")

# plain messages for supervisor states without an error text of their own
_STATE_MESSAGES = {
    "error": "The model could not be started. Check the PC.",
    "stopped": "The model is not running. Start Mimir again on the PC.",
}


def status_body(api):
    """The GET /v1/status answer (also usable without HTTP)."""
    sup = api.supervisor.status() or {}
    sup_state = sup.get("state") or "error"
    queue = api.streams.queue_info()
    error = None
    if sup_state == "starting":
        state = "loading"
    elif sup_state in ("error", "stopped"):
        state = "error"
        error = str(sup.get("error") or _STATE_MESSAGES[sup_state])
    elif queue.get("running") is not None:
        state = "busy"
    else:
        state = "ready"                                  # ready, unloading or unloaded (the next reply reloads it)
    last_load = sup.get("last_load_s")
    model = {
        "state": sup_state,
        "model": sup.get("model") or "",
        "since": iso_time(sup.get("since")),
        "restarts": int(sup.get("restarts") or 0),
        "last_load_s": round(float(last_load), 1) if last_load is not None else None,
    }
    return {"state": state, "api_version": _api_version(), "error": error,
            "uptime_s": round(time.time() - api.started_at, 1), "model": model,
            "queue": {"running": queue.get("running"), "running_chat_id": queue.get("running_chat_id"),
                      "waiting": int(queue.get("waiting") or 0)}}


def _api_version():
    from .app import API_VERSION
    return API_VERSION


def register(router, api):
    def ping(req):
        return json_response({"ok": True})

    def status(req):
        return json_response(status_body(req.api))

    def test_page(req):
        if not req.api.api_cfg.get("test_page", True):
            raise ApiError(404, "not_found", "There is no such endpoint.")
        try:
            with open(TEST_PAGE, "rb") as f:          # read each time, so a changed page needs no restart
                body = f.read()
        except OSError:
            raise ApiError(404, "not_found", "The test page is missing on the PC.") from None
        return Response(200, body, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
                                    "Content-Security-Policy": TEST_PAGE_CSP})

    router.get("/v1/ping", ping, auth="none")
    router.get("/v1/status", status)
    router.get("/test", test_page, auth="none")
    router.get("/test/", test_page, auth="none")
