"""Phase 5 API: chats, messages, message actions, scene, settings, notes and memories (routes_chats.py). Owner: CHATS.

Real HTTP requests to a server on a free 127.0.0.1 port, a temporary copy of the fixture userdata and fake models
(no llama-server, no GPU).

Most tests swap api.streams for FakeStreams: a small stand-in that follows the stream.py contract (submit / info /
active_for_chat / stop_stream / busy) and runs each reply right away (or on a thread, for the busy tests), so these
tests check the chat endpoints on their own. IntegrationTests use the real StreamManager and SSE; they skip
themselves while stream.py is not built yet.
"""
import hashlib
import json
import os
import re
import sys
import threading
import time
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from api_helpers import (ApiHarness, FakeLLM, EOS, PERSONA, STORY_CHARACTER, STORY_MINOR, STORY_STORY,  # noqa: E402
                         J, S, G)
from server.api import stream as stream_mod  # noqa: E402
from server.api.http import ApiError, error_from_exception  # noqa: E402
from server.engine.models import migrate_story  # noqa: E402
from server.library import settings as account  # noqa: E402

FORBIDDEN_KEYS = {"adult_confirmed", "adult_confirmed_at", "level", "content_level"}


def cmid():
    return uuid.uuid4().hex


# ---------------------------------------------------------------------------------------------------- fake streams
class FakeStreams:
    """Follows the StreamManager contract closely enough for the chat endpoints. background=False runs the reply in
    submit() (so the request returns after it is saved); background=True runs it on a thread (wait() joins it)."""

    def __init__(self, api, background=False):
        self.api = api
        self.background = background
        self.rows = {}          # (chat_id, cmid) -> (hash, stream_id)
        self.streams = {}       # stream_id -> dict
        self.lock = threading.Lock()
        self.threads = {}

    def start(self):
        pass

    def stop(self, timeout=10.0):
        for t in list(self.threads.values()):
            t.join(timeout)

    def submit(self, chat_id, action, client_message_id, run, *, request, finish=None):
        if not re.match(stream_mod.CLIENT_ID_RE, client_message_id or ""):
            raise ApiError(400, "invalid_field", "bad client_message_id", {"field": "client_message_id"})
        digest = hashlib.sha256(json.dumps({"a": action, "r": request}, sort_keys=True).encode()).hexdigest()
        with self.lock:
            old = self.rows.get((chat_id, client_message_id))
            if old is not None:
                if old[0] != digest:
                    raise ApiError(409, "client_message_id_reused", "reused")
                st = self.streams[old[1]]
                return stream_mod.Submitted(old[1], chat_id, st["action"], st["status"], 0, duplicate=True)
            if self.active_for_chat(chat_id):
                raise ApiError(409, "chat_busy", "busy", {"chat_id": chat_id})
            sid = "s_" + uuid.uuid4().hex[:16]
            self.rows[(chat_id, client_message_id)] = (digest, sid)
            self.streams[sid] = {"stream_id": sid, "chat_id": chat_id, "action": action, "status": "queued",
                                 "position": 1, "events": [], "result": None, "error": None, "stop": False,
                                 "user_message_id": None, "reply_message_id": None, "request": request}
        if self.background:
            t = threading.Thread(target=self._work, args=(sid, run, finish), daemon=True)
            self.threads[sid] = t
            t.start()
        else:
            self._work(sid, run, finish)
        return stream_mod.Submitted(sid, chat_id, action, "queued", 1)

    def _work(self, sid, run, finish):
        st = self.streams[sid]
        st["status"], st["position"] = "running", 0
        try:
            with self.api.sessions.use(st["chat_id"], wait=None) as sess:
                st["sess"] = sess
                if st["stop"]:
                    sess.request_stop()
                stopped = False
                try:
                    for ev in run(sess):
                        if ev.kind == "line":
                            st["events"].append(("line", ev.block.to_dict()))
                        elif ev.kind == "error":
                            st["events"].append(("notice", ev.text))
                        elif ev.kind == "done" and (ev.stats or {}).get("user_stop"):
                            stopped = True
                        if st["stop"]:
                            sess.request_stop()
                except Exception as e:
                    err = error_from_exception(e)
                    st["status"], st["error"] = "failed", {"code": err.code, "message": err.message}
                    return
                leaf = self.api.store.chat(st["chat_id"])["active_message_id"]
                m = self.api.store.message(leaf) if leaf else None
                if m and m["role"] == "model":
                    st["reply_message_id"] = m["id"]
                    p = self.api.store.message(m["parent_id"]) if m["parent_id"] else None
                    st["user_message_id"] = p["id"] if p and p["role"] == "user" else None
                elif m and m["role"] == "user":
                    st["user_message_id"] = m["id"]
                info = {"status": "stopped" if stopped or st["stop"] else "done",
                        "user_message_id": st["user_message_id"], "reply_message_id": st["reply_message_id"],
                        "lines": sum(1 for e in st["events"] if e[0] == "line")}
                if finish is not None:
                    st["result"] = finish(sess, info)
                st["status"] = info["status"]
        finally:
            if st["status"] in ("queued", "running"):
                st["status"] = "failed"

    def wait(self, sid, timeout=10):
        t = self.threads.get(sid)
        if t is not None:
            t.join(timeout)
        return self.streams[sid]

    def info(self, stream_id):
        st = self.streams.get(stream_id)
        if st is None:
            return None
        return {k: st[k] for k in ("stream_id", "chat_id", "action", "status", "position", "user_message_id",
                                   "reply_message_id", "error")} | {"last_event_id": len(st["events"]),
                                                                     "created": None, "finished": None}

    def events_since(self, stream_id, after, timeout):
        raise ApiError(404, "stream_not_found", "There is no such stream.")

    def stop_stream(self, stream_id):
        st = self.streams.get(stream_id)
        if st is None:
            raise ApiError(404, "stream_not_found", "There is no such stream.")
        st["stop"] = True
        if st.get("sess") is not None and st["status"] == "running":
            st["sess"].request_stop()            # from another thread, as Ctrl+C does in the CLI
        return st["status"]

    def active_for_chat(self, chat_id):
        for st in self.streams.values():
            if st["chat_id"] == chat_id and st["status"] in ("queued", "running"):
                return {"stream_id": st["stream_id"], "status": st["status"], "position": st["position"]}
        return None

    def queue_info(self):
        run_ = [s for s in self.streams.values() if s["status"] == "running"]
        return {"running": run_[0]["stream_id"] if run_ else None,
                "running_chat_id": run_[0]["chat_id"] if run_ else None,
                "waiting": sum(1 for s in self.streams.values() if s["status"] == "queued")}

    def busy(self):
        return any(s["status"] in ("queued", "running") for s in self.streams.values())


POOL = [
    'Jinyun: "Again. From the first stance, and keep your wrist firm this time."',
    '**Rain taps on the courtyard stones while the disciples shift their feet.**',
    'Jinyun: "Your feet are still too wide. Pull the back heel in by a hand."',
    '**A crow lands on the wall and watches the training with one black eye.**',
    'Jinyun: "We train until the bell rings twice. Nobody leaves before that."',
    '**The smell of wet pine drifts across the yard from the hills behind the hall.**',
    'Jinyun: "Breathe out when the blade falls, not before. Show me once more."',
    '**Somewhere in the kitchens a pot lid clatters onto the stone floor.**',
    'Jinyun: "Hm. Acceptable. Tomorrow we start an hour earlier than today."',
    '**The lantern by the gate gutters and steadies in the cold evening wind.**',
    'Jinyun: "Pick up the practice blade you dropped and wipe the mud off it."',
    '**Steam rises from the well bucket as the last light leaves the sky.**',
    'Jinyun: "Excuses do not block blades. Raise your guard before I strike."',
    '**Footsteps echo along the covered walkway toward the elders\' rooms.**',
    'Jinyun: "Sit. Drink some water. Then we go through the third form again."',
    '**Clouds slide across the moon and the yard turns silver, then grey.**',
]
NOTE_ANSWER = "(Noted. That applies from the next reply.)"


class ScriptLLM(FakeLLM):
    """Story replies: the scripted replies first, then the next unused line of POOL (each request writes one reply;
    the engine refuses short or repeated lines, so the lines are long and all different). A side-note-only message
    gets a one-line () answer."""

    def __init__(self, replies=()):
        super().__init__(replies)
        self.pool = list(POOL)

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        if json_schema is not None or slot == 1:
            yield from super().stream(prompt, slot=slot, n_predict=n_predict, sampling=sampling,
                                      json_schema=json_schema)
            return
        self.prompts.append(prompt)
        tail = prompt[-1500:]
        if "[The user sent only a side note" in tail or "[The user asks you, out of character" in tail:
            yield NOTE_ANSWER, EOS
            return
        if self.replies:
            yield self.replies.pop(0), EOS
            return
        yield (self.pool.pop(0) if self.pool else 'Jinyun: "That is all for today. Go and rest your arms."'), EOS


class GatedLLM(FakeLLM):
    """Chat replies wait on `gate` after their first line (like test_actions.KeyedLLM.gate)."""

    def __init__(self, replies=()):
        super().__init__(replies)
        self.gate = threading.Event()
        self.waiting = threading.Event()

    def stream(self, prompt, *, slot, n_predict, sampling, grammar=None, seed=-1, stop=None, json_schema=None,
               on_open=None):
        if json_schema is not None or slot == 1:
            yield from super().stream(prompt, slot=slot, n_predict=n_predict, sampling=sampling,
                                      json_schema=json_schema)
            return
        self.prompts.append(prompt)
        r = self.replies.pop(0) if self.replies else 'Jinyun: "Again."'
        lines = r.split("\n")
        yield lines[0] + "\n", None
        self.waiting.set()
        self.gate.wait(10)
        for ln in lines[1:]:
            yield ln + "\n", None
        yield "", EOS


def png_bytes(color=(120, 90, 60), size=(64, 80)):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def add_pictures(userdata, char_id, slots):
    """Write pictures straight into a character's folder and card (independent of the library builder's code).
    slots: {"avatar": name, "neutral": name, "happy": name, ...}. Returns the names."""
    folder = os.path.join(userdata, "characters", char_id)
    os.makedirs(os.path.join(folder, "images"), exist_ok=True)
    for name in slots.values():
        with open(os.path.join(folder, "images", name), "wb") as f:
            f.write(png_bytes())
    p = os.path.join(folder, "character.json")
    with open(p, encoding="utf-8") as f:
        d = json.load(f)
    imgs = {"avatar": slots.get("avatar", ""),
            "expressions": {k: v for k, v in slots.items() if k in ("neutral", "happy", "angry", "sad")}}
    d["images"] = imgs
    with open(p, "w", encoding="utf-8") as f:
        json.dump(d, f)
    return slots


def walk_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from walk_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_keys(v)


# ---------------------------------------------------------------------------------------------------- base
class Base(unittest.TestCase):
    replies = ()
    background = False
    llm = None

    def setUp(self):
        self.h = ApiHarness(start_worker=False, llm=self.make_llm())
        self.streams = FakeStreams(self.h.api, background=self.background)
        self.h.api.streams = self.streams

    def make_llm(self):
        return ScriptLLM(list(self.replies))

    def tearDown(self):
        self.h.close()

    # helpers
    def req(self, method, path, body=None, status=None, **kw):
        r = self.h.request(method, path, json_body=body, **kw)
        if status is not None:
            self.assertEqual(r.status, status, f"{method} {path} -> {r.status} {r.json or r.body[:300]!r}")
        return r

    def new_chat(self, story=STORY_STORY, **extra):
        r = self.req("POST", "/v1/chats", {"story_id": story, "persona_id": PERSONA, **extra}, 201)
        return r.json["chat"]["id"]

    def send(self, chat_id, text, status=202):
        r = self.req("POST", f"/v1/chats/{chat_id}/messages", {"text": text, "client_message_id": cmid()}, status)
        return r.json.get("stream") if r.json else None

    def messages(self, chat_id, **q):
        qs = "&".join(f"{k}={v}" for k, v in q.items())
        return self.req("GET", f"/v1/chats/{chat_id}/messages" + (f"?{qs}" if qs else ""), status=200).json

    def items(self, chat_id):
        return self.messages(chat_id, limit=100)["items"]

    def error_code(self, r):
        return (r.status, (r.json or {}).get("error", {}).get("code"))


# ---------------------------------------------------------------------------------------------------- history and chats
class ChatTests(Base):
    def test_create_get_list_rename_delete(self):
        c = cmid()
        r = self.req("POST", "/v1/chats", {"story_id": STORY_STORY, "persona_id": PERSONA, "title": "  My  run ",
                                           "client_message_id": c}, 201)
        chat = r.json["chat"]
        cid = chat["id"]
        self.assertEqual(chat["title"], "My run")
        self.assertEqual(chat["mode"], "story")
        self.assertTrue(chat["playable"])
        self.assertIsNone(chat["stream"])
        self.assertEqual([x["short_name"] for x in chat["characters"]], ["Jinyun", "Soha", "Gwak"])
        self.assertEqual(chat["persona"]["name"], "Hyun")
        self.assertEqual(chat["story"]["starting_scenarios"][0]["id"], "default")
        self.assertEqual(chat["settings"]["scenario_id"], "default")
        self.assertEqual(chat["last_message"]["role"], "model")          # the opening
        self.assertLessEqual(len(chat["last_message"]["preview"]), 120)
        self.assertNotIn("**", chat["last_message"]["preview"])
        self.assertFalse(chat["auto_progress"])
        # the same client_message_id again: the same chat, 200; a different body: 409
        r = self.req("POST", "/v1/chats", {"story_id": STORY_STORY, "persona_id": PERSONA, "title": "  My  run ",
                                           "client_message_id": c}, 200)
        self.assertEqual(r.json["chat"]["id"], cid)
        r = self.req("POST", "/v1/chats", {"story_id": STORY_CHARACTER, "persona_id": PERSONA,
                                           "client_message_id": c}, 409)
        self.assertEqual(r.json["error"]["code"], "client_message_id_reused")
        self.assertEqual(len(self.h.api.store.chats()), 1)
        # a second chat in character mode, filters
        cid2 = self.new_chat(STORY_CHARACTER)
        lst = self.req("GET", "/v1/chats", status=200).json
        self.assertEqual([x["id"] for x in lst["items"]], [cid2, cid])          # newest first
        self.assertIsNone(lst["next_cursor"])
        self.assertEqual([x["id"] for x in self.req("GET", "/v1/chats?mode=character", status=200).json["items"]],
                         [cid2])
        self.assertEqual([x["id"] for x in self.req("GET", f"/v1/chats?story_id={STORY_STORY}",
                                                    status=200).json["items"]], [cid])
        pg = self.req("GET", "/v1/chats?limit=1", status=200).json
        self.assertEqual(len(pg["items"]), 1)
        pg2 = self.req("GET", f"/v1/chats?limit=1&cursor={pg['next_cursor']}", status=200).json
        self.assertEqual(pg2["items"][0]["id"], cid)
        self.assertEqual(self.error_code(self.req("GET", "/v1/chats?mode=nope")), (400, "invalid_field"))
        # get, rename
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}", status=200).json["chat"]["id"], cid)
        r = self.req("PATCH", f"/v1/chats/{cid}", {"title": "Renamed"}, 200)
        self.assertEqual(r.json["chat"]["title"], "Renamed")
        self.assertEqual(self.error_code(self.req("PATCH", f"/v1/chats/{cid}", {"title": " "})),
                         (400, "invalid_field"))
        self.assertEqual(self.error_code(self.req("PATCH", f"/v1/chats/{cid}", {"title": "x" * 201})),
                         (400, "invalid_field"))
        self.assertEqual(self.error_code(self.req("PATCH", f"/v1/chats/{cid}", {"title": "a", "x": 1})),
                         (400, "unknown_field"))
        # delete needs confirm=true
        r = self.req("DELETE", f"/v1/chats/{cid}", status=409)
        self.assertEqual(r.json["error"]["code"], "needs_confirmation")
        self.assertTrue(r.json["error"]["details"]["message"])
        self.req("DELETE", f"/v1/chats/{cid}?confirm=true", status=204)
        self.assertEqual(self.error_code(self.req("GET", f"/v1/chats/{cid}")), (404, "chat_not_found"))
        self.assertIsNone(self.h.api.db.one("SELECT 1 FROM messages WHERE chat_id=?", (cid,)))
        self.assertIsNone(self.h.api.db.one("SELECT 1 FROM api_requests WHERE chat_id=?", (cid,)))
        # the dedupe row went with the chat: the same id now makes a new chat
        r = self.req("POST", "/v1/chats", {"story_id": STORY_STORY, "persona_id": PERSONA, "title": "  My  run ",
                                           "client_message_id": c}, 201)
        self.assertNotEqual(r.json["chat"]["id"], cid)

    def test_create_errors(self):
        self.assertEqual(self.error_code(self.req("POST", "/v1/chats", {"story_id": STORY_STORY})),
                         (400, "invalid_field"))                    # no persona and no default persona
        self.assertEqual(self.error_code(self.req("POST", "/v1/chats", {"story_id": "../x", "persona_id": PERSONA})),
                         (400, "invalid_field"))
        self.assertEqual(self.error_code(self.req("POST", "/v1/chats", {"story_id": "sty_nothere1",
                                                                        "persona_id": PERSONA}))[0], 404)
        self.assertEqual(self.error_code(self.req("POST", "/v1/chats", {"story_id": STORY_STORY, "persona_id": PERSONA,
                                                                        "scenario_id": "nope"})),
                         (400, "bad_request"))
        self.assertEqual(self.error_code(self.req("POST", "/v1/chats", {"story_id": STORY_STORY, "persona_id": PERSONA,
                                                                        "level": "explicit"})),
                         (400, "unknown_field"))
        self.assertEqual(self.error_code(self.req("POST", "/v1/chats", {"story_id": STORY_STORY, "persona_id": PERSONA,
                                                                        "client_message_id": "has space"})),
                         (400, "invalid_field"))
        self.assertEqual(self.h.api.store.chats(), [])
        # an archived story cannot start a chat
        p = os.path.join(self.h.userdata, "stories", STORY_STORY, "story.json")
        with open(p, encoding="utf-8") as f:
            d = migrate_story(json.load(f))           # the fixture is schema 1 (no archived field)
        d["archived"] = True
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f)
        self.assertEqual(self.error_code(self.req("POST", "/v1/chats", {"story_id": STORY_STORY,
                                                                        "persona_id": PERSONA})),
                         (409, "not_playable"))

    def test_default_persona_from_chat_defaults(self):
        self.req("PATCH", "/v1/settings", {"chat_defaults": {"persona_id": PERSONA}}, 200)
        r = self.req("POST", "/v1/chats", {"story_id": STORY_CHARACTER}, 201)
        self.assertEqual(r.json["chat"]["persona_id"], PERSONA)
        self.assertEqual(r.json["chat"]["mode"], "character")

    def test_unplayable_chat_is_listed_and_can_be_deleted(self):
        cid = self.new_chat()
        os.remove(os.path.join(self.h.userdata, "characters", S, "character.json"))
        lst = self.req("GET", "/v1/chats", status=200).json["items"]
        self.assertFalse(lst[0]["playable"])
        detail = self.req("GET", f"/v1/chats/{cid}", status=200).json["chat"]
        self.assertTrue(detail["settings"]["romance_locked"])           # a character that cannot be checked
        self.req("PATCH", f"/v1/chats/{cid}", {"title": "Broken"}, 200)
        self.req("DELETE", f"/v1/chats/{cid}?confirm=true", status=204)

    def test_export_and_import(self):
        cid = self.new_chat()
        self.send(cid, '*I bow* Teacher.')
        r = self.req("GET", f"/v1/chats/{cid}/export", status=200)
        self.assertIn("attachment", r.headers.get("Content-Disposition", ""))
        data = json.loads(r.body.decode("utf-8"))
        self.assertEqual(data["kind"], "mimir_chat")
        r = self.h.request("POST", "/v1/chats/import", body=r.body, headers={"Content-Type": "application/json"})
        self.assertEqual(r.status, 201, r.json)
        new = r.json["chat"]["id"]
        self.assertNotEqual(new, cid)
        self.assertEqual([m["text"] for m in self.items(new)], [m["text"] for m in self.items(cid)])
        bad = self.h.request("POST", "/v1/chats/import", body=b'{"kind": "other"}',
                             headers={"Content-Type": "application/json"})
        self.assertEqual(self.error_code(bad), (422, "import_rejected"))
        bad = self.h.request("POST", "/v1/chats/import", body=b'not json', headers={"Content-Type": "application/json"})
        self.assertEqual(self.error_code(bad), (400, "bad_json"))
        data["chat"]["story_id"] = "../../x"
        bad = self.h.request("POST", "/v1/chats/import", body=json.dumps(data).encode(),
                             headers={"Content-Type": "application/json"})
        self.assertEqual(self.error_code(bad), (422, "import_rejected"))
        bad = self.h.request("POST", "/v1/chats/import", body=b'{}', headers={"Content-Type": "text/plain"})
        self.assertEqual(self.error_code(bad), (415, "unsupported_media_type"))
        self.assertEqual(len(self.h.api.store.chats()), 2)


# ---------------------------------------------------------------------------------------------------- messages
class MessageTests(Base):

    def test_send_list_and_dedupe(self):
        cid = self.new_chat()
        c = cmid()
        r = self.req("POST", f"/v1/chats/{cid}/messages", {"text": "*I bow* Teacher.", "client_message_id": c}, 202)
        s = r.json["stream"]
        self.assertTrue(s["stream_id"].startswith("s_"))
        self.assertEqual(s["events_url"], f"/v1/streams/{s['stream_id']}/events")
        self.assertFalse(s["duplicate"])
        r = self.req("POST", f"/v1/chats/{cid}/messages", {"text": "*I bow* Teacher.", "client_message_id": c}, 200)
        self.assertTrue(r.json["stream"]["duplicate"])
        self.assertEqual(r.json["stream"]["stream_id"], s["stream_id"])
        self.assertEqual(self.error_code(self.req("POST", f"/v1/chats/{cid}/messages",
                                                  {"text": "other", "client_message_id": c})),
                         (409, "client_message_id_reused"))
        page = self.messages(cid)
        roles = [m["role"] for m in page["items"]]
        self.assertEqual(roles, ["user", "model", "user", "model"])
        self.assertTrue(page["items"][0]["flags"]["opening"])
        user, reply = page["items"][2], page["items"][3]
        self.assertEqual(user["text"], "*I bow* Teacher.")
        self.assertEqual(user["blocks"], [])
        self.assertIsNone(user["versions"])
        self.assertEqual(reply["text"], POOL[0])
        self.assertEqual(reply["blocks"][0]["type"], "speech")
        self.assertEqual(reply["blocks"][0]["character_id"], J)
        self.assertEqual(reply["versions"], {"index": 0, "count": 1})
        self.assertEqual(reply["status"], "complete")
        self.assertIsNone(reply["rating"])
        self.assertEqual(page["active_message_id"], reply["id"])
        self.assertIsNone(page["stream"])
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}/messages/{reply['id']}", status=200).json["message"],
                         reply)
        self.assertEqual(len(self.h.llm.prompts), 1)                         # the duplicate ran nothing

    def test_send_validation(self):
        cid = self.new_chat()
        for body, code in (({"text": "hi"}, "invalid_field"),
                           ({"text": "", "client_message_id": cmid()}, "invalid_field"),
                           ({"text": "   ", "client_message_id": cmid()}, "invalid_field"),
                           ({"text": "x" * 6001, "client_message_id": cmid()}, "invalid_field"),
                           ({"text": "hi", "client_message_id": "a b"}, "invalid_field"),
                           ({"text": "hi", "client_message_id": "x" * 65}, "invalid_field"),
                           ({"text": "hi", "client_message_id": cmid(), "role": "model"}, "unknown_field")):
            self.assertEqual(self.error_code(self.req("POST", f"/v1/chats/{cid}/messages", body)), (400, code), body)
        self.req("POST", f"/v1/chats/{cid}/messages", {"text": "x" * 6000, "client_message_id": cmid()}, 202)
        self.assertEqual(self.error_code(self.req("POST", "/v1/chats/999/messages",
                                                  {"text": "hi", "client_message_id": cmid()})),
                         (404, "chat_not_found"))
        other = self.new_chat(STORY_CHARACTER)
        mid = self.items(cid)[-1]["id"]
        self.assertEqual(self.req("GET", f"/v1/chats/{other}/messages/{mid}").status, 404)  # chats never leak

    def test_slash_commands(self):
        cid = self.new_chat()
        r = self.req("PUT", "/v1/settings/slash-commands/night", {"text": "(the next scene is at night)"}, 200)
        self.assertEqual(r.json["item"], {"name": "/night", "text": "(the next scene is at night)"})
        lst = self.req("GET", "/v1/settings/slash-commands", status=200).json
        self.assertEqual(lst["items"], [{"name": "/night", "text": "(the next scene is at night)"}])
        self.assertIn("/regen", lst["builtin"])
        self.send(cid, "/night *I wait*")
        user = [m for m in self.items(cid) if m["role"] == "user"][-1]
        self.assertEqual(user["text"], "(the next scene is at night) *I wait*")
        for text in ("/regen", "/nothere please", "/level"):
            r = self.req("POST", f"/v1/chats/{cid}/messages", {"text": text, "client_message_id": cmid()})
            self.assertEqual(self.error_code(r), (400, "unknown_command"), text)
        self.send(cid, "/ not a command")                    # "/ " is ordinary text
        self.assertEqual(self.error_code(self.req("PUT", "/v1/settings/slash-commands/regen", {"text": "x"})),
                         (400, "invalid_setting"))           # built-in names cannot be replaced
        self.assertEqual(self.error_code(self.req("PUT", "/v1/settings/slash-commands/Bad", {"text": "x"})),
                         (400, "invalid_field"))
        self.assertEqual(self.error_code(self.req("PUT", "/v1/settings/slash-commands/day", {"text": " "})),
                         (400, "invalid_setting"))
        self.req("DELETE", "/v1/settings/slash-commands/night", status=204)
        self.assertEqual(self.req("DELETE", "/v1/settings/slash-commands/night").status, 404)
        self.assertEqual(self.req("GET", "/v1/settings/slash-commands", status=200).json["items"], [])
        r = self.req("POST", f"/v1/chats/{cid}/messages", {"text": "/night", "client_message_id": cmid()})
        self.assertEqual(self.error_code(r), (400, "unknown_command"))

    def test_side_note_only_exchange_is_listed_after_its_message(self):
        cid = self.new_chat()
        self.send(cid, "*I bow* Teacher.")
        self.send(cid, "(keep Jinyun strict)")
        items = self.items(cid)
        roles = [m["role"] for m in items]
        self.assertEqual(roles, ["user", "model", "user", "model", "note_user", "note_reply"])
        self.assertEqual(items[4]["parent_id"], items[3]["id"])
        self.assertEqual(items[5]["parent_id"], items[4]["id"])
        self.assertEqual(items[5]["text"], NOTE_ANSWER)
        self.assertEqual(items[5]["blocks"][0]["type"], "note")
        self.assertIsNone(items[5]["versions"])
        self.assertEqual(self.messages(cid)["active_message_id"], items[3]["id"])    # the story did not move
        notes = self.req("GET", f"/v1/chats/{cid}/notes", status=200).json
        self.assertEqual([(n["number"], n["text"], n["origin"]) for n in notes["items"]],
                         [(1, "keep Jinyun strict", "message")])
        self.send(cid, "*I raise my sword*")
        roles = [m["role"] for m in self.items(cid)]
        self.assertEqual(roles, ["user", "model", "user", "model", "note_user", "note_reply", "user", "model"])
        # the exchange belongs to its branch: after a branch from the first reply it is not listed
        first_reply = self.items(cid)[1]["id"]
        self.req("POST", f"/v1/chats/{cid}/messages/{first_reply}/branch", {}, 200)
        self.assertEqual([m["role"] for m in self.items(cid)], ["user", "model"])

    def test_paging_goes_backwards(self):
        cid = self.new_chat()
        for t in ("one", "two", "three"):
            self.send(cid, t)
        all_ids = [m["id"] for m in self.items(cid)]                    # 8 messages
        self.assertEqual(len(all_ids), 8)
        p1 = self.messages(cid, limit=3)
        self.assertEqual([m["id"] for m in p1["items"]], all_ids[-3:])
        p2 = self.messages(cid, limit=3, cursor=p1["next_cursor"])
        self.assertEqual([m["id"] for m in p2["items"]], all_ids[-6:-3])
        p3 = self.messages(cid, limit=3, cursor=p2["next_cursor"])
        self.assertEqual([m["id"] for m in p3["items"]], all_ids[:2])
        self.assertIsNone(p3["next_cursor"])
        self.assertEqual(self.error_code(self.req("GET", f"/v1/chats/{cid}/messages?cursor=zzz")),
                         (400, "bad_cursor"))
        self.assertEqual(self.error_code(self.req("GET", f"/v1/chats/{cid}/messages?limit=0")),
                         (400, "invalid_field"))

    def test_regenerate_swipe_and_versions(self):
        cid = self.new_chat()
        self.send(cid, "Teacher.")
        r = self.req("POST", f"/v1/chats/{cid}/regenerate", {"client_message_id": cmid()}, 202)
        self.assertEqual(r.json["stream"]["action"], "regenerate")
        items = self.items(cid)
        self.assertEqual(items[-1]["text"], POOL[1])
        self.assertEqual(items[-1]["versions"], {"index": 1, "count": 2})
        vers = self.req("GET", f"/v1/chats/{cid}/messages/{items[-1]['id']}/versions", status=200).json["items"]
        self.assertEqual([(v["index"], v["active"]) for v in vers], [(0, False), (1, True)])
        r = self.req("POST", f"/v1/chats/{cid}/swipe", {"direction": "prev"}, 200)
        self.assertEqual((r.json["index"], r.json["count"]), (0, 2))
        self.assertEqual(r.json["message"]["text"], POOL[0])
        self.assertEqual(self.items(cid)[-1]["text"], POOL[0])
        r = self.req("POST", f"/v1/chats/{cid}/swipe", {"index": 1}, 200)
        self.assertEqual(r.json["message"]["versions"], {"index": 1, "count": 2})
        for body in ({}, {"direction": "up"}, {"index": -1}, {"index": True}, {"index": 1, "direction": "next"}):
            self.assertEqual(self.req("POST", f"/v1/chats/{cid}/swipe", body).status, 400, body)
        self.assertEqual(self.error_code(self.req("POST", f"/v1/chats/{cid}/swipe", {"index": 5})),
                         (400, "bad_request"))

    def test_continue_and_edits_list(self):
        cid = self.new_chat()
        self.send(cid, "Teacher.")
        reply = self.items(cid)[-1]
        r = self.req("POST", f"/v1/chats/{cid}/continue", {"client_message_id": cmid(), "message_id": reply["id"]},
                     202)
        st = self.streams.streams[r.json["stream"]["stream_id"]]
        self.assertEqual(st["status"], "done")
        after = self.req("GET", f"/v1/chats/{cid}/messages/{reply['id']}", status=200).json["message"]
        self.assertEqual(after["flags"]["continued"], 1)
        self.assertTrue(after["flags"]["edited"])
        self.assertEqual(after["text"], POOL[0] + "\n" + POOL[1])
        self.assertEqual(len(after["blocks"]), 2)
        edits = self.req("GET", f"/v1/chats/{cid}/messages/{reply['id']}/edits", status=200).json["items"]
        self.assertEqual(edits[0]["text"], POOL[0])
        self.assertTrue(edits[0]["replaced_at"])
        # an older reply cannot be continued: a notice, nothing written
        self.send(cid, "Again?")
        r = self.req("POST", f"/v1/chats/{cid}/continue", {"client_message_id": cmid(), "message_id": reply["id"]},
                     202)
        st = self.streams.streams[r.json["stream"]["stream_id"]]
        self.assertEqual(st["events"], [("notice", "(Only the latest reply can be continued.)")])
        self.assertEqual(self.error_code(self.req("POST", f"/v1/chats/{cid}/continue",
                                                  {"client_message_id": cmid(), "message_id": "x"})),
                         (400, "invalid_field"))
        self.assertEqual(self.req("POST", f"/v1/chats/{cid}/continue",
                                  {"client_message_id": cmid(), "message_id": 99999}).status, 404)

    def test_resume_and_resend(self):
        cid = self.new_chat()
        self.send(cid, "Teacher.")
        items = self.items(cid)
        user, reply = items[-2], items[-1]
        # deleting the latest reply leaves my message unanswered
        self.req("DELETE", f"/v1/chats/{cid}/messages/{reply['id']}?confirm=true", status=200)
        detail = self.req("GET", f"/v1/chats/{cid}", status=200).json["chat"]
        self.assertEqual(detail["dangling_user_message_id"], user["id"])
        self.req("POST", f"/v1/chats/{cid}/resume", {"client_message_id": cmid()}, 202)
        items = self.items(cid)
        self.assertEqual(items[-1]["text"], POOL[1])
        self.assertIsNone(self.req("GET", f"/v1/chats/{cid}", status=200).json["chat"]["dangling_user_message_id"])
        # resend an answered message: a new version beside the old reply
        self.req("POST", f"/v1/chats/{cid}/messages/{user['id']}/resend", {"client_message_id": cmid()}, 202)
        items = self.items(cid)
        self.assertEqual(items[-1]["text"], POOL[2])
        self.assertEqual(items[-1]["versions"]["count"], 2)
        # resending a reply is refused by the session (a notice), a missing message is 404
        r = self.req("POST", f"/v1/chats/{cid}/messages/{items[-1]['id']}/resend", {"client_message_id": cmid()}, 202)
        self.assertEqual(self.streams.streams[r.json["stream"]["stream_id"]]["events"][0][0], "notice")
        self.assertEqual(self.req("POST", f"/v1/chats/{cid}/messages/99999/resend",
                                  {"client_message_id": cmid()}).status, 404)

    def test_edit_goes_through_the_queue(self):
        cid = self.new_chat()
        self.send(cid, "Teacher.")
        items = self.items(cid)
        user = items[-2]
        r = self.req("PATCH", f"/v1/chats/{cid}/messages/{user['id']}",
                     {"text": "Teacher!", "client_message_id": cmid()}, 202)
        self.assertEqual(r.json["stream"]["action"], "edit")
        st = self.streams.streams[r.json["stream"]["stream_id"]]
        res = st["result"]
        self.assertEqual(res["message_id"], user["id"])
        self.assertTrue(res["changed"])
        self.assertTrue(res["answered"])
        self.assertIsNone(res["new_id"])                 # the session sets new_id only for an unanswered version
        items = self.items(cid)
        self.assertEqual(items[-2]["text"], "Teacher!")
        self.assertNotEqual(items[-2]["id"], user["id"])  # a new version of my message, with a new reply
        self.assertEqual(items[-1]["text"], POOL[1])
        vers = self.req("GET", f"/v1/chats/{cid}/messages/{items[-2]['id']}/versions", status=200).json["items"]
        self.assertEqual([v["id"] for v in vers], [user["id"], items[-2]["id"]])
        # an older message is changed in place, its old text kept
        self.send(cid, "Next.")
        older = items[-2]["id"]
        r = self.req("PATCH", f"/v1/chats/{cid}/messages/{older}", {"text": "Teacher?", "client_message_id": cmid()},
                     202)
        res = self.streams.streams[r.json["stream"]["stream_id"]]["result"]
        self.assertEqual((res["changed"], res["new_id"]), (True, None))
        m = self.req("GET", f"/v1/chats/{cid}/messages/{older}", status=200).json["message"]
        self.assertEqual(m["text"], "Teacher?")
        self.assertTrue(m["flags"]["edited"])
        edits = self.req("GET", f"/v1/chats/{cid}/messages/{older}/edits", status=200).json["items"]
        self.assertEqual([e["text"] for e in edits], ["Teacher!"])
        # side-note messages cannot be edited
        self.send(cid, "(keep it short)")
        note = [x for x in self.items(cid) if x["role"] == "note_user"][0]
        self.assertEqual(self.error_code(self.req("PATCH", f"/v1/chats/{cid}/messages/{note['id']}",
                                                  {"text": "x", "client_message_id": cmid()})),
                         (400, "bad_request"))
        self.assertEqual(self.error_code(self.req("PATCH", f"/v1/chats/{cid}/messages/{older}",
                                                  {"text": "", "client_message_id": cmid()})),
                         (400, "invalid_field"))

    def test_auto_progress(self):
        cid = self.new_chat()
        r = self.req("POST", f"/v1/chats/{cid}/auto", {"client_message_id": cmid()})
        self.assertEqual(self.error_code(r), (403, "auto_progress_off"))
        self.req("PATCH", "/v1/settings", {"auto_progress": True}, 200)
        self.assertTrue(self.req("GET", f"/v1/chats/{cid}", status=200).json["chat"]["auto_progress"])
        self.req("POST", f"/v1/chats/{cid}/auto", {"client_message_id": cmid()}, 202)
        items = self.items(cid)
        self.assertTrue(items[-2]["flags"]["auto"])
        self.assertEqual(items[-2]["text"], "")
        self.assertEqual(items[-1]["role"], "model")

    def test_auto_rechecked_when_it_runs(self):
        cid = self.new_chat()
        self.req("PATCH", "/v1/settings", {"auto_progress": True}, 200)
        api = self.h.api
        real_submit = self.streams.submit

        def submit_after_switch_off(*a, **kw):
            account.save_settings(api.userdata, {"auto_progress": False})      # turned off while it waited
            return real_submit(*a, **kw)

        self.streams.submit = submit_after_switch_off
        r = self.req("POST", f"/v1/chats/{cid}/auto", {"client_message_id": cmid()}, 202)
        st = self.streams.streams[r.json["stream"]["stream_id"]]
        self.assertEqual((st["status"], st["error"]["code"]), ("failed", "auto_progress_off"))
        self.assertEqual(len(self.items(cid)), 2)

    def test_delete_trash_restore(self):
        cid = self.new_chat()
        self.send(cid, "one")
        self.send(cid, "two")
        items = self.items(cid)
        u1 = items[2]
        r = self.req("DELETE", f"/v1/chats/{cid}/messages/{u1['id']}", status=409)
        self.assertEqual(r.json["error"]["code"], "needs_confirmation")
        self.assertIn("trash", r.json["error"]["details"]["message"])
        self.assertEqual(len(self.items(cid)), 6)                              # nothing deleted
        r = self.req("DELETE", f"/v1/chats/{cid}/messages/{u1['id']}?scope=one&confirm=true", status=200)
        self.assertEqual(sorted(r.json["ids"]), sorted([u1["id"], items[3]["id"]]))
        self.assertEqual(r.json["trash_root"], u1["id"])
        self.assertEqual([m["text"] for m in self.items(cid)][2:], ["two", POOL[1]])
        trash = self.req("GET", f"/v1/chats/{cid}/trash", status=200).json["items"]
        self.assertEqual(len(trash), 1)
        self.assertEqual((trash[0]["trash_root"], trash[0]["count"], trash[0]["kind"]), (u1["id"], 2, "one"))
        self.assertTrue(trash[0]["expires_at"] > trash[0]["deleted_at"])
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}/messages/{u1['id']}").status, 400)    # in the trash
        r = self.req("POST", f"/v1/chats/{cid}/trash/{u1['id']}/restore", {}, 200)
        self.assertEqual(sorted(r.json["ids"]), sorted([u1["id"], items[3]["id"]]))
        self.assertEqual(len(self.items(cid)), 6)
        self.assertEqual(self.req("POST", f"/v1/chats/{cid}/trash/{u1['id']}/restore", {}).status, 400)
        # after: this message and everything after it
        r = self.req("DELETE", f"/v1/chats/{cid}/messages/{items[3]['id']}?scope=after&confirm=true", status=200)
        self.assertEqual(r.json["active_message_id"], u1["id"])
        self.assertEqual(len(self.items(cid)), 3)
        self.assertEqual(self.error_code(self.req("DELETE", f"/v1/chats/{cid}/messages/{u1['id']}?scope=all")),
                         (400, "invalid_field"))
        self.assertEqual(self.req("DELETE", f"/v1/chats/{cid}/messages/99999?confirm=true").status, 404)

    def test_branch_and_switch(self):
        cid = self.new_chat()
        self.send(cid, "one")
        self.send(cid, "two")
        items = self.items(cid)
        r1 = items[3]
        r = self.req("POST", f"/v1/chats/{cid}/messages/{r1['id']}/branch", {}, 200)
        self.assertEqual(r.json["active_message_id"], r1["id"])
        self.send(cid, "other way")
        self.assertEqual([m["text"] for m in self.items(cid)][-2:], ["other way", POOL[2]])
        r = self.req("POST", f"/v1/chats/{cid}/switch", {"message_id": items[4]["id"]}, 200)
        self.assertEqual(r.json["active_message_id"], items[5]["id"])
        self.assertEqual([m["text"] for m in self.items(cid)][-2:], ["two", POOL[1]])
        r = self.req("POST", f"/v1/chats/{cid}/messages/{items[4]['id']}/branch", {}, 200)   # my message
        self.assertEqual(r.json["active_message_id"], r1["id"])
        self.assertEqual(self.error_code(self.req("POST", f"/v1/chats/{cid}/switch", {"message_id": "x"})),
                         (400, "invalid_field"))

    def test_pin_and_rate(self):
        cid = self.new_chat()
        self.send(cid, "one")
        items = self.items(cid)
        user, reply = items[-2], items[-1]
        r = self.req("POST", f"/v1/chats/{cid}/messages/{reply['id']}/pin", None, 201)
        mem = r.json["memory"]
        self.assertTrue(mem["pinned"])
        self.assertEqual(mem["source_message_id"], reply["id"])
        self.assertIn("first stance", mem["text"])
        r = self.req("POST", f"/v1/chats/{cid}/messages/{reply['id']}/pin", {"text": "Jinyun drilled me"}, 201)
        self.assertEqual(r.json["memory"]["text"], "Jinyun drilled me")
        self.assertEqual(self.req("POST", f"/v1/chats/{cid}/messages/{user['id']}/pin", {}).status, 400)
        r = self.req("PUT", f"/v1/chats/{cid}/messages/{reply['id']}/rating", {"score": 1, "note": "good"}, 200)
        self.assertEqual(r.json["rating"], {"score": 1, "note": "good"})
        m = self.req("GET", f"/v1/chats/{cid}/messages/{reply['id']}", status=200).json["message"]
        self.assertEqual(m["rating"], {"score": 1, "note": "good"})
        r = self.req("PUT", f"/v1/chats/{cid}/messages/{reply['id']}/rating", {"score": 0}, 200)
        self.assertIsNone(r.json["rating"])
        for body in ({"score": 2}, {"score": True}, {"score": "1"}, {}, {"score": 1, "note": 5}):
            self.assertEqual(self.req("PUT", f"/v1/chats/{cid}/messages/{reply['id']}/rating", body).status, 400,
                             body)
        self.assertEqual(self.req("PUT", f"/v1/chats/{cid}/messages/{user['id']}/rating", {"score": 1}).status, 400)


# ---------------------------------------------------------------------------------------------------- busy
class BusyTests(Base):
    background = True

    def make_llm(self):
        self.gated = GatedLLM(["\n".join(POOL[:3]), POOL[3]])
        return self.gated

    def test_chat_busy_while_generating_and_stop(self):
        cid = self.new_chat()
        other = self.new_chat(STORY_CHARACTER)
        s = self.send(cid, "Teacher.")
        self.assertTrue(self.gated.waiting.wait(5))
        try:
            active = self.req("GET", f"/v1/chats/{cid}", status=200).json["chat"]["stream"]
            self.assertEqual(active["stream_id"], s["stream_id"])
            self.assertEqual(self.messages(cid)["stream"]["stream_id"], s["stream_id"])
            # reads work, changes are refused while the reply is written
            self.req("GET", f"/v1/chats/{cid}/settings", status=200)
            self.req("GET", f"/v1/chats/{cid}/panel", status=200)
            self.req("GET", f"/v1/chats/{cid}/notes", status=200)
            for method, path, body in (("PATCH", f"/v1/chats/{cid}/settings", {"length": "short"}),
                                       ("POST", f"/v1/chats/{cid}/notes", {"text": "be calm"}),
                                       ("POST", f"/v1/chats/{cid}/swipe", {"direction": "next"}),
                                       ("POST", f"/v1/chats/{cid}/messages", {"text": "x", "client_message_id": cmid()}),
                                       ("DELETE", f"/v1/chats/{cid}?confirm=true", None)):
                r = self.req(method, path, body)
                self.assertEqual(self.error_code(r), (409, "chat_busy"), path)
            self.send(other, "hello")                    # another chat is not blocked by this one's lock
            r = self.req("POST", f"/v1/chats/{cid}/stop", None, 200)
            self.assertEqual(r.json["stream"]["stream_id"], s["stream_id"])
            self.assertEqual(r.json["stream"]["events_url"], s["events_url"])
        finally:
            self.gated.gate.set()
        st = self.streams.wait(s["stream_id"])
        self.assertEqual(st["status"], "stopped")
        items = self.items(cid)
        self.assertEqual(items[-1]["role"], "model")
        self.assertTrue(items[-1]["flags"]["stopped"])
        self.assertEqual(items[-1]["text"], POOL[0])                          # the lines so far are kept
        self.assertEqual(self.error_code(self.req("POST", f"/v1/chats/{cid}/stop")), (404, "stream_not_found"))
        self.req("DELETE", f"/v1/chats/{cid}?confirm=true", status=204)


# ---------------------------------------------------------------------------------------------------- scene
class SceneTests(Base):

    def test_speakers_with_pictures_and_fallbacks(self):
        add_pictures(self.h.userdata, J, {"avatar": "img_aaaaaaaaaaaa.png", "neutral": "img_bbbbbbbbbbbb.png",
                                          "happy": "img_cccccccccccc.png"})
        cid = self.new_chat()
        sp = self.req("GET", f"/v1/chats/{cid}/speakers", status=200).json
        self.assertTrue(sp["enabled"])
        self.assertIn("/v1/pictures/placeholder", sp["placeholder"]["thumb"])
        j = sp["speakers"][J]
        self.assertEqual((j["name"], j["short_name"], j["affiliation"], j["rank"]),
                         ("Namgung Jinyun", "Jinyun", "Namgung Family", "Peak"))
        self.assertEqual(j["pictures"]["happy"]["name"], "img_cccccccccccc.png")
        self.assertEqual(j["pictures"]["neutral"]["name"], "img_bbbbbbbbbbbb.png")
        self.assertEqual(j["pictures"]["angry"]["name"], "img_bbbbbbbbbbbb.png")      # falls back to neutral
        for size in ("thumb", "medium", "full"):
            self.assertRegex(j["pictures"]["happy"][size],
                             rf"^/v1/pictures/character/{J}/img_cccccccccccc\.png\?size={size}&exp=\d+&sig=[0-9a-f]+$")
        self.assertIsNone(sp["speakers"][S]["pictures"]["neutral"])                    # no pictures: placeholder
        self.assertEqual(set(sp["speakers"]), {J, S, G})
        self.assertNotIn(self.h.token, json.dumps(sp))
        # the chat's chosen avatar comes before neutral; a missing file is skipped
        self.req("PATCH", f"/v1/chats/{cid}/settings", {"avatars": {J: "img_aaaaaaaaaaaa.png"}}, 200)
        sp = self.req("GET", f"/v1/chats/{cid}/speakers", status=200).json
        self.assertEqual(sp["speakers"][J]["pictures"]["sad"]["name"], "img_aaaaaaaaaaaa.png")
        self.assertEqual(sp["speakers"][J]["pictures"]["happy"]["name"], "img_cccccccccccc.png")
        os.remove(os.path.join(self.h.userdata, "characters", J, "images", "img_cccccccccccc.png"))
        sp = self.req("GET", f"/v1/chats/{cid}/speakers", status=200).json
        self.assertEqual(sp["speakers"][J]["pictures"]["happy"]["name"], "img_aaaaaaaaaaaa.png")
        self.req("PATCH", f"/v1/chats/{cid}/settings", {"speaker_images": False}, 200)
        self.assertFalse(self.req("GET", f"/v1/chats/{cid}/speakers", status=200).json["enabled"])

    def test_panel_and_status_line(self):
        p = os.path.join(self.h.userdata, "stories", STORY_STORY, "story.json")
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        d["panel_fields"] = [{"key": "date", "label": "Date", "start": "Day 1", "place": "status"},
                             {"key": "weather", "label": "Weather", "start": "rain", "place": "status"},
                             {"key": "me", "label": "You", "kind": "player", "place": "card"},
                             {"key": "rel", "label": "Bonds", "kind": "relationships", "place": "card"}]
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f)
        cid = self.new_chat()
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}", status=200).json["chat"]["status_line"], "Day 1 | rain")
        self.assertEqual(self.req("GET", "/v1/chats", status=200).json["items"][0]["status_line"], "Day 1 | rain")
        self.send(cid, "Teacher.")
        reply = self.items(cid)[-1]["id"]
        self.h.api.store.add_state(cid, "date", "Day 2", source_message_id=reply)
        self.h.api.store.add_relationship(cid, J, PERSONA, mood="proud", label="mentor", score=2)
        panel = self.req("GET", f"/v1/chats/{cid}/panel", status=200).json
        self.assertEqual(panel["status"], "Day 2 | rain")
        kinds = {s["kind"]: s for s in panel["card"]}
        self.assertEqual(kinds["player"]["name"], "Hyun")
        self.assertIsNone(kinds["player"]["avatar"])
        rows = {r["character_id"]: r for r in kinds["relationships"]["rows"]}
        self.assertEqual(rows[J]["text"], "Jinyun [2 / mentor]")
        opening = self.items(cid)[1]["id"]
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}/panel?message_id={opening}", status=200).json["status"],
                         "Day 1 | rain")
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}/panel?message_id=99999").status, 404)

    def test_present(self):
        cid = self.new_chat()
        r = self.req("GET", f"/v1/chats/{cid}/present", status=200).json
        self.assertEqual([x["id"] for x in r["present"]], [J, S, G])
        self.assertEqual(r["away"], [])
        r = self.req("PUT", f"/v1/chats/{cid}/present", {"character_ids": [J, S]}, 200).json
        self.assertEqual([x["short_name"] for x in r["present"]], ["Jinyun", "Soha"])
        self.assertEqual([x["id"] for x in r["away"]], [G])
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}/present", status=200).json, r)
        for body in ({"character_ids": ["chr_minji001"]}, {"character_ids": []}, {"character_ids": "x"}, {}):
            self.assertEqual(self.req("PUT", f"/v1/chats/{cid}/present", body).status, 400, body)


# ---------------------------------------------------------------------------------------------------- settings
class SettingsTests(Base):
    def test_chat_settings(self):
        cid = self.new_chat()
        st = self.req("GET", f"/v1/chats/{cid}/settings", status=200).json["settings"]
        self.assertEqual((st["length"], st["innocence"], st["story_innocence"], st["romance_locked"]),
                         ("normal", None, True, False))
        self.assertIsNone(st["romance_locked_reason"])
        r = self.req("PATCH", f"/v1/chats/{cid}/settings", {"length": "short", "depth": "rich", "innocence": False,
                                                            "writing_style": "novel",
                                                            "writing_style_text": "short  sentences"}, 200)
        st = r.json["settings"]
        self.assertEqual((st["length"], st["depth"], st["innocence"], st["writing_style"], st["writing_style_text"]),
                         ("short", "rich", False, "novel", "short sentences"))
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}/settings", status=200).json["settings"], st)
        self.req("PATCH", f"/v1/chats/{cid}/settings", {"innocence": None}, 200)
        for body, code in (({"length": "huge"}, (400, "invalid_setting")),
                           ({"innocence": "off"}, (400, "invalid_setting")),
                           ({"speaker_images": "yes"}, (400, "invalid_setting")),
                           ({"writing_style_text": "x" * 601}, (400, "invalid_setting")),
                           ({"persona_id": "ply_other001"}, (400, "unknown_field")),
                           ({"scenario_id": "default"}, (400, "unknown_field")),
                           ({"content_level": "explicit"}, (400, "unknown_field")),
                           ({"adult_confirmed": True}, (403, "forbidden_setting")),
                           ({"adult_confirmed_at": "2026-01-01T00:00:00"}, (403, "forbidden_setting")),
                           ({}, (400, "bad_request")),
                           ({"avatars": {J: "img_000000000000.png"}}, (400, "invalid_setting")),
                           ({"avatars": {"chr_minji001": ""}}, (400, "invalid_setting")),
                           ({"avatars": {"player": "../x.png"}}, (400, "invalid_setting")),
                           ({"avatars": "x"}, (400, "invalid_setting"))):
            self.assertEqual(self.error_code(self.req("PATCH", f"/v1/chats/{cid}/settings", body)), code, body)
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}/settings", status=200).json["settings"]["length"], "short")

    def test_avatars_merge_and_must_exist(self):
        add_pictures(self.h.userdata, J, {"avatar": "img_aaaaaaaaaaaa.png", "happy": "img_cccccccccccc.png"})
        folder = os.path.join(self.h.userdata, "players", PERSONA, "images")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "img_dddddddddddd.png"), "wb") as f:
            f.write(png_bytes())
        cid = self.new_chat()
        self.req("PATCH", f"/v1/chats/{cid}/settings", {"avatars": {J: "img_cccccccccccc.png"}}, 200)
        st = self.req("PATCH", f"/v1/chats/{cid}/settings", {"avatars": {"player": "img_dddddddddddd.png"}},
                      200).json["settings"]
        self.assertEqual(st["avatars"], {J: "img_cccccccccccc.png", "player": "img_dddddddddddd.png"})
        sp = self.req("GET", f"/v1/chats/{cid}/speakers", status=200).json
        self.assertEqual(sp["player"]["avatar"]["name"], "img_dddddddddddd.png")
        self.assertIn(f"/v1/pictures/persona/{PERSONA}/img_dddddddddddd.png", sp["player"]["avatar"]["thumb"])
        st = self.req("PATCH", f"/v1/chats/{cid}/settings", {"avatars": {J: None}}, 200).json["settings"]
        self.assertEqual(st["avatars"][J], "")

    def test_romance_locked_for_a_minor_and_no_level_shown(self):
        cid = self.new_chat(STORY_MINOR)
        st = self.req("GET", f"/v1/chats/{cid}/settings", status=200).json["settings"]
        self.assertTrue(st["romance_locked"])
        self.assertTrue(st["romance_locked_reason"])
        for word in ("innocence", "setting", "18+", "adult", "level"):
            self.assertNotIn(word, st["romance_locked_reason"].lower())
        r = self.req("PATCH", f"/v1/chats/{cid}/settings", {"innocence": False}, 200)
        self.assertTrue(r.json["settings"]["romance_locked"])                 # no setting changes it
        r = self.req("PATCH", f"/v1/chats/{cid}/settings", {"writing_style_text": "make it romantic and kissing"})
        self.assertEqual(self.error_code(r), (400, "invalid_setting"))

    def test_account_settings_and_the_18_flag(self):
        ud = self.h.userdata
        r = self.req("GET", "/v1/settings", status=200).json["settings"]
        self.assertEqual(set(r), {"slash_commands", "show_speaker_images", "auto_progress", "clean_font",
                                  "chat_defaults"})       # clean_font: Phase 5 review (OOC screen 01)
        for body in ({"adult_confirmed": True}, {"adult_confirmed_at": "2026-01-01T00:00:00"},
                     {"chat_defaults": {"adult_confirmed": True}}, {"auto_progress": True, "adult_confirmed": True},
                     {"schema_version": 9}):
            self.assertEqual(self.error_code(self.req("PATCH", "/v1/settings", body)), (403, "forbidden_setting"),
                             body)
        self.assertFalse(account.load_settings(ud)["adult_confirmed"])
        self.assertFalse(account.load_settings(ud)["auto_progress"])          # nothing saved with the refused body
        for body, code in (({"auto_progress": "yes"}, "invalid_setting"),
                           ({"chat_defaults": {"length": "huge"}}, "invalid_setting"),
                           ({"chat_defaults": {"level": "explicit"}}, "invalid_setting"),
                           ({"slash_commands": {"/regen": "x"}}, "invalid_setting"),
                           ({"theme": "dark"}, "unknown_field"),
                           ({}, "bad_request")):
            self.assertEqual(self.error_code(self.req("PATCH", "/v1/settings", body)), (400, code), body)
        r = self.req("PATCH", "/v1/settings", {"chat_defaults": {"length": "short", "innocence": False}}, 200)
        r = self.req("PATCH", "/v1/settings", {"chat_defaults": {"depth": "rich"},
                                               "slash_commands": {"/night": "(night)"}}, 200).json["settings"]
        self.assertEqual((r["chat_defaults"]["length"], r["chat_defaults"]["depth"], r["chat_defaults"]["innocence"]),
                         ("short", "rich", False))
        self.assertEqual(r["slash_commands"], {"/night": "(night)"})
        cid = self.new_chat()
        st = self.req("GET", f"/v1/chats/{cid}/settings", status=200).json["settings"]
        self.assertEqual((st["length"], st["depth"], st["innocence"]), ("short", "rich", False))

    def test_flag_and_level_never_in_any_response(self):
        account.set_adult_confirmed(self.h.userdata, True)                    # set on the PC
        self.req("PATCH", "/v1/settings", {"chat_defaults": {"innocence": False}}, 200)
        cid = self.new_chat()
        minor = self.new_chat(STORY_MINOR)
        self.send(cid, "Teacher.")
        self.send(cid, "(keep it calm)")
        mid = self.items(cid)[-3]["id"]
        paths = ["/v1/chats", f"/v1/chats/{cid}", f"/v1/chats/{cid}/messages", f"/v1/chats/{cid}/messages/{mid}",
                 f"/v1/chats/{cid}/messages/{mid}/versions", f"/v1/chats/{cid}/settings", f"/v1/chats/{cid}/panel",
                 f"/v1/chats/{cid}/speakers", f"/v1/chats/{cid}/present", f"/v1/chats/{cid}/notes",
                 f"/v1/chats/{cid}/memories", f"/v1/chats/{cid}/trash", "/v1/settings", "/v1/settings/slash-commands",
                 f"/v1/chats/{minor}", f"/v1/chats/{minor}/settings"]
        for p in paths:
            r = self.req("GET", p, status=200)
            keys = set(walk_keys(r.json))
            self.assertFalse(keys & FORBIDDEN_KEYS, p)
            body = r.body.decode("utf-8").lower()
            self.assertNotIn("adult", body, p)
            self.assertNotIn("explicit", body, p)
            self.assertNotIn("mature", body, p)
        r = self.req("PATCH", f"/v1/chats/{cid}/settings", {"innocence": False}, 200)
        self.assertFalse(set(walk_keys(r.json)) & FORBIDDEN_KEYS)
        self.assertTrue(account.load_settings(self.h.userdata)["adult_confirmed"])    # still only set on the PC


# ---------------------------------------------------------------------------------------------------- notes and memories
class NotesAndMemoryTests(Base):

    def test_user_notes(self):
        cid = self.new_chat()
        r = self.req("POST", f"/v1/chats/{cid}/notes", {"text": "keep  Jinyun strict"}, 201)
        n = r.json["note"]
        self.assertEqual((n["number"], n["text"], n["origin"]), (1, "keep Jinyun strict", "settings"))
        self.send(cid, "(Soha is still injured)")
        notes = self.req("GET", f"/v1/chats/{cid}/notes", status=200).json["items"]
        self.assertEqual([(x["number"], x["origin"]) for x in notes], [(1, "settings"), (2, "message")])
        r = self.req("PATCH", f"/v1/chats/{cid}/notes/{n['id']}", {"text": "keep Jinyun kind"}, 200)
        self.assertEqual(r.json["note"]["text"], "keep Jinyun kind")
        self.req("DELETE", f"/v1/chats/{cid}/notes/{notes[1]['id']}", status=204)
        self.req("DELETE", f"/v1/chats/{cid}/notes/{n['id']}", status=204)
        self.assertEqual(self.req("GET", f"/v1/chats/{cid}/notes", status=200).json["items"], [])
        self.assertEqual(self.req("DELETE", f"/v1/chats/{cid}/notes/{n['id']}").status, 404)
        self.assertEqual(self.req("PATCH", f"/v1/chats/{cid}/notes/99999", {"text": "x"}).status, 404)
        self.assertEqual(self.req("POST", f"/v1/chats/{cid}/notes", {"text": " "}).status, 400)
        self.send(cid, "(this time, make it rain)")
        once = self.req("GET", f"/v1/chats/{cid}/notes", status=200).json["once"]
        self.assertEqual(len(once), 1)
        # notes of another chat are not reachable here
        other = self.new_chat(STORY_CHARACTER)
        n2 = self.req("POST", f"/v1/chats/{other}/notes", {"text": "x note"}, 201).json["note"]
        self.assertEqual(self.req("DELETE", f"/v1/chats/{cid}/notes/{n2['id']}").status, 404)
        # minors: romantic notes are refused
        minor = self.new_chat(STORY_MINOR)
        self.assertEqual(self.req("POST", f"/v1/chats/{minor}/notes", {"text": "make them kiss"}).status, 400)

    def test_memories(self):
        cid = self.new_chat()
        r = self.req("POST", f"/v1/chats/{cid}/memories", {"text": "Soha hurt her arm", "known_by": [S, J],
                                                          "importance": 5, "pinned": True}, 201)
        m = r.json["memory"]
        self.assertEqual((m["text"], m["known_by"], m["importance"], m["pinned"], m["source_message_id"]),
                         ("Soha hurt her arm", [S, J], 5, True, None))
        self.assertTrue(m["created"])
        m2 = self.req("POST", f"/v1/chats/{cid}/memories", {"text": "Gwak counts coins"}, 201).json["memory"]
        self.assertEqual((m2["known_by"], m2["importance"], m2["pinned"]), ("everyone", 3, False))
        for body in ({"text": ""}, {"text": "x", "importance": 6}, {"text": "x", "importance": True},
                     {"text": "x", "known_by": ["chr_minji001"]}, {"text": "x", "known_by": "Soha"},
                     {"text": "x", "pinned": "yes"}, {"text": "x" * 2001}, {"text": "x", "source_message_id": 1}):
            self.assertEqual(self.req("POST", f"/v1/chats/{cid}/memories", body).status, 400, body)
        pg = self.req("GET", f"/v1/chats/{cid}/memories?limit=1", status=200).json
        self.assertEqual([x["id"] for x in pg["items"]], [m["id"]])
        pg2 = self.req("GET", f"/v1/chats/{cid}/memories?limit=1&cursor={pg['next_cursor']}", status=200).json
        self.assertEqual([x["id"] for x in pg2["items"]], [m2["id"]])
        self.assertIsNone(pg2["next_cursor"])
        r = self.req("PATCH", f"/v1/chats/{cid}/memories/{m2['id']}", {"text": "Gwak counts  coins twice",
                                                                       "pinned": True}, 200)
        self.assertEqual((r.json["memory"]["text"], r.json["memory"]["pinned"]), ("Gwak counts coins twice", True))
        self.assertEqual(self.req("PATCH", f"/v1/chats/{cid}/memories/{m2['id']}", {}).status, 400)
        other = self.new_chat(STORY_CHARACTER)
        self.assertEqual(self.req("PATCH", f"/v1/chats/{other}/memories/{m2['id']}", {"pinned": False}).status, 404)
        self.assertEqual(self.req("DELETE", f"/v1/chats/{other}/memories/{m2['id']}").status, 404)
        self.req("DELETE", f"/v1/chats/{cid}/memories/{m2['id']}", status=204)
        self.assertEqual([x["id"] for x in self.req("GET", f"/v1/chats/{cid}/memories", status=200).json["items"]],
                         [m["id"]])
        minor = self.new_chat(STORY_MINOR)
        self.assertEqual(self.req("POST", f"/v1/chats/{minor}/memories", {"text": "they kissed"}).status, 400)


# ---------------------------------------------------------------------------------------------------- integration
class IntegrationTests(unittest.TestCase):
    """The chat endpoints with the real StreamManager and SSE. Skipped while stream.py is not built."""

    def setUp(self):
        self.h = ApiHarness(llm=ScriptLLM(["\n".join(POOL[:2])]))
        r = self.h.request("POST", "/v1/chats", json_body={"story_id": STORY_STORY, "persona_id": PERSONA})
        self.cid = r.json["chat"]["id"]
        probe = self.h.request("POST", f"/v1/chats/{self.cid}/messages",
                               json_body={"text": "*I bow* Teacher.", "client_message_id": "probe-1"})
        if probe.status == 503 and (probe.json or {}).get("error", {}).get("code") == "not_ready":
            self.h.close()
            self.skipTest("stream.py is not built yet")
        self.assertEqual(probe.status, 202, probe.json)
        self.first = probe.json["stream"]

    def tearDown(self):
        self.h.close()

    def test_send_edit_regenerate_through_the_real_queue(self):
        ev = self.h.sse(self.first["events_url"])
        names = [e[1] for e in ev]
        self.assertEqual(names[-1], "done")
        self.assertEqual([e[2]["block"]["type"] for e in ev if e[1] == "line"], ["speech", "direction"])
        done = ev[-1][2]
        self.assertEqual(done["status"], "done")
        items = self.h.request("GET", f"/v1/chats/{self.cid}/messages").json["items"]
        self.assertEqual(done["reply_message_id"], items[-1]["id"])
        self.assertEqual(done["user_message_id"], items[-2]["id"])
        # a retry of the same send: the same stream, nothing new
        again = self.h.request("POST", f"/v1/chats/{self.cid}/messages",
                               json_body={"text": "*I bow* Teacher.", "client_message_id": "probe-1"})
        self.assertEqual((again.status, again.json["stream"]["stream_id"]), (200, self.first["stream_id"]))
        # edit my latest message: the result comes in done.result
        r = self.h.request("PATCH", f"/v1/chats/{self.cid}/messages/{items[-2]['id']}",
                           json_body={"text": "Teacher!", "client_message_id": "edit-1"})
        self.assertEqual(r.status, 202, r.json)
        done = self.h.sse(r.json["stream"]["events_url"])[-1][2]
        self.assertEqual(done["result"]["message_id"], items[-2]["id"])
        self.assertTrue(done["result"]["changed"])
        self.assertTrue(done["result"]["answered"])
        r = self.h.request("POST", f"/v1/chats/{self.cid}/regenerate", json_body={"client_message_id": "regen-1"})
        self.assertEqual(r.status, 202, r.json)
        self.assertEqual(self.h.sse(r.json["stream"]["events_url"])[-1][2]["status"], "done")
        items = self.h.request("GET", f"/v1/chats/{self.cid}/messages").json["items"]
        self.assertEqual(items[-1]["versions"]["count"], 2)
        self.assertEqual(self.h.request("POST", f"/v1/chats/{self.cid}/stop").status, 404)


if __name__ == "__main__":
    unittest.main()
