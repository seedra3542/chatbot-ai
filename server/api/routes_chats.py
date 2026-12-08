"""Chat endpoints (API.md, "History and chats", "Messages", "Scene", "Settings, notes and memories"). Owner: CHATS.

Covers: chat history list, new chat from a title, chat details, rename, delete, export/import; messages on the active
branch (paged) with side-note exchanges; send / regenerate / continue / resume / resend / auto progress / edit (all
through api.streams.submit, they write replies); swipe, versions, delete one / after with confirmation, trash and
restore, branch, switch, pin as memory, ratings; status line and info card (panel), speakers (speaker cards and
portrait URLs); who is present; per-chat settings (incl. innocence), account settings and chat defaults (never the
18+ flag), slash commands, user notes, memories.

Uses: api.sessions.use(chat_id) for anything that changes a chat (409 chat_busy while a reply is written there),
api.store for reads, api.streams.submit(...) for actions that write a reply (see stream.py for the exact interface),
api.public_account_settings() (never api.account_settings() in a response), api.picture_url().

Never in a response or accepted in a request: adult_confirmed, adult_confirmed_at, the content level.

Reads (lists, messages, panel, speakers, present, settings, notes, memories) never take the chat lock: they read the
saved data and the definitions from disk, so they work while a reply is being written. Rename and delete take the
chat's lock directly (not use()), so a chat whose story can no longer be loaded can still be renamed or deleted.
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time

from .. import chat_cli
from ..engine import content, expressions, safety
from ..library import settings as account
from ..memory import panel as panel_mod
from ..memory.store import MAX_STYLE_TEXT
from .http import (ApiError, decode_cursor, encode_cursor, file_response, iso_time, json_response, no_content,
                   page, parse_paging, reject_unknown, require_fields)

MAX_TEXT = 6000                   # a message I send or an edit (API.md)
MAX_TITLE = 200
MAX_MEMORY = 2000
PREVIEW = 120
CLIENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")          # the same rule as stream.CLIENT_ID_RE
STORY_ID = re.compile(r"^sty_[a-z0-9]{4,32}$")
PERSONA_ID = re.compile(r"^ply_[a-z0-9]{4,32}$")
CHAR_ID = re.compile(r"^chr_[a-z0-9]{4,32}$")
SCENARIO_ID = re.compile(r"^[a-z0-9_]{1,32}$")
PICTURE = re.compile(r"^img_[0-9a-f]{12}\.png$")
FORBIDDEN = ("adult_confirmed", "adult_confirmed_at")       # the 18+ flag: only the PC sets it
CHAT_SETTING_KEYS = ("length", "depth", "writing_style", "writing_style_text", "speaker_images", "innocence",
                     "avatars")
ROMANCE_LOCKED_REASON = ("Someone in this story is under 18, has no age or is written as a child, so this chat has "
                         "no romance at all.")

_create_lock = threading.Lock()          # chat creation dedupe (look up + create + record is one step)
_settings_lock = threading.Lock()        # settings.json read-modify-write (slash commands)


# ====================================================================================================== small helpers
def _chat(api, chat_id):
    ch = api.store.chat(chat_id)
    if ch is None:
        raise ApiError(404, "chat_not_found", f"Chat {chat_id} does not exist.")
    return ch


def _invalid(field, message):
    return ApiError(400, "invalid_field", message, {"field": field})


def _forbid_flag(data):
    """403 forbidden_setting when a body tries to set the 18+ flag (also inside chat_defaults)."""
    keys = set(data)
    if isinstance(data.get("chat_defaults"), dict):
        keys |= set(data["chat_defaults"])
    if keys & set(FORBIDDEN):
        raise ApiError(403, "forbidden_setting", "The 18+ setting can only be changed on the PC. Nothing was saved.")


def _client_id(data, required=True):
    v = data.get("client_message_id")
    if v is None:
        if required:
            raise _invalid("client_message_id", "client_message_id is required")
        return None
    if not isinstance(v, str) or not CLIENT_ID.match(v):
        raise _invalid("client_message_id", "client_message_id must be 1 to 64 letters, digits, - or _")
    return v


def _text(data, field="text", max_len=MAX_TEXT):
    v = data.get(field)
    if not isinstance(v, str) or not v.strip():
        raise _invalid(field, f"{field} must be some text")
    if len(v) > max_len:
        raise _invalid(field, f"{field} can be at most {max_len} characters")
    return v


def _int_field(data, field, *, required=True):
    v = data.get(field)
    if v is None and not required:
        return None
    if not isinstance(v, int) or isinstance(v, bool):
        raise _invalid(field, f"{field} must be a whole number")
    return v


def _preview(text, n=PREVIEW):
    s = " ".join((text or "").replace("**", "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _live_message(api, chat_id, message_id):
    """A message of this chat that is not in the trash (404 / 400 otherwise)."""
    m = api.store.message(message_id)
    if m is None or m["chat_id"] != chat_id:
        raise ApiError(404, "not_found", f"Message {message_id} is not in this chat.")
    if m["deleted_at"] is not None:
        raise ApiError(400, "bad_request", f"Message {message_id} is in the trash. Restore it first.")
    return m


def _settings_error(e):
    return ApiError(400, "invalid_setting", str(e) or "That setting value is not allowed.")


# ====================================================================================================== definitions
class _Defs:
    """A chat's story, characters and persona, read from disk now (drafts and archived titles included, as an open
    chat may keep using them). Anything that cannot be read makes the chat not playable; for the romance lock a
    character that cannot be read counts as possibly under 18 (content.level does that)."""

    def __init__(self, api, story_id, player_id):
        lib = api.core.lib
        self.playable = True
        self.story = None
        self.chars = {}
        self.player = None
        try:
            self.story = lib.story(story_id, allow_draft=True)
            if self.story.missing:
                self.playable = False
        except Exception:
            self.playable = False
        for cid in (self.story.character_ids if self.story else []):
            try:
                c = lib.character(cid, allow_draft=True)
                self.chars[cid] = c
                if c.missing:
                    self.playable = False
            except Exception:
                self.playable = False
        try:
            self.player = lib.player(player_id, allow_draft=True)
            if self.player.missing:
                self.playable = False
        except Exception:
            self.playable = False

    def romance_locked(self):
        if self.story is None:
            return True
        try:
            return bool(content.level(self.story, self.chars, self.player).minors)
        except Exception:
            return True


def _defs(api, chat, cache=None):
    key = (chat["story_id"], chat["player_id"])
    if cache is not None and key in cache:
        return cache[key]
    d = _Defs(api, *key)
    if cache is not None:
        cache[key] = d
    return d


def _ref(api, kind, def_id, name):
    return api.picture_ref(kind, def_id, name) if name else None


def _cover(api, d):
    st = d.story
    if st is None:
        return None
    cover = (st.images or {}).get("cover")
    if cover:
        return _ref(api, "story", st.id, cover)
    if st.mode == "character" and len(st.character_ids) == 1:
        c = d.chars.get(st.character_ids[0])
        if c is not None and (c.images or {}).get("avatar"):
            return _ref(api, "character", c.id, c.images["avatar"])
    return None


def _persona_avatar(api, d, chat_settings=None):
    if d.player is None:
        return None
    chosen = ((chat_settings or {}).get("avatars") or {}).get("player") or ""
    name = chosen if chosen and _picture_exists(api, "players", d.player.id, chosen) else \
        (d.player.images or {}).get("avatar")
    return _ref(api, "persona", d.player.id, name)


def _picture_exists(api, folder, def_id, name):
    if not PICTURE.match(name or ""):
        return False
    return os.path.isfile(os.path.join(api.userdata, folder, def_id, "images", name))


# ====================================================================================================== objects
class _MsgCtx:
    """What a Message object needs beyond its row, read once per chat: model siblings, edited ids, ratings, and the
    active path."""

    def __init__(self, api, chat_id):
        db = api.store.db
        self.api = api
        self.chat_id = chat_id
        self._story = False                       # not loaded yet (None: could not be loaded)
        self.models = {}
        for r in db.query("SELECT id, parent_id FROM messages WHERE chat_id=? AND role='model' AND deleted_at IS NULL "
                          "ORDER BY id", (chat_id,)):
            self.models.setdefault(r["parent_id"], []).append(r["id"])
        self.edited = {r[0] for r in db.query(
            "SELECT DISTINCT v.message_id FROM message_versions v JOIN messages m ON m.id=v.message_id "
            "WHERE m.chat_id=?", (chat_id,))}
        self.ratings = {r["message_id"]: {"score": r["score"], "note": r["note"]} for r in db.query(
            "SELECT r.message_id, r.score, r.note FROM ratings r JOIN messages m ON m.id=r.message_id "
            "WHERE m.chat_id=?", (chat_id,))}

    def status_line(self, m):
        """A reply's status line (OOC screen 16): the scene before it, from the saved state up to its parent, as the
        CLI prints it before a reply. "" when the story has no status fields; None for other roles."""
        if m["role"] != "model":
            return None
        if self._story is False:
            try:
                ch = self.api.store.chat(self.chat_id)
                self._story = self.api.core.lib.story(ch["story_id"], allow_draft=True)
            except Exception:
                self._story = None
        if self._story is None:
            return ""
        try:
            store = self.api.store
            parent = m["parent_id"]
            active = {x["id"] for x in store.path(self.chat_id, parent)} if parent is not None else set()
            text = panel_mod.status_line(self._story, store.state(self.chat_id, active=active))
            return text if isinstance(text, str) else ""
        except Exception:                         # a status line never breaks the message list
            return ""

    def versions(self, m):
        if m["role"] != "model":
            return None
        if m["parent_id"] is None:
            return {"index": 0, "count": 1}
        sibs = self.models.get(m["parent_id"], [])
        if m["id"] not in sibs:
            return {"index": 0, "count": max(1, len(sibs))}
        return {"index": sibs.index(m["id"]), "count": len(sibs)}


def _message(m, ctx):
    meta = m.get("meta") or {}
    return {
        "id": m["id"], "chat_id": m["chat_id"], "parent_id": m["parent_id"], "role": m["role"],
        "text": m["raw_text"], "blocks": list(m.get("blocks") or []) if m["role"] in ("model", "note_reply") else [],
        "status": m["status"], "created": iso_time(m["created"]),
        "flags": {"opening": bool(meta.get("opening")), "stopped": bool(meta.get("stopped")),
                  "continued": int(meta.get("continued") or 0), "auto": bool(meta.get("auto")),
                  "edited": m["id"] in ctx.edited},
        "versions": ctx.versions(m),
        "rating": ctx.ratings.get(m["id"]),
        "status_line": ctx.status_line(m),
    }


def _memory(m):
    return {"id": m["id"], "text": m["text"], "known_by": m["known_by"], "importance": m["importance"],
            "pinned": bool(m["pinned"]), "source_message_id": m["source_message_id"], "created": iso_time(m["created"])}


def _note(n):
    return {"number": n["number"], "id": n["id"], "text": n["text"], "origin": n["origin"]}


def _stream_obj(info):
    """API.md "Stream" from StreamManager.info()."""
    sid = info["stream_id"]
    return {"stream_id": sid, "chat_id": info.get("chat_id"), "action": info.get("action"),
            "status": info.get("status"), "position": info.get("position") or 0, "duplicate": False,
            "events_url": f"/v1/streams/{sid}/events"}


def _active_stream(api, chat_id):
    streams = api.streams
    if streams is None:
        return None
    try:
        return streams.active_for_chat(chat_id)
    except Exception:
        return None


def _history(api, chat_id):
    """The active branch, oldest first, with each side-note-only exchange (note_user, then its note_reply) placed
    right after the message it followed. Exchanges after messages on other branches are left out."""
    path = api.store.path(chat_id)
    on = {m["id"] for m in path}
    rows = api.store.db.query("SELECT id, parent_id, role FROM messages WHERE chat_id=? AND deleted_at IS NULL AND "
                              "role IN ('note_user', 'note_reply') ORDER BY id", (chat_id,))
    replies = {}
    for r in rows:
        if r["role"] == "note_reply":
            replies.setdefault(r["parent_id"], []).append(r["id"])
    after = {}
    for r in rows:
        if r["role"] == "note_user" and (r["parent_id"] is None or r["parent_id"] in on):
            after.setdefault(r["parent_id"], []).extend([r["id"]] + replies.get(r["id"], []))
    out = [api.store.message(i) for i in after.get(None, [])]
    for m in path:
        out.append(m)
        out.extend(api.store.message(i) for i in after.get(m["id"], []))
    return out


def _dangling(path):
    """My last story message when it never got a reply (the rule PersistentSession.load uses)."""
    story = [m for m in path if m["role"] in ("user", "model")]
    dangling, i = None, 0
    while i < len(story):
        m = story[i]
        nxt = story[i + 1] if i + 1 < len(story) else None
        if m["role"] == "user" and nxt and nxt["role"] == "model" and nxt["prompt_text"]:
            dangling = None
            i += 2
        else:
            if m["role"] == "user":
                dangling = m
            i += 1
    return dangling["id"] if dangling else None


def _chat_summary(api, chat, cache=None, path=None):
    d = _defs(api, chat, cache)
    path = api.store.path(chat["id"]) if path is None else path
    last = path[-1] if path else None
    status = ""
    if d.story is not None:
        try:
            status = panel_mod.status_line(d.story, api.store.state(chat["id"], active={m["id"] for m in path}))
        except Exception:                 # a status line never breaks the history list
            status = ""
    return {
        "id": chat["id"], "title": chat["title"], "story_id": chat["story_id"],
        "mode": d.story.mode if d.story else None, "persona_id": chat["player_id"], "cover": _cover(api, d),
        "last_message": None if last is None else {"id": last["id"], "role": last["role"],
                                                   "preview": _preview(last["raw_text"]),
                                                   "at": iso_time(last["created"])},
        "status_line": status, "playable": d.playable, "created": iso_time(chat["created"]),
        "updated": iso_time(chat["updated"]), "stream": _active_stream(api, chat["id"]),
    }


def _chat_settings(api, chat, d=None):
    d = d or _defs(api, chat)
    st = api.store.chat_settings(chat["id"])
    locked = d.romance_locked()
    return {
        "length": st["length"], "depth": st["depth"], "writing_style": st["writing_style"],
        "writing_style_text": st["writing_style_text"], "speaker_images": st["speaker_images"],
        "innocence": st["innocence"], "persona_id": st["persona_id"] or chat["player_id"],
        "scenario_id": st["scenario_id"] or "default", "avatars": dict(st["avatars"] or {}),
        "story_innocence": bool(getattr(d.story, "innocence", True)) if d.story else True,
        "romance_locked": locked, "romance_locked_reason": ROMANCE_LOCKED_REASON if locked else None,
    }


def _chat_detail(api, chat):
    d = _defs(api, chat)
    path = api.store.path(chat["id"])
    out = _chat_summary(api, chat, {(chat["story_id"], chat["player_id"]): d}, path)
    st = d.story
    out["settings"] = _chat_settings(api, chat, d)
    out["story"] = {
        "id": chat["story_id"], "title": st.title if st else None, "mode": st.mode if st else None,
        "cover": out["cover"], "player_role": st.player_role if st else "",
        "starting_scenarios": [{"id": x.get("id"), "name": x.get("name") or x.get("id")}
                               for x in (st.starting_scenarios if st else []) if isinstance(x, dict)],
    }
    out["persona"] = {"id": chat["player_id"], "name": d.player.name if d.player else None,
                      "avatar": _persona_avatar(api, d)}
    out["characters"] = [{"id": cid, "name": d.chars[cid].name if cid in d.chars else None,
                          "short_name": d.chars[cid].short_name if cid in d.chars else None}
                         for cid in (st.character_ids if st else [])]
    out["active_message_id"] = chat["active_message_id"]
    out["dangling_user_message_id"] = _dangling(path)
    out["auto_progress"] = bool(api.public_account_settings()["auto_progress"])
    return out


# ====================================================================================================== the chat lock
class _ChatLock:
    """The chat's own lock without opening its session (rename, delete): 409 chat_busy if a reply holds it."""

    def __init__(self, api, chat_id, wait=2.0):
        self.lk = api.sessions.lock(chat_id)
        self.chat_id = chat_id
        self.wait = wait

    def __enter__(self):
        if not self.lk.acquire(timeout=self.wait):
            raise ApiError(409, "chat_busy", "A reply is being written in this chat. Wait for it or stop it first.",
                           {"chat_id": self.chat_id})
        return self

    def __exit__(self, *exc):
        self.lk.release()
        return False


# ====================================================================================================== register
def register(router, api):
    # ------------------------------------------------------------------------------------------ history and chats
    def list_chats(req):
        mode = req.choice_arg("mode", ("story", "character"))
        story_id = req.arg("story_id")
        limit, cursor = parse_paging(req)
        cache = {}
        chats = req.api.store.chats()
        if story_id:
            chats = [c for c in chats if c["story_id"] == story_id]
        if mode:
            chats = [c for c in chats if (_defs(req.api, c, cache).story is not None and
                                          _defs(req.api, c, cache).story.mode == mode)]
        pg = page(chats, limit, cursor)
        pg["items"] = [_chat_summary(req.api, c, cache) for c in pg["items"]]
        return json_response(pg)

    def create_chat(req):
        a = req.api
        data = req.json()
        reject_unknown(data, ("story_id", "persona_id", "scenario_id", "title", "client_message_id"))
        story_id = data.get("story_id")
        if not isinstance(story_id, str) or not STORY_ID.match(story_id):
            raise _invalid("story_id", "story_id must be a story id like sty_ab12")
        persona_id = data.get("persona_id")
        if persona_id is None:
            persona_id = a.public_account_settings()["chat_defaults"].get("persona_id")
            if not persona_id:
                raise _invalid("persona_id", "persona_id is required (no default persona is set)")
        if not isinstance(persona_id, str) or not PERSONA_ID.match(persona_id):
            raise _invalid("persona_id", "persona_id must be a persona id like ply_ab12")
        scenario_id = data.get("scenario_id")
        if scenario_id is not None and (not isinstance(scenario_id, str) or not SCENARIO_ID.match(scenario_id)):
            raise _invalid("scenario_id", "scenario_id must be a starting scenario id like default")
        title = data.get("title")
        if title is not None:
            if not isinstance(title, str) or not title.strip() or len(title.strip()) > MAX_TITLE:
                raise _invalid("title", f"title must be 1 to {MAX_TITLE} characters")
            title = " ".join(title.split())
        cmid = _client_id(data, required=False)
        request = {"story_id": story_id, "persona_id": persona_id, "scenario_id": scenario_id, "title": title}
        digest = _hash("create_chat", request)
        with _create_lock:
            if cmid:
                row = a.db.one("SELECT chat_id, request_hash FROM api_requests WHERE action='create_chat' AND "
                               "client_message_id=? ORDER BY id LIMIT 1", (cmid,))
                if row is not None:
                    if row["request_hash"] != digest:
                        raise ApiError(409, "client_message_id_reused", "This client_message_id was already used "
                                                                        "for a different request.")
                    return json_response({"chat": _chat_detail(a, _chat(a, row["chat_id"]))}, 200)
            chat_id = a.sessions.create(story_id, persona_id, scenario_id)
            if title:
                a.store.rename_chat(chat_id, title)
            if cmid:
                t = time.time()
                with a.db.transaction() as c:
                    c.execute("INSERT INTO api_requests(chat_id, client_message_id, action, request_hash, status, "
                              "created, finished) VALUES (?,?,?,?,?,?,?)",
                              (chat_id, cmid, "create_chat", digest, "done", t, t))
        return json_response({"chat": _chat_detail(a, _chat(a, chat_id))}, 201)

    def get_chat(req):
        return json_response({"chat": _chat_detail(req.api, _chat(req.api, req.params["chat_id"]))})

    def rename_chat(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        data = req.json()
        reject_unknown(data, ("title",))
        require_fields(data, "title")
        title = data["title"]
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > MAX_TITLE:
            raise _invalid("title", f"title must be 1 to {MAX_TITLE} characters")
        with _ChatLock(a, cid):
            a.store.rename_chat(cid, " ".join(title.split()))
        return json_response({"chat": _chat_detail(a, _chat(a, cid))})

    def delete_chat(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        if not req.bool_arg("confirm", False):
            raise ApiError(409, "needs_confirmation", "Deleting a chat needs ?confirm=true.",
                           {"message": "Delete this chat and everything in it for good? This cannot be undone."})
        if _active_stream(a, cid):
            raise ApiError(409, "chat_busy", "A reply is queued or being written in this chat. Stop it first.",
                           {"chat_id": cid})
        with _ChatLock(a, cid):
            a.store.delete_chat(cid)
            a.sessions.forget(cid)
        return no_content()

    def export_chat(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        data = json.dumps(a.store.export_chat(cid), ensure_ascii=False, indent=1, default=str).encode("utf-8")
        return file_response(data, "application/json; charset=utf-8", filename=f"mimir_chat_{cid}.json")

    def import_chat(req):
        a = req.api
        raw = req.body(int(a.api_cfg["max_import_bytes"]))
        if req.content_type not in ("application/json", ""):
            raise ApiError(415, "unsupported_media_type", "Send the chat export as JSON (application/json).")
        if not raw:
            raise ApiError(400, "bad_json", "This request needs the exported chat as its body.")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "bad_json", "The file is not valid JSON.") from None
        if not isinstance(data, dict) or not isinstance(data.get("chat"), dict):
            raise ApiError(422, "import_rejected", "This is not a Mimir chat export. Nothing was imported.")
        ch = data["chat"]
        if not STORY_ID.match(str(ch.get("story_id") or "")) or not PERSONA_ID.match(str(ch.get("player_id") or "")):
            raise ApiError(422, "import_rejected", "The export's story or persona id is not valid. Nothing was "
                                                   "imported.")
        try:
            new_id = a.store.import_chat(data)
        except (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as e:
            msg = str(e) if isinstance(e, ValueError) and not isinstance(e, KeyError) else "the file is damaged"
            raise ApiError(422, "import_rejected", f"The chat could not be imported ({msg}). Nothing was "
                                                   "imported.") from None
        _check_imported_content(a, new_id, data)
        return json_response({"chat": _chat_summary(a, _chat(a, new_id))}, 201)

    router.get("/v1/chats", list_chats)
    router.post("/v1/chats", create_chat)
    router.post("/v1/chats/import", import_chat)
    router.get("/v1/chats/{chat_id:int}", get_chat)
    router.patch("/v1/chats/{chat_id:int}", rename_chat)
    router.delete("/v1/chats/{chat_id:int}", delete_chat)
    router.get("/v1/chats/{chat_id:int}/export", export_chat)

    # ------------------------------------------------------------------------------------------ messages (reading)
    def list_messages(req):
        a, cid = req.api, req.params["chat_id"]
        ch = _chat(a, cid)
        limit, _ = parse_paging(req)
        cur = decode_cursor(req.arg("cursor"))
        before = None
        if cur is not None:
            before = cur.get("b")
            if not isinstance(before, int) or isinstance(before, bool):
                raise ApiError(400, "bad_cursor", "The cursor is not valid. Start again from the first page.")
        items = _history(a, cid)
        if before is None:
            end = len(items)
        else:
            end = next((i for i, m in enumerate(items) if m["id"] == before), None)
            if end is None:               # that message is gone (deleted or another branch): older than its id
                end = sum(1 for m in items if m["id"] < before)
        start = max(0, end - limit)
        chunk = items[start:end]
        ctx = _MsgCtx(a, cid)
        return json_response({"items": [_message(m, ctx) for m in chunk],
                              "next_cursor": encode_cursor({"b": chunk[0]["id"]}) if start > 0 and chunk else None,
                              "active_message_id": ch["active_message_id"], "stream": _active_stream(a, cid)})

    def get_message(req):
        a, cid, mid = req.api, req.params["chat_id"], req.params["message_id"]
        _chat(a, cid)
        m = _live_message(a, cid, mid)
        return json_response({"message": _message(m, _MsgCtx(a, cid))})

    def message_versions(req):
        a, cid, mid = req.api, req.params["chat_id"], req.params["message_id"]
        _chat(a, cid)
        m = _live_message(a, cid, mid)
        active = a.store.active_ids(cid)
        sibs = [x for x in a.store.siblings(mid) if x["role"] == m["role"]]
        return json_response({"items": [{"id": x["id"], "index": k, "preview": _preview(x["raw_text"]),
                                         "active": x["id"] in active} for k, x in enumerate(sibs)]})

    def message_edits(req):
        a, cid, mid = req.api, req.params["chat_id"], req.params["message_id"]
        _chat(a, cid)
        _live_message(a, cid, mid)
        return json_response({"items": [{"text": v["old_text"], "replaced_at": iso_time(v["replaced_at"])}
                                        for v in a.store.versions(mid)]})

    router.get("/v1/chats/{chat_id:int}/messages", list_messages)
    router.get("/v1/chats/{chat_id:int}/messages/{message_id:int}", get_message)
    router.get("/v1/chats/{chat_id:int}/messages/{message_id:int}/versions", message_versions)
    router.get("/v1/chats/{chat_id:int}/messages/{message_id:int}/edits", message_edits)

    # ------------------------------------------------------------------------------------------ actions that write a reply
    def _submit(req, chat_id, action, cmid, run, request, finish=None):
        s = req.api.streams.submit(chat_id, action, cmid, run, request=request, finish=finish)
        return json_response({"stream": s.to_json()}, 200 if s.duplicate else 202)

    def send(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        data = req.json()
        reject_unknown(data, ("text", "client_message_id"))
        text = _text(data)
        cmid = _client_id(data)
        msg = _expand(a, text.strip())
        return _submit(req, cid, "send", cmid, lambda s: s.turn(msg), {"text": text})

    def regenerate(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        data = req.json()
        reject_unknown(data, ("client_message_id",))
        cmid = _client_id(data)
        return _submit(req, cid, "regenerate", cmid, lambda s: s.regenerate(), {})

    def continue_reply(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        data = req.json()
        reject_unknown(data, ("client_message_id", "message_id"))
        cmid = _client_id(data)
        mid = _int_field(data, "message_id", required=False)
        if mid is not None:
            _live_message(a, cid, mid)
        return _submit(req, cid, "continue", cmid, lambda s: s.continue_reply(mid), {"message_id": mid})

    def resume(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        data = req.json()
        reject_unknown(data, ("client_message_id",))
        cmid = _client_id(data)
        return _submit(req, cid, "resume", cmid, lambda s: s.resume_dangling(), {})

    def auto(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        data = req.json()
        reject_unknown(data, ("client_message_id",))
        cmid = _client_id(data)
        _auto_on(a)

        def run(s):
            _auto_on(a)                    # read again when the reply starts (it may have waited in the queue)
            return s.auto_progress()

        return _submit(req, cid, "auto", cmid, run, {})

    def resend(req):
        a, cid, mid = req.api, req.params["chat_id"], req.params["message_id"]
        _chat(a, cid)
        data = req.json()
        reject_unknown(data, ("client_message_id",))
        cmid = _client_id(data)
        _live_message(a, cid, mid)
        return _submit(req, cid, "resend", cmid, lambda s: s.resend(mid), {"message_id": mid})

    def edit(req):
        a, cid, mid = req.api, req.params["chat_id"], req.params["message_id"]
        _chat(a, cid)
        data = req.json()
        reject_unknown(data, ("text", "client_message_id"))
        text = _text(data)
        cmid = _client_id(data)
        m = _live_message(a, cid, mid)
        if m["role"] not in ("user", "model"):
            raise ApiError(400, "bad_request", "Side-note messages cannot be edited. Change the note instead.")

        def run(s):
            s.last_edit = None
            return s.edit_message(mid, text)

        def finish(s, info):
            r = s.last_edit or {}
            return {"message_id": mid, **{k: r.get(k) for k in ("changed", "new_id", "answered")}}

        return _submit(req, cid, "edit", cmid, run, {"message_id": mid, "text": text}, finish)

    router.post("/v1/chats/{chat_id:int}/messages", send)
    router.post("/v1/chats/{chat_id:int}/regenerate", regenerate)
    router.post("/v1/chats/{chat_id:int}/continue", continue_reply)
    router.post("/v1/chats/{chat_id:int}/resume", resume)
    router.post("/v1/chats/{chat_id:int}/auto", auto)
    router.post("/v1/chats/{chat_id:int}/messages/{message_id:int}/resend", resend)
    router.patch("/v1/chats/{chat_id:int}/messages/{message_id:int}", edit)

    # ------------------------------------------------------------------------------------------ other message actions
    def swipe(req):
        a, cid = req.api, req.params["chat_id"]
        data = req.json()
        reject_unknown(data, ("direction", "index"))
        if ("direction" in data) == ("index" in data):
            raise _invalid("direction", "send either direction (next or prev) or index")
        if "direction" in data:
            if data["direction"] not in ("next", "prev"):
                raise _invalid("direction", "direction must be next or prev")
            kw = {"direction": 1 if data["direction"] == "next" else -1}
        else:
            idx = _int_field(data, "index")
            if idx < 0:
                raise _invalid("index", "index must be 0 or more")
            kw = {"index": idx}
        with a.sessions.use(cid) as s:
            r = s.swipe(**kw)
        m = a.store.message(r["message_id"])
        return json_response({"message_id": r["message_id"], "index": r["index"], "count": r["count"],
                              "message": _message(m, _MsgCtx(a, cid))})

    def stop(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        act = _active_stream(a, cid)
        if not act:
            raise ApiError(404, "stream_not_found", "Nothing is being written or waiting in this chat.")
        a.streams.stop_stream(act["stream_id"])
        info = a.streams.info(act["stream_id"]) or {"stream_id": act["stream_id"], "chat_id": cid,
                                                    "status": act.get("status"), "position": 0}
        return json_response({"stream": _stream_obj(info)})

    def delete_message(req):
        a, cid, mid = req.api, req.params["chat_id"], req.params["message_id"]
        scope = req.choice_arg("scope", ("one", "after"), "one")
        confirm = req.bool_arg("confirm", False)
        with a.sessions.use(cid) as s:
            fn = s.delete_one if scope == "one" else s.delete_after
            if not confirm:
                first = fn(mid)
                raise ApiError(409, "needs_confirmation", "Deleting needs ?confirm=true.",
                               {"message": first.get("text") or "Delete this?", "message_id": mid, "scope": scope})
            res = fn(mid, confirmed=True)
        return json_response({"trash_root": res["trash_root"], "ids": list(res["ids"]),
                              "active_message_id": a.store.chat(cid)["active_message_id"]})

    def trash(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        return json_response({"items": [{"trash_root": r["trash_root"], "kind": r["kind"], "role": r["role"],
                                         "count": r["count"], "preview": r["preview"],
                                         "deleted_at": iso_time(r["deleted_at"]),
                                         "expires_at": iso_time(r["expires_at"])} for r in a.store.trash(cid)]})

    def restore(req):
        a, cid, root = req.api, req.params["chat_id"], req.params["trash_root"]
        with a.sessions.use(cid) as s:
            res = s.restore(root)
        return json_response({"ids": list(res["ids"]), "active_message_id": a.store.chat(cid)["active_message_id"]})

    def branch(req):
        a, cid, mid = req.api, req.params["chat_id"], req.params["message_id"]
        with a.sessions.use(cid) as s:
            target = s.branch_from(mid)
        return json_response({"active_message_id": target})

    def switch(req):
        a, cid = req.api, req.params["chat_id"]
        data = req.json()
        reject_unknown(data, ("message_id",))
        mid = _int_field(data, "message_id")
        with a.sessions.use(cid) as s:
            s.switch_to(mid)
        return json_response({"active_message_id": a.store.chat(cid)["active_message_id"]})

    def pin(req):
        a, cid, mid = req.api, req.params["chat_id"], req.params["message_id"]
        data = req.json(required=False)
        reject_unknown(data, ("text",))
        text = data.get("text")
        if text is not None and (not isinstance(text, str) or not text.strip()):
            raise _invalid("text", "text must be some text")
        with a.sessions.use(cid) as s:
            if text is not None:
                _no_minor_romance(s, text)
            mem = s.pin_reply(mid, text)
        return json_response({"memory": _memory(a.store.memory(mem))}, 201)

    def rate(req):
        a, cid, mid = req.api, req.params["chat_id"], req.params["message_id"]
        data = req.json()
        reject_unknown(data, ("score", "note"))
        score = _int_field(data, "score")
        if score not in (1, -1, 0):
            raise _invalid("score", "score must be 1 (thumbs up), -1 (thumbs down) or 0 (remove)")
        note = data.get("note", "")
        if note is None:
            note = ""
        if not isinstance(note, str):
            raise _invalid("note", "note must be text")
        with a.sessions.use(cid) as s:
            r = s.rate(mid, score, note)
        return json_response({"rating": None if r is None else {"score": r["score"], "note": r["note"]}})

    router.post("/v1/chats/{chat_id:int}/swipe", swipe)
    router.post("/v1/chats/{chat_id:int}/stop", stop)
    router.delete("/v1/chats/{chat_id:int}/messages/{message_id:int}", delete_message)
    router.get("/v1/chats/{chat_id:int}/trash", trash)
    router.post("/v1/chats/{chat_id:int}/trash/{trash_root:int}/restore", restore)
    router.post("/v1/chats/{chat_id:int}/messages/{message_id:int}/branch", branch)
    router.post("/v1/chats/{chat_id:int}/switch", switch)
    router.post("/v1/chats/{chat_id:int}/messages/{message_id:int}/pin", pin)
    router.put("/v1/chats/{chat_id:int}/messages/{message_id:int}/rating", rate)

    # ------------------------------------------------------------------------------------------ scene
    def get_panel(req):
        a, cid = req.api, req.params["chat_id"]
        ch = _chat(a, cid)
        mid = req.int_arg("message_id", None, min=1)
        if mid is not None:
            _live_message(a, cid, mid)
        d = _defs(a, ch)
        if d.story is None:
            raise ApiError(409, "not_playable", "This chat's story could not be loaded. Fix it in the library.")
        p = panel_mod.panel_at(a.store, cid, d.story, d.player, d.chars, mid)
        settings = a.store.chat_settings(cid)
        card = []
        for sec in p["card"]:
            sec = dict(sec)
            if sec.get("kind") == "player":
                sec["avatar"] = _persona_avatar(a, d, settings)
            card.append(sec)
        return json_response({"status": p["status"], "card": card})

    def get_speakers(req):
        a, cid = req.api, req.params["chat_id"]
        ch = _chat(a, cid)
        d = _defs(a, ch)
        st = a.store.chat_settings(cid)
        avatars = st.get("avatars") or {}
        speakers = {}
        for cid_, c in d.chars.items():
            folder = os.path.join(a.userdata, "characters", c.id, "images")
            exists = (lambda f: lambda name: os.path.isfile(os.path.join(f, os.path.basename(name))))(folder)
            card = panel_mod.speaker_card(c)
            pics = {}
            for e in expressions.EXPRESSIONS:
                pic = expressions.portrait(c, e, avatars.get(c.id) or "", "character", exists=exists)
                pics[e] = None if pic.get("placeholder") else _ref(a, "character", c.id, pic["image"])
            speakers[cid_] = {"character_id": c.id, "name": card["name"], "short_name": card["short_name"],
                              "affiliation": card["affiliation"], "rank": card["rank"], "pictures": pics}
        return json_response({
            # the chat's own switch AND the account-wide "View Character Scene Image" switch (show_speaker_images)
            "enabled": bool(st.get("speaker_images")) and bool(a.public_account_settings()["show_speaker_images"]),
            "placeholder": a.placeholder_ref(),
            "player": {"name": d.player.name if d.player else None, "avatar": _persona_avatar(a, d, st)},
            "speakers": speakers})

    def _present_obj(a, cid, d):
        st = a.store.state(cid)
        ids = list(d.story.character_ids) if d.story else []
        now = [c for c in (st.get("present") or []) if c in d.chars] if "present" in st else []
        now = now or [c for c in ids]
        name = (lambda c: d.chars[c].short_name if c in d.chars else c)
        return {"present": [{"id": c, "short_name": name(c)} for c in now],
                "away": [{"id": c, "short_name": name(c)} for c in ids if c not in now]}

    def get_present(req):
        a, cid = req.api, req.params["chat_id"]
        ch = _chat(a, cid)
        return json_response(_present_obj(a, cid, _defs(a, ch)))

    def put_present(req):
        a, cid = req.api, req.params["chat_id"]
        data = req.json()
        reject_unknown(data, ("character_ids",))
        require_fields(data, "character_ids")
        ids = data["character_ids"]
        if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
            raise _invalid("character_ids", "character_ids must be a list of at least one character id")
        with a.sessions.use(cid) as s:
            unknown = [x for x in ids if x not in s.chars]
            if unknown:
                raise _invalid("character_ids", f"not in this story: {', '.join(unknown[:5])}")
            s.set_present(list(dict.fromkeys(ids)))
        ch = _chat(a, cid)
        return json_response(_present_obj(a, cid, _defs(a, ch)))

    router.get("/v1/chats/{chat_id:int}/panel", get_panel)
    router.get("/v1/chats/{chat_id:int}/speakers", get_speakers)
    router.get("/v1/chats/{chat_id:int}/present", get_present)
    router.put("/v1/chats/{chat_id:int}/present", put_present)

    # ------------------------------------------------------------------------------------------ chat settings
    def get_chat_settings(req):
        a, cid = req.api, req.params["chat_id"]
        return json_response({"settings": _chat_settings(a, _chat(a, cid))})

    def patch_chat_settings(req):
        a, cid = req.api, req.params["chat_id"]
        ch = _chat(a, cid)
        data = req.json()
        _forbid_flag(data)
        reject_unknown(data, CHAT_SETTING_KEYS)
        if not data:
            raise ApiError(400, "bad_request", "Send at least one setting to change.")
        changes = dict(data)
        if "writing_style_text" in changes and changes["writing_style_text"] is not None and \
                isinstance(changes["writing_style_text"], str) and len(changes["writing_style_text"]) > MAX_STYLE_TEXT:
            raise ApiError(400, "invalid_setting", f"writing_style_text can be at most {MAX_STYLE_TEXT} characters")
        with a.sessions.use(cid) as s:
            if "avatars" in changes:
                changes["avatars"] = _check_avatars(a, ch, s, changes["avatars"])
            try:
                s.set_settings(**changes)
            except ValueError as e:
                raise _settings_error(e) from None
        return json_response({"settings": _chat_settings(a, _chat(a, cid))})

    router.get("/v1/chats/{chat_id:int}/settings", get_chat_settings)
    router.patch("/v1/chats/{chat_id:int}/settings", patch_chat_settings)

    # ------------------------------------------------------------------------------------------ account settings
    def get_settings(req):
        return json_response({"settings": req.api.public_account_settings()})

    def patch_settings(req):
        a = req.api
        data = req.json()
        _forbid_flag(data)
        if "schema_version" in data:
            raise ApiError(403, "forbidden_setting", "schema_version cannot be changed. Nothing was saved.")
        reject_unknown(data, ("slash_commands", "show_speaker_images", "auto_progress", "clean_font", "chat_defaults"))
        if not data:
            raise ApiError(400, "bad_request", "Send at least one setting to change.")
        with _settings_lock:
            account.save_settings(a.userdata, data)       # SettingsError -> 400 invalid_setting, nothing saved
        return json_response({"settings": a.public_account_settings()})

    def list_slash(req):
        cmds = req.api.public_account_settings()["slash_commands"]
        return json_response({"items": [{"name": k, "text": v} for k, v in sorted(cmds.items())],
                              "builtin": list(account.BUILTIN_COMMANDS)})

    def _slash_name(req):
        name = "/" + req.params["name"]
        if not account.SLASH_RE.match(name):
            raise _invalid("name", "a command name is a lowercase letter, then up to 20 lowercase letters, digits, "
                                   "- or _ (without the /)")
        return name

    def put_slash(req):
        a = req.api
        name = _slash_name(req)
        data = req.json()
        reject_unknown(data, ("text",))
        require_fields(data, "text")
        text = data["text"]
        if not isinstance(text, str):
            raise _invalid("text", "text must be text")
        with _settings_lock:
            cmds = dict(a.public_account_settings()["slash_commands"])
            cmds[name] = text
            saved = account.save_settings(a.userdata, {"slash_commands": cmds})
        return json_response({"item": {"name": name, "text": saved["slash_commands"][name]}})

    def delete_slash(req):
        a = req.api
        name = _slash_name(req)
        with _settings_lock:
            cmds = dict(a.public_account_settings()["slash_commands"])
            if name not in cmds:
                raise ApiError(404, "not_found", f"There is no slash command {name}.")
            del cmds[name]
            account.save_settings(a.userdata, {"slash_commands": cmds})
        return no_content()

    router.get("/v1/settings", get_settings)
    router.patch("/v1/settings", patch_settings)
    router.get("/v1/settings/slash-commands", list_slash)
    router.put("/v1/settings/slash-commands/{name}", put_slash)
    router.delete("/v1/settings/slash-commands/{name}", delete_slash)

    # ------------------------------------------------------------------------------------------ notes
    def list_notes(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        notes = [{"number": i, "id": r["id"], "text": r["text"], "origin": r["origin"]}
                 for i, r in enumerate(a.store.side_notes(cid), 1)]
        once = a.store.state(cid).get("once_notes") or []
        return json_response({"items": notes, "once": [str(x) for x in once]})

    def _find_note(s, note_id):
        n = next((x for x in s.notes() if x["id"] == note_id), None)
        if n is None:
            raise ApiError(404, "not_found", f"Note {note_id} is not active in this chat.")
        return n

    def add_note(req):
        a, cid = req.api, req.params["chat_id"]
        data = req.json()
        reject_unknown(data, ("text",))
        text = _text(data, max_len=MAX_TEXT)
        with a.sessions.use(cid) as s:
            nid = s.add_user_note(text)
            n = _find_note(s, nid)
        return json_response({"note": _note(n)}, 201)

    def edit_note(req):
        a, cid, nid = req.api, req.params["chat_id"], req.params["note_id"]
        data = req.json()
        reject_unknown(data, ("text",))
        text = _text(data, max_len=MAX_TEXT)
        with a.sessions.use(cid) as s:
            _find_note(s, nid)
            s.edit_note(nid, text)
            n = _find_note(s, nid)
        return json_response({"note": _note(n)})

    def delete_note(req):
        a, cid, nid = req.api, req.params["chat_id"], req.params["note_id"]
        with a.sessions.use(cid) as s:
            _find_note(s, nid)
            s.remove_note(nid)
        return no_content()

    router.get("/v1/chats/{chat_id:int}/notes", list_notes)
    router.post("/v1/chats/{chat_id:int}/notes", add_note)
    router.patch("/v1/chats/{chat_id:int}/notes/{note_id:int}", edit_note)
    router.delete("/v1/chats/{chat_id:int}/notes/{note_id:int}", delete_note)

    # ------------------------------------------------------------------------------------------ memories
    def list_memories(req):
        a, cid = req.api, req.params["chat_id"]
        _chat(a, cid)
        limit, cursor = parse_paging(req)
        pg = page(a.store.memories(cid), limit, cursor)
        pg["items"] = [_memory(m) for m in pg["items"]]
        return json_response(pg)

    def add_memory(req):
        a, cid = req.api, req.params["chat_id"]
        data = req.json()
        reject_unknown(data, ("text", "known_by", "pinned", "importance"))
        text = _memory_text(data)
        pinned = data.get("pinned", False)
        if not isinstance(pinned, bool):
            raise _invalid("pinned", "pinned must be true or false")
        importance = data.get("importance", 3)
        if not isinstance(importance, int) or isinstance(importance, bool) or not 1 <= importance <= 5:
            raise _invalid("importance", "importance must be a whole number from 1 to 5")
        known_by = data.get("known_by", "everyone")
        with a.sessions.use(cid) as s:
            if known_by != "everyone":
                if not isinstance(known_by, list) or not all(isinstance(x, str) for x in known_by):
                    raise _invalid("known_by", 'known_by must be "everyone" or a list of character ids')
                unknown = [x for x in known_by if x not in s.story.character_ids]
                if unknown:
                    raise _invalid("known_by", f"not in this story: {', '.join(unknown[:5])}")
                known_by = list(dict.fromkeys(known_by))
            _no_minor_romance(s, text)
            mem = s.memory_add(text, known_by=known_by, pinned=pinned, importance=importance)
        return json_response({"memory": _memory(a.store.memory(mem))}, 201)

    def edit_memory(req):
        a, cid, mem = req.api, req.params["chat_id"], req.params["memory_id"]
        data = req.json()
        reject_unknown(data, ("text", "pinned"))
        if not data:
            raise ApiError(400, "bad_request", "Send text or pinned to change.")
        text = _memory_text(data) if "text" in data else None
        pinned = data.get("pinned")
        if "pinned" in data and not isinstance(pinned, bool):
            raise _invalid("pinned", "pinned must be true or false")
        with a.sessions.use(cid) as s:
            s._own(mem)                               # KeyError -> 404 when the memory is not in this chat
            if text is not None:
                _no_minor_romance(s, text)
                s.memory_edit(mem, text)
            if pinned is not None:
                s.memory_pin(mem, pinned)
        return json_response({"memory": _memory(a.store.memory(mem))})

    def delete_memory(req):
        a, cid, mem = req.api, req.params["chat_id"], req.params["memory_id"]
        with a.sessions.use(cid) as s:
            s.memory_delete(mem)
        return no_content()

    router.get("/v1/chats/{chat_id:int}/memories", list_memories)
    router.post("/v1/chats/{chat_id:int}/memories", add_memory)
    router.patch("/v1/chats/{chat_id:int}/memories/{memory_id:int}", edit_memory)
    router.delete("/v1/chats/{chat_id:int}/memories/{memory_id:int}", delete_memory)


# ====================================================================================================== helpers used above
def _hash(action, request):
    raw = json.dumps({"action": action, "request": request}, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _expand(api, text):
    """My own slash command -> its text (read fresh each time). Any other leading /word: 400 unknown_command."""
    cmds = api.public_account_settings()["slash_commands"]
    out, expanded = chat_cli.expand_slash(text, cmds)
    if not expanded:
        first = text.split(maxsplit=1)[0] if text.split() else ""
        if account.SLASH_RE.match(first):
            raise ApiError(400, "unknown_command", f"{first} is not one of your slash commands.",
                           {"command": first})
    return out


def _auto_on(api):
    if not api.public_account_settings()["auto_progress"]:
        raise ApiError(403, "auto_progress_off", "Auto progress is off. Turn it on in the settings first.")


def _imported_texts(data):
    """Every piece of text an exported chat would store: messages (and their old versions), memories, side notes,
    summaries and relationship words."""
    def rows(key):
        v = data.get(key)
        return [r for r in v if isinstance(r, dict)] if isinstance(v, list) else []

    for r in rows("messages"):
        yield r.get("raw_text")
    for r in rows("message_versions"):
        yield r.get("old_text")
    for key in ("memories", "side_notes", "summaries"):
        for r in rows(key):
            yield r.get("text")
    for r in rows("relationships"):
        for k in ("mood", "label", "reason"):
            yield r.get(k)


def _check_imported_content(api, chat_id, data):
    """The content rules apply to imports as to everything else (CLAUDE.md: enforced in the engine as well as the
    model, and kept out of all data). When someone in the imported chat's story is under 18 (content level "none"),
    a chat holding romantic or sexual text anywhere (messages, memories, side notes, summaries, relationship words)
    is refused and removed again: 422 import_rejected. A chat whose story cannot be loaded now is kept; its notes and
    memories are still filtered when a prompt is built."""
    try:
        with api.sessions.use(chat_id) as s:
            minors = s.minors_present()
    except ApiError:
        return
    if not minors:
        return
    bad = any(isinstance(t, str) and t and safety.sexual_or_romantic(t, ignore_negated=True)
              for t in _imported_texts(data))
    if not bad:
        return
    with _ChatLock(api, chat_id):
        api.store.delete_chat(chat_id)
        api.sessions.forget(chat_id)
    raise ApiError(422, "import_rejected", "Someone in this story is under 18, and the export has romantic or sexual "
                                           "text in it. Nothing was imported.")


def _no_minor_romance(sess, text):
    if sess.minors_present() and safety.sexual_or_romantic(text, ignore_negated=True):
        raise ApiError(400, "bad_request", safety.MINOR_REFUSAL)


def _memory_text(data):
    v = data.get("text")
    if not isinstance(v, str) or not v.strip():
        raise _invalid("text", "text must be some text")
    v = " ".join(v.split())
    if len(v) > MAX_MEMORY:
        raise _invalid("text", f"a memory can be at most {MAX_MEMORY} characters")
    return v


def _check_avatars(api, chat, sess, value):
    """Merge avatar choices into the chat's current ones. Keys: player or a character of this story. Values: a
    picture that persona or character already has, or "" / null for the default picture."""
    if not isinstance(value, dict):
        raise ApiError(400, "invalid_setting", "avatars must map player or a character id to a picture name")
    out = dict(sess.settings().get("avatars") or {})
    for k, v in value.items():
        if v is None:
            v = ""
        if not isinstance(v, str) or (v and not PICTURE.match(v)):
            raise ApiError(400, "invalid_setting", f"avatars: {v!r} is not a picture name like img_0123456789ab.png")
        if k == "player":
            folder, def_id = "players", chat["player_id"]
        elif isinstance(k, str) and CHAR_ID.match(k) and k in sess.chars:
            folder, def_id = "characters", k
        else:
            raise ApiError(400, "invalid_setting", f"avatars: {k!r} is not player or a character in this story")
        if v and not _picture_exists(api, folder, def_id, v):
            raise ApiError(400, "invalid_setting", f"avatars: {v} is not one of that "
                                                   f"{'persona' if k == 'player' else 'character'}'s pictures")
        out[k] = v
    return out
