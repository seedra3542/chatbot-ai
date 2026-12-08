"""Library endpoints (API.md, "Titles", "Pictures", "Library"). Owner: LIBRARY.

Covers: characters, personas, stories and lore (create, read, edit, ready/draft, duplicate, archive, restore,
delete, import, export, tags, starting scenarios), pictures (upload as a raw image body, use, remove, fetch with
thumbnails, placeholder), My Titles list with filters, recently played, search with recent searches, favorites,
drafts, the childlike review list.

Uses: api.catalog (server/library/catalog.Catalog), api.db (read-only queries on chats for recently played; the
favorites and recent_searches tables of schema 4 through server/library/prefs.py), api.picture_ref() /
api.placeholder_ref() for every picture in a response (never a file path), server/api/http.py helpers.

Rules: paths are built from ids only; picture names must match img_<12 hex>.png; uploads go through
server/library/images.decode (PNG/JPEG/WebP, 10 MB, 4096 px, verified, re-encoded, metadata removed) and are
scaled down to at most [api] max_stored_px on the longest side (imports through the API too); thumbnails are cached
under userdata/cache/thumbs/<definition id>/<picture stem>_<px>.webp. Search words are never logged.

Every change to a definition file runs under one module lock, so two requests never interleave a read-modify-write.
"""
import os
import shutil
import tempfile
import threading

from ..engine.models import DefinitionError
from ..library import catalog as catmod
from ..library import images as imgs
from ..library import prefs, thumbs
from .http import (ApiError, Response, file_response, iso_time, json_response, no_content, page,
                   parse_paging, reject_unknown, require_fields)

KINDS_PATH = {"stories": "story", "characters": "character", "personas": "persona"}
TITLE_KINDS = ("story", "character", "persona")
PREFIX = {"story": "sty_", "character": "chr_", "persona": "ply_", "lore": "lor_"}
UPLOAD_TYPES = ("image/png", "image/jpeg", "image/webp")
IMPORT_TYPES = {"application/zip": ".zip", "application/x-zip-compressed": ".zip", "application/json": ".json"}
SIZES = ("thumb", "medium", "full")
LORE_FIELDS = ("id", "story_id", "title", "keywords", "text", "always_on", "known_by", "enabled", "archived")
PICTURE_CACHE = "private, max-age=86400"
DEFAULT_SLOT = {"character": "avatar", "persona": "avatar", "story": "cover"}

_lock = threading.RLock()          # every definition write (read-modify-write in the catalog) runs under it


# ---------------------------------------------------------------------- small helpers
def _check_def_id(kind, i):
    """404 when the id does not belong to this kind (sty_ for stories, ...)."""
    if not i.startswith(PREFIX[kind]):
        raise ApiError(404, "not_found", f"There is no {kind} {i}.")
    return i


def _confirm(req, message):
    if not req.bool_arg("confirm", False):
        raise ApiError(409, "needs_confirmation", message, {"message": message})


def _thumb_root(api):
    return os.path.join(api.userdata, "cache", "thumbs")


def _name_of(kind, d):
    return d.get("title", "") if kind == "story" else d.get("name", "")


def _childlike(kind, d):
    try:
        return list(catmod._DEF[kind][3].from_dict(d, allow_draft=True).childlike)
    except DefinitionError:
        return catmod.childlike_flags([v for v in d.values() if isinstance(v, str)])


class _View:
    """Builds TitleSummary / TitleDetail for one request (caches favorites and character reads)."""

    def __init__(self, api):
        self.api = api
        self.cat = api.catalog
        self._favs = None
        self._chars = {}

    @property
    def favs(self):
        if self._favs is None:
            self._favs = prefs.favorite_keys(self.api.db)
        return self._favs

    def char(self, cid):
        if cid not in self._chars:
            try:
                self._chars[cid] = self.cat.get("character", cid)
            except (OSError, ValueError):
                self._chars[cid] = None
        return self._chars[cid]

    def picture(self, kind, d):
        api = self.api
        im = d.get("images") if isinstance(d.get("images"), dict) else {}
        if kind == "story":
            if im.get("cover"):
                return api.picture_ref("story", d["id"], im["cover"])
            if d.get("mode") == "character" and d.get("character_ids"):
                c = self.char(d["character_ids"][0])
                if c:
                    return self.picture("character", c)
            return None
        name = im.get("avatar") or ""
        if not name and kind == "character":
            name = (im.get("expressions") or {}).get("neutral") or ""
        return api.picture_ref(kind, d["id"], name) if name else None

    def summary(self, kind, d):
        return {"kind": kind, "id": d["id"], "name": _name_of(kind, d) or "",
                "short_name": d.get("short_name", "") if kind == "character" else "",
                "mode": d.get("mode") if kind == "story" else None,
                "status": d.get("status", "draft"), "archived": bool(d.get("archived")),
                "tags": list(d.get("tags", [])),
                "short_description": d.get("short_description", d.get("description", "")) or "",
                "missing": self.cat._missing(kind, d),
                "picture": self.picture(kind, d),
                "favorite": (kind, d["id"]) in self.favs,
                "created": iso_time(d.get("created")), "updated": iso_time(d.get("updated"))}

    def detail(self, kind, d):
        api = self.api
        out = dict(d)
        out["created"], out["updated"] = iso_time(d.get("created")), iso_time(d.get("updated"))
        im = d.get("images") if isinstance(d.get("images"), dict) else {}
        ex = im.get("expressions") if isinstance(im.get("expressions"), dict) else {}
        out["kind"] = kind
        out["pictures"] = {
            "avatar": api.picture_ref(kind, d["id"], im.get("avatar")) if kind != "story" else None,
            "expressions": {e: api.picture_ref(kind, d["id"], ex.get(e)) for e in ex} if kind == "character" else {},
            "gallery": [api.picture_ref(kind, d["id"], n) for n in im.get("gallery", []) if n]
            if kind == "character" else [],
            "cover": api.picture_ref(kind, d["id"], im.get("cover")) if kind == "story" else None,
        }
        out["missing"] = self.cat._missing(kind, d)
        out["childlike_flags"] = _childlike(kind, d)
        chats, stories = self.cat.in_use(kind, d["id"])
        out["in_use"] = {"chats": sorted(set(chats)), "stories": list(stories)}
        out["favorite"] = (kind, d["id"]) in self.favs
        if kind == "story":
            chars = []
            for cid in d.get("character_ids", []):
                c = self.char(cid)
                if c:
                    chars.append(self.summary("character", c))
            out["characters"] = chars
            out["lore_count"] = sum(1 for e in self.cat.lore_entries(d["id"]) if not e["archived"])
        return out


def _get_def(api, kind, i):
    _check_def_id(kind, i)
    return api.catalog.get(kind, i)


def _item(api, kind, i, status=200, **extra):
    v = _View(api)
    return json_response({"item": v.detail(kind, api.catalog.get(kind, i)), **extra}, status)


def _lore_json(e):
    return {k: e.get(k) for k in LORE_FIELDS}


# ---------------------------------------------------------------------- titles
def _list_titles(req):
    api = req.api
    limit, cursor = parse_paging(req)
    kind = req.choice_arg("kind", TITLE_KINDS)
    mode = req.choice_arg("mode", ("story", "character"))
    status = req.choice_arg("status", ("ready", "draft"))
    archived = req.choice_arg("archived", ("false", "true", "only"), "false")
    tag = (req.arg("tag") or "").strip().lower()
    sort = req.choice_arg("sort", ("updated", "name"), "updated")
    rows = []
    for k in ([kind] if kind else list(TITLE_KINDS)):
        for i, d, err in api.catalog.definitions(k):
            if d is None:
                continue
            if archived == "false" and d.get("archived"):
                continue
            if archived == "only" and not d.get("archived"):
                continue
            if status and d.get("status") != status:
                continue
            if mode and (k != "story" or d.get("mode") != mode):
                continue
            if tag and tag not in [t.lower() for t in d.get("tags", [])]:
                continue
            rows.append((k, d))
    if sort == "name":
        rows.sort(key=lambda r: ((_name_of(*r) or "").lower(), r[1]["id"]))
    else:
        rows.sort(key=lambda r: (iso_time(r[1].get("updated")) or "", r[1]["id"]), reverse=True)
    res = page(rows, limit, cursor)
    v = _View(api)
    res["items"] = [v.summary(k, d) for k, d in res["items"]]
    return json_response(res)


def _create(kind):
    def h(req):
        api = req.api
        data = req.json()
        reject_unknown(data, catmod.EDITABLE[kind])
        with _lock:
            try:
                i = api.catalog.create(kind, data)
            except catmod.MissingFields:
                # API.md: saved as a draft unless "status": "ready" and nothing is missing
                i = api.catalog.create(kind, {**data, "status": "draft"})
            return _item(api, kind, i, 201)
    return h


def _get(kind):
    def h(req):
        _check_def_id(kind, req.params["id"])
        return _item(req.api, kind, req.params["id"])
    return h


def _patch(kind):
    def h(req):
        api, i = req.api, _check_def_id(kind, req.params["id"])
        data = req.json()
        reject_unknown(data, catmod.EDITABLE[kind])
        with _lock:
            api.catalog.update(kind, i, data)
            return _item(api, kind, i)
    return h


def _set_status(kind):
    def h(req):
        api, i = req.api, _check_def_id(kind, req.params["id"])
        data = req.json()
        reject_unknown(data, ("status",))
        require_fields(data, "status")
        if data["status"] not in ("ready", "draft"):
            raise ApiError(400, "invalid_field", "status must be ready or draft", {"field": "status"})
        with _lock:
            api.catalog.set_status(kind, i, data["status"])
            return _item(api, kind, i)
    return h


def _duplicate(kind):
    def h(req):
        api, i = req.api, _check_def_id(kind, req.params["id"])
        req.json(required=False)
        with _lock:
            ni = api.catalog.duplicate(kind, i)
            return _item(api, kind, ni, 201)
    return h


def _archive(kind, on):
    def h(req):
        api, i = req.api, _check_def_id(kind, req.params["id"])
        req.json(required=False)
        with _lock:
            (api.catalog.archive if on else api.catalog.restore)(kind, i)
            return _item(api, kind, i)
    return h


def _delete(kind):
    def h(req):
        api, i = req.api, _check_def_id(kind, req.params["id"])
        d = api.catalog.get(kind, i)                       # 404 before asking for confirmation
        _confirm(req, f"Delete {_name_of(kind, d) or i} for good? This cannot be undone.")
        with _lock:
            api.catalog.delete(kind, i)
        prefs.forget_title(api.db, kind, i)
        thumbs.drop(_thumb_root(api), i)
        return no_content()
    return h


def _export(kind):
    def h(req):
        api, i = req.api, _check_def_id(kind, req.params["id"])
        fmt = req.choice_arg("format", ("zip", "json"), "zip")
        with_chars = req.bool_arg("with_characters", False)
        if with_chars and kind != "story":
            raise ApiError(400, "invalid_field", "with_characters is only for stories", {"field": "with_characters"})
        api.catalog.get(kind, i)
        tmp = tempfile.mkdtemp(prefix="mimir_export_")
        try:
            dest = os.path.join(tmp, f"{i}.{fmt}")
            with _lock:
                api.catalog.export(kind, i, dest, with_characters=with_chars)
            with open(dest, "rb") as f:
                data = f.read()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        ctype = "application/zip" if fmt == "zip" else "application/json"
        return file_response(data, ctype, filename=f"{i}.{fmt}")
    return h


def _import(req):
    api = req.api
    ext = IMPORT_TYPES.get(req.content_type)
    if ext is None:
        raise ApiError(415, "unsupported_media_type", "Send the .zip as application/zip or the .json as "
                                                       "application/json.")
    kind = req.choice_arg("kind", ("story", "character", "persona", "lore"))
    story_id = req.arg("story_id") or None
    if story_id is not None and not (story_id.startswith("sty_") and catmod.ID_RE.match(story_id)):
        raise ApiError(400, "invalid_field", "story_id must be a story id (sty_...)", {"field": "story_id"})
    if kind == "lore" and not story_id:
        raise ApiError(400, "invalid_field", "a lore import needs story_id", {"field": "story_id"})
    if story_id:
        api.catalog.get("story", story_id)                  # 404 for an unknown story
    data = req.body(int(api.api_cfg["max_import_bytes"]))
    if not data:
        raise ApiError(400, "bad_request", "The file is empty.")
    fd, path = tempfile.mkstemp(prefix="mimir_import_", suffix=ext)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        with _lock:
            result = api.catalog.import_file(path, story_id=story_id, kind=kind)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return json_response({"result": result}, 201)


# ---------------------------------------------------------------------- lore
def _story_param(req):
    return _check_def_id("story", req.params["id"])


def _lore_param(req):
    return _check_def_id("lore", req.params["lore_id"])


def _lore_list(req):
    api, sid = req.api, _story_param(req)
    archived = req.choice_arg("archived", ("false", "true", "only"), "false")
    items = []
    for e in api.catalog.lore_entries(sid):
        if archived == "false" and e["archived"] or archived == "only" and not e["archived"]:
            continue
        items.append(_lore_json(e))
    return json_response({"items": items})


def _lore_create(req):
    api, sid = req.api, _story_param(req)
    data = req.json()
    reject_unknown(data, catmod.EDITABLE["lore"])
    with _lock:
        lid = api.catalog.create("lore", data, story_id=sid)
        return json_response({"item": _lore_json(api.catalog.get("lore", lid, story_id=sid))}, 201)


def _lore_get(req):
    api, sid, lid = req.api, _story_param(req), _lore_param(req)
    return json_response({"item": _lore_json(api.catalog.get("lore", lid, story_id=sid))})


def _lore_patch(req):
    api, sid, lid = req.api, _story_param(req), _lore_param(req)
    data = req.json()
    reject_unknown(data, catmod.EDITABLE["lore"])
    with _lock:
        return json_response({"item": _lore_json(api.catalog.update("lore", lid, data, story_id=sid))})


def _lore_action(action):
    def h(req):
        api, sid, lid = req.api, _story_param(req), _lore_param(req)
        req.json(required=False)
        with _lock:
            if action == "duplicate":
                nid = api.catalog.duplicate("lore", lid, story_id=sid)
                return json_response({"item": _lore_json(api.catalog.get("lore", nid, story_id=sid))}, 201)
            getattr(api.catalog, action)("lore", lid, story_id=sid)
            return json_response({"item": _lore_json(api.catalog.get("lore", lid, story_id=sid))})
    return h


def _lore_delete(req):
    api, sid, lid = req.api, _story_param(req), _lore_param(req)
    e = api.catalog.get("lore", lid, story_id=sid)
    _confirm(req, f"Delete the lore entry {e.get('title') or lid} for good? This cannot be undone.")
    with _lock:
        api.catalog.delete("lore", lid, story_id=sid)
    return no_content()


# ---------------------------------------------------------------------- pictures
def _slot(kind, slot):
    if slot not in imgs.SLOTS[kind]:
        raise ApiError(400, "invalid_field", f"A {kind} has no picture slot {slot!r}. Use one of: "
                                             f"{', '.join(imgs.SLOTS[kind])}.", {"field": "slot"})
    return slot


def _upload(kind):
    def h(req):
        api, i = req.api, _check_def_id(kind, req.params["id"])
        slot = _slot(kind, req.arg("slot") or DEFAULT_SLOT[kind])
        if req.content_type not in UPLOAD_TYPES:
            raise ApiError(415, "unsupported_media_type", "Send the picture as image/png, image/jpeg or image/webp.")
        api.catalog.get(kind, i)                               # 404 before reading the body
        data = req.body(int(api.api_cfg["max_image_bytes"]))
        if not data:
            raise ApiError(422, "bad_image", "The picture is empty.")
        with _lock:
            name = api.catalog.add_picture(kind, i, data, slot)
            return _item(api, kind, i, 201, picture=api.picture_ref(kind, i, name))
    return h


def _use_picture(kind):
    def h(req):
        api, i = req.api, _check_def_id(kind, req.params["id"])
        slot = _slot(kind, req.params["slot"])
        data = req.json()
        reject_unknown(data, ("name",))
        require_fields(data, "name")
        if not isinstance(data["name"], str) or not imgs.IMG_NAME_RE.match(data["name"]):
            raise ApiError(400, "invalid_field", "name must be a picture name like img_<12 hex>.png",
                           {"field": "name"})
        with _lock:
            api.catalog.use_picture(kind, i, data["name"], slot)
            return _item(api, kind, i)
    return h


def _remove_picture(kind):
    def h(req):
        api, i = req.api, _check_def_id(kind, req.params["id"])
        slot = _slot(kind, req.params["slot"])
        name = req.arg("name") or None
        if name is not None and not imgs.IMG_NAME_RE.match(name):
            raise ApiError(400, "invalid_field", "name must be a picture name like img_<12 hex>.png",
                           {"field": "name"})
        with _lock:
            removed = api.catalog.remove_picture(kind, i, slot, name)
        if removed:
            thumbs.drop(_thumb_root(api), i, removed)
        return _item(api, kind, i, removed=removed)
    return h


def _picture_answer(req, data, ctype, etag):
    inm = req.headers.get("If-None-Match") or ""
    headers = {"Cache-Control": PICTURE_CACHE, "ETag": f'"{etag}"'}
    if inm and (inm.strip() == "*" or f'"{etag}"' in inm):
        return Response(304, b"", headers)
    return file_response(data, ctype, cache=PICTURE_CACHE, etag=etag)


def _get_picture(req):
    api = req.api
    kind, i, name = req.params["kind"], req.params["def_id"], req.params["name"]
    if kind not in TITLE_KINDS or not i.startswith(PREFIX[kind]):
        raise ApiError(404, "not_found", "There is no such picture.")
    size = req.choice_arg("size", SIZES, "full")
    path = os.path.join(api.catalog.dir(kind, i), "images", name)
    if not os.path.isfile(path):
        raise ApiError(404, "not_found", "There is no such picture.")
    if size == "full":
        with open(path, "rb") as f:
            return _picture_answer(req, f.read(), "image/png", f"{name}:full")
    px = int(api.api_cfg["thumb_px"] if size == "thumb" else api.api_cfg["medium_px"])
    data = thumbs.thumbnail(path, _thumb_root(api), i, name, px)
    return _picture_answer(req, data, "image/webp", f"{name}:{size}")


def _placeholder(req):
    api = req.api
    size = req.choice_arg("size", SIZES, "full")
    px = {"thumb": int(api.api_cfg["thumb_px"]), "medium": int(api.api_cfg["medium_px"]), "full": 1024}[size]
    return _picture_answer(req, thumbs.placeholder_png(px), "image/png", f"placeholder:{size}:{px}")


# ---------------------------------------------------------------------- library lists
def _recent(req):
    api = req.api
    limit, cursor = parse_paging(req)
    mode = req.choice_arg("mode", ("story", "character"))
    rows = api.db.query("SELECT story_id, MAX(updated) AS last, id FROM chats GROUP BY story_id "
                        "ORDER BY last DESC, story_id")
    v = _View(api)
    items = []
    for sid, last, chat_id in rows:
        try:
            d = api.catalog.get("story", sid)
        except (OSError, ValueError):
            continue                                   # the story is gone or cannot be read
        if d.get("archived") or (mode and d.get("mode") != mode):
            continue
        items.append((d, last, chat_id))
    res = page(items, limit, cursor)
    res["items"] = [{**v.summary("story", d), "last_played": iso_time(last), "last_chat_id": chat_id}
                    for d, last, chat_id in res["items"]]
    return json_response(res)


def _search(req):
    api = req.api
    limit, cursor = parse_paging(req)
    q = prefs.normalize_query(req.arg("q"))
    if not q:
        raise ApiError(400, "invalid_field", "Type something to search for.", {"field": "q"})
    kind = req.choice_arg("kind", TITLE_KINDS)
    record = req.bool_arg("record", True)
    hits = []
    for k in ([kind] if kind else list(TITLE_KINDS)):
        hits += api.catalog.search(q, kind=k)
    hits.sort(key=lambda r: (-r["score"], (r.get("name") or "").lower(), r["id"]))
    if record and cursor is None:                      # the first page records it, later pages do not again
        prefs.record_search(api.db, q, int(api.api_cfg["recent_searches_kept"]))
    res = page(hits, limit, cursor)
    v = _View(api)
    items = []
    for hit in res["items"]:
        try:
            d = api.catalog.get(hit["kind"], hit["id"])
        except (OSError, ValueError):
            continue
        items.append({**v.summary(hit["kind"], d), "score": hit["score"]})
    res["items"] = items
    return json_response(res)


def _recent_searches(req):
    api = req.api
    rows = prefs.recent_searches(api.db, int(api.api_cfg["recent_searches_kept"]))
    return json_response({"items": [{"id": r["id"], "query": r["query"], "at": iso_time(r["created"])}
                                    for r in rows]})


def _delete_search(req):
    if not prefs.delete_search(req.api.db, req.params["search_id"]):
        raise ApiError(404, "not_found", "There is no such recent search.")
    return no_content()


def _clear_searches(req):
    prefs.clear_searches(req.api.db)
    return no_content()


def _favorites(req):
    api = req.api
    limit, cursor = parse_paging(req)
    kind = req.choice_arg("kind", TITLE_KINDS)
    rows = []
    for f in prefs.favorites(api.db, kind):
        if f["kind"] not in TITLE_KINDS:
            continue
        try:
            d = api.catalog.get(f["kind"], f["title_id"])
        except (OSError, ValueError):
            continue                                    # a title that no longer exists is skipped
        rows.append((f["kind"], d, f["created"]))
    res = page(rows, limit, cursor)
    v = _View(api)
    res["items"] = [{**v.summary(k, d), "favorited_at": iso_time(t)} for k, d, t in res["items"]]
    return json_response(res)


def _fav_params(req):
    kind, i = req.params["kind"], req.params["title_id"]
    if kind not in TITLE_KINDS:
        raise ApiError(404, "not_found", "kind must be story, character or persona.")
    _check_def_id(kind, i)
    return kind, i


def _set_favorite(req):
    kind, i = _fav_params(req)
    req.api.catalog.get(kind, i)                       # 404 for a title that does not exist
    prefs.set_favorite(req.api.db, kind, i)
    return json_response({"favorite": True})


def _unset_favorite(req):
    kind, i = _fav_params(req)
    prefs.unset_favorite(req.api.db, kind, i)
    return no_content()


def _tags(req):
    api = req.api
    kind = req.choice_arg("kind", TITLE_KINDS)
    counts, shown = {}, {}
    for k in ([kind] if kind else list(TITLE_KINDS)):
        for _i, d, _err in api.catalog.definitions(k):
            if d is None or d.get("archived"):
                continue
            for t in d.get("tags", []):
                key = t.lower()
                counts[key] = counts.get(key, 0) + 1
                shown.setdefault(key, t)
    items = sorted(({"tag": shown[k], "count": n} for k, n in counts.items()),
                   key=lambda x: (-x["count"], x["tag"].lower()))
    return json_response({"items": items})


def _review(req):
    items = [{"kind": f["kind"], "id": f["id"], "story_id": f.get("story_id"), "name": f.get("name") or "",
              "phrases": list(f.get("phrases", [])), "age": f.get("age")} for f in req.api.catalog.flagged()]
    return json_response({"items": items})


# ---------------------------------------------------------------------- registration
def register(router, api):
    """Add every library endpoint. Also sets the catalog's stored-picture size limit ([api] max_stored_px)."""
    api.catalog.max_stored_px = int(api.api_cfg.get("max_stored_px", 2048)) or None

    router.get("/v1/titles", _list_titles)
    router.post("/v1/import", _import)
    for plural, kind in KINDS_PATH.items():
        base = f"/v1/{plural}"
        one = base + "/{id:id}"
        router.post(base, _create(kind))
        router.get(one, _get(kind))
        router.patch(one, _patch(kind))
        router.delete(one, _delete(kind))
        router.put(one + "/status", _set_status(kind))
        router.post(one + "/duplicate", _duplicate(kind))
        router.post(one + "/archive", _archive(kind, True))
        router.post(one + "/restore", _archive(kind, False))
        router.get(one + "/export", _export(kind))
        router.post(one + "/pictures", _upload(kind))
        router.put(one + "/pictures/{slot:slot}", _use_picture(kind))
        router.delete(one + "/pictures/{slot:slot}", _remove_picture(kind))

    lore = "/v1/stories/{id:id}/lore"
    router.get(lore, _lore_list)
    router.post(lore, _lore_create)
    router.get(lore + "/{lore_id:id}", _lore_get)
    router.patch(lore + "/{lore_id:id}", _lore_patch)
    router.delete(lore + "/{lore_id:id}", _lore_delete)
    router.post(lore + "/{lore_id:id}/archive", _lore_action("archive"))
    router.post(lore + "/{lore_id:id}/restore", _lore_action("restore"))
    router.post(lore + "/{lore_id:id}/duplicate", _lore_action("duplicate"))

    router.get("/v1/pictures/placeholder", _placeholder, auth="token_or_signature")
    router.get("/v1/pictures/{kind}/{def_id:id}/{name:picture}", _get_picture, auth="token_or_signature")

    router.get("/v1/library/recent", _recent)
    router.get("/v1/library/search", _search)
    router.get("/v1/library/recent-searches", _recent_searches)
    router.delete("/v1/library/recent-searches", _clear_searches)
    router.delete("/v1/library/recent-searches/{search_id:int}", _delete_search)
    router.get("/v1/library/favorites", _favorites)
    router.put("/v1/library/favorites/{kind}/{title_id:id}", _set_favorite)
    router.delete("/v1/library/favorites/{kind}/{title_id:id}", _unset_favorite)
    router.get("/v1/library/tags", _tags)
    router.get("/v1/library/review", _review)
