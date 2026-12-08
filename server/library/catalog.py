"""The definitions catalog: characters, personas, stories and lore entries (STRUCTURE.md, schema 2).

    cat = Catalog(userdata_root, chats_using=callable)

Kinds: "character" (userdata/characters/<id>/character.json), "persona" (userdata/players/<id>/profile.json),
"story" (userdata/stories/<id>/story.json) and "lore" (entries inside a story's lorebook.json).

Operations for every kind: create, get, update, set_status (ready / draft), duplicate, archive, restore, delete, list,
search, export, import_file. Pictures: add_picture, use_picture, remove_picture, picture_path. Review: flagged().

Rules kept here:
- IDs are generated (chr_/ply_/sty_/lor_ + 12 hex) and never change. Paths are built from ids only.
- Drafts can be saved with missing fields. Marking ready fails with MissingFields listing what is missing.
  models.Library (the play loader) refuses drafts and archived titles.
- A definition used by a chat is not deleted: delete() raises InUse so the caller can offer archive instead.
- Every JSON write is atomic and writes schema_version 2. Old (schema 1) files are migrated when loaded.
- Import checks everything before writing anything, gives every item a new id and sends every picture through the
  same checks as an upload. A card without an age imports as a draft; an age is never invented.
- chats_using(kind, id) -> list of chat ids, for kind "story" or "persona". The default reads userdata/mimir.db
  (read-only). Characters are in use through the stories that use them.
- avatars_using(kind, id) -> set of picture names that chats use as this character's or persona's avatar (the chat
  setting "avatars"). The default reads userdata/mimir.db (read-only). A picture is only deleted when no slot and
  no chat uses it.
"""
import copy
import datetime
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import zipfile
import zlib
from pathlib import Path

from ..engine.models import (Character, DefinitionError, EXPRESSIONS, ID_RE, NAME_RE, PANEL_KINDS, PANEL_KEY_RE,
                             PANEL_PLACES, Player, SCHEMA_VERSION, Story, childlike_flags, migrate_character,
                             migrate_lorebook, migrate_player, migrate_story, read_json, write_json_atomic, _version)
from . import images as imgs

KINDS = ("character", "persona", "story", "lore")
_DEF = {  # kind: (folder, file, id prefix, class, migrate)
    "character": ("characters", "character.json", "chr", Character, migrate_character),
    "persona": ("players", "profile.json", "ply", Player, migrate_player),
    "story": ("stories", "story.json", "sty", Story, migrate_story),
}
PREFIX = {"character": "chr", "persona": "ply", "story": "sty", "lore": "lor"}
KIND_OF_PREFIX = {v: k for k, v in PREFIX.items()}

MAX_NAME = 200
MAX_TEXT = 20000
MAX_LIST = 100
MAX_TAG = 60

STR_FIELDS = {
    "character": ("name", "short_name", "gender", "affiliation", "rank", "short_description", "full_description",
                  "appearance", "personality", "speaking_style", "backstory", "goals", "secrets", "greeting"),
    "persona": ("name", "gender", "description", "appearance", "abilities", "skills", "background"),
    "story": ("title", "short_description", "full_description", "setting", "rules", "tone", "player_role"),
    "lore": ("title", "text"),
}
LIST_FIELDS = {"character": ("tags", "example_lines"), "persona": (), "story": ("tags",), "lore": ("keywords",)}
SHORT_FIELDS = ("name", "short_name", "title", "gender", "affiliation", "rank")
EDITABLE = {
    "character": set(STR_FIELDS["character"]) | {"tags", "example_lines", "age", "status"},
    "persona": set(STR_FIELDS["persona"]) | {"age", "status"},
    "story": set(STR_FIELDS["story"]) | {"tags", "mode", "innocence", "character_ids", "player_roles",
                                         "starting_scenarios", "panel_fields", "status"},
    "lore": {"title", "keywords", "text", "always_on", "known_by", "enabled"},
}

# import limits
ZIP_MAX_TOTAL = 50 * 1024 * 1024
ZIP_MAX_ENTRIES = 300
JSON_MAX = 2 * 1024 * 1024
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
_ID = r"[a-z0-9]{4,32}"
_PIC = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}"
ZIP_FILES = [re.compile(p) for p in (
    r"mimir_export\.json", r"(?:character|profile|story|lore|lorebook)\.json", rf"images/{_PIC}",
    rf"characters/chr_{_ID}/character\.json", rf"characters/chr_{_ID}/images/{_PIC}")]
ZIP_DIRS = [re.compile(p) for p in (r"images/", r"characters/", rf"characters/chr_{_ID}/",
                                    rf"characters/chr_{_ID}/images/")]
EXPORT_FORMAT = "mimir-export"


class InUse(DefinitionError):
    """The definition is used by chats (or, for a character, by stories). Offer archive instead."""

    def __init__(self, chat_ids, stories=()):
        self.chat_ids = sorted(set(chat_ids))
        self.stories = list(stories)
        parts = []
        if self.chat_ids:
            parts.append(f"{len(self.chat_ids)} chat(s): {', '.join(map(str, self.chat_ids))}")
        if self.stories:
            parts.append(f"stories: {', '.join(self.stories)}")
        super().__init__("still in use by " + "; ".join(parts) + ". Archive it instead, or remove it from those first")


class MissingFields(DefinitionError):
    def __init__(self, kind, i, missing):
        self.missing = list(missing)
        super().__init__(f"{kind} {i} cannot be marked ready; missing: {', '.join(self.missing)}")


class NotFound(DefinitionError):
    pass


class ImportRejected(DefinitionError):
    """The import file was refused. Nothing was written."""


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def new_id(kind):
    return f"{PREFIX[kind]}_{secrets.token_hex(6)}"


def db_chats_using(userdata):
    """chats_using(kind, id) that reads userdata/mimir.db read-only. kind is "story" or "persona"."""
    path = os.path.join(userdata, "mimir.db")

    def chats_using(kind, i):
        if not os.path.exists(path):
            return []
        col = {"story": "story_id", "persona": "player_id"}.get(kind)
        if col is None:
            return []
        con = sqlite3.connect(Path(os.path.abspath(path)).as_uri() + "?mode=ro", uri=True)
        try:
            return [r[0] for r in con.execute(f"SELECT id FROM chats WHERE {col} = ? ORDER BY id", (i,))]
        finally:
            con.close()
    return chats_using


def db_avatars_using(userdata):
    """avatars_using(kind, id) that reads userdata/mimir.db read-only: the picture names chats picked as the avatar of
    this character (avatars[<chr id>]) or persona (avatars["player"] in chats played with it)."""
    path = os.path.join(userdata, "mimir.db")

    def avatars_using(kind, i):
        if kind not in ("character", "persona") or not os.path.exists(path):
            return set()
        con = sqlite3.connect(Path(os.path.abspath(path)).as_uri() + "?mode=ro", uri=True)
        try:
            try:
                rows = con.execute("SELECT player_id, settings_json FROM chats").fetchall()
            except sqlite3.OperationalError:          # an old database without chat settings
                return set()
        finally:
            con.close()
        out = set()
        for player_id, sj in rows:
            try:
                av = json.loads(sj or "{}").get("avatars")
            except (ValueError, AttributeError):
                continue
            if not isinstance(av, dict):
                continue
            name = av.get(i) if kind == "character" else (av.get("player") if player_id == i else None)
            if isinstance(name, str) and name:
                out.add(name)
        return out
    return avatars_using


# ---------------------------------------------------------------------- field checks
def _check_str(k, v):
    if not isinstance(v, str):
        raise DefinitionError(f"{k} must be text")
    limit = MAX_NAME if k in SHORT_FIELDS else MAX_TEXT
    if len(v) > limit:
        raise DefinitionError(f"{k} is too long ({len(v)} characters; the limit is {limit})")
    return v.strip() if k in SHORT_FIELDS else v


def _check_str_list(k, v, item_max=MAX_TEXT):
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise DefinitionError(f"{k} must be a list of text")
    if len(v) > MAX_LIST:
        raise DefinitionError(f"{k} has too many items (limit {MAX_LIST})")
    for x in v:
        if len(x) > item_max:
            raise DefinitionError(f"an item in {k} is too long (limit {item_max} characters)")
    out = []
    for x in (x.strip() for x in v):
        if x and x not in out:
            out.append(x)
    return out


def _check_age(v):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int):
        raise DefinitionError("age must be a whole number")
    if v < 0 or v > 100000:
        raise DefinitionError(f"impossible age: {v}")
    return v


def _check_bool(k, v):
    if not isinstance(v, bool):
        raise DefinitionError(f"{k} must be true or false")
    return v


def _check_char_ids(k, v):
    if not isinstance(v, list) or not all(isinstance(x, str) and ID_RE.match(x) and x.startswith("chr_") for x in v):
        raise DefinitionError(f"{k} must be a list of character ids (chr_...)")
    out = []
    for x in v:
        if x not in out:
            out.append(x)
    return out


def _check_scenarios(v, char_ids):
    if not isinstance(v, list) or len(v) > 50:
        raise DefinitionError("starting_scenarios must be a list (at most 50)")
    seen, out = set(), []
    for s in v:
        if not isinstance(s, dict):
            raise DefinitionError("each starting scenario must be a mapping")
        sid = s.get("id")
        if not isinstance(sid, str) or not re.fullmatch(r"[a-z0-9_]{1,32}", sid) or sid in seen:
            raise DefinitionError(f"starting scenario id {sid!r} must be unique, lowercase letters, digits or _")
        seen.add(sid)
        name = _check_str("name", s.get("name", sid))[:MAX_NAME] or sid
        text = _check_str("text", s.get("text", ""))
        present = _check_char_ids("present", s.get("present", []))
        bad = [c for c in present if c not in char_ids]
        if bad:
            raise DefinitionError(f"scenario {sid}: present lists characters not in the story: {', '.join(bad)}")
        state = s.get("state", {})
        if not isinstance(state, dict) or not all(
                isinstance(a, str) and (isinstance(b, str) or (isinstance(b, list) and all(isinstance(y, str)
                                                                                         for y in b)))
                for a, b in state.items()):
            raise DefinitionError(f"scenario {sid}: state must map names to text or lists of text")
        out.append({"id": sid, "name": name, "text": text, "present": present, "state": state})
    if "default" not in seen:
        out.insert(0, {"id": "default", "name": "Default", "text": "", "present": list(char_ids), "state": {}})
    return out


def _check_panel(v):
    if not isinstance(v, list) or len(v) > 50:
        raise DefinitionError("panel_fields must be a list (at most 50)")
    seen, out = set(), []
    for f in v:
        if not isinstance(f, dict) or not isinstance(f.get("key"), str) or not PANEL_KEY_RE.match(f["key"]):
            raise DefinitionError("each panel field needs a key: lowercase letters, digits or _")
        if f["key"] in seen:
            raise DefinitionError(f"panel field key {f['key']!r} is used twice")
        seen.add(f["key"])
        place, kind = f.get("place", "card"), f.get("kind", "text")
        if place not in PANEL_PLACES:
            raise DefinitionError(f"panel field {f['key']}: place must be one of {', '.join(PANEL_PLACES)}")
        if kind not in PANEL_KINDS:
            raise DefinitionError(f"panel field {f['key']}: kind must be one of {', '.join(PANEL_KINDS)}")
        start = f.get("start", "")
        if not (isinstance(start, str) or (isinstance(start, list) and all(isinstance(x, str) for x in start))):
            raise DefinitionError(f"panel field {f['key']}: start must be text or a list of text")
        out.append({"key": f["key"], "label": _check_str("label", f.get("label", f["key"]))[:MAX_NAME] or f["key"],
                    "start": start, "place": place, "kind": kind})
    return out


def _check_known_by(v):
    if v == "everyone":
        return v
    return _check_char_ids("known_by", v)


# ---------------------------------------------------------------------- the catalog
class Catalog:
    def __init__(self, userdata_root, chats_using=None, avatars_using=None):
        self.root = os.path.abspath(userdata_root)
        self.chats_using = chats_using or db_chats_using(self.root)
        self.avatars_using = avatars_using or db_avatars_using(self.root)
        # Phase 5: uploads and imported pictures are scaled down to at most this many px on the longest side
        # (the API sets [api] max_stored_px). None keeps the size (Phase 4 behaviour, the library CLI).
        self.max_stored_px = None

    # ------------------------------------------------------------ paths
    def _kind(self, kind):
        if kind not in KINDS:
            raise DefinitionError(f"unknown kind {kind!r}; use one of: {', '.join(KINDS)}")
        return kind

    def _check_id(self, kind, i):
        if not isinstance(i, str) or not ID_RE.match(i) or not i.startswith(PREFIX[kind] + "_"):
            raise DefinitionError(f"bad {kind} id {i!r}")
        return i

    def dir(self, kind, i):
        """Definition folder, built from the id only, and checked to be inside userdata."""
        folder = _DEF[kind][0]
        self._check_id(kind, i)
        base = os.path.join(self.root, folder)
        p = os.path.abspath(os.path.join(base, i))
        if os.path.dirname(p) != os.path.abspath(base):
            raise DefinitionError(f"bad {kind} id {i!r}")
        return p

    def _file(self, kind, i):
        return os.path.join(self.dir(kind, i), _DEF[kind][1])

    def _ids(self, kind):
        base = os.path.join(self.root, _DEF[kind][0])
        if not os.path.isdir(base):
            return []
        return sorted(n for n in os.listdir(base)
                      if ID_RE.match(n) and n.startswith(PREFIX[kind] + "_")
                      and os.path.isfile(os.path.join(base, n, _DEF[kind][1])))

    # ------------------------------------------------------------ normalising
    def _normalize(self, kind, d):
        """Migrate and check a definition dict. Returns a clean schema 2 dict (drafts allowed)."""
        cls = _DEF[kind][3]
        obj = cls.from_dict(d, allow_draft=True)
        out = obj.to_dict()
        if kind == "story":
            out["player_roles"] = {k: v for k, v in out["player_roles"].items() if k in out["character_ids"]}
        return out

    def _read(self, kind, i):
        p = self._file(kind, i)
        if not os.path.isfile(p):
            raise NotFound(f"{kind} {i} not found")
        raw = read_json(p)
        if not isinstance(raw, dict):
            raise DefinitionError(f"{kind} {i}: file is not a JSON object")
        if raw.get("id") != i:
            raise DefinitionError(f"{kind} {i}: the id inside the file does not match its folder")
        try:
            return self._normalize(kind, raw)
        except DefinitionError:
            if raw.get("status") == "draft":
                raise
            # a "ready" file with a missing required field (for example an old card without an age): open it as a
            # draft so it can be fixed. Nothing is written until it is edited; play still refuses it.
            return self._normalize(kind, {**_DEF[kind][4](raw), "status": "draft"})

    def _write(self, kind, d):
        d = dict(d)
        d["schema_version"] = SCHEMA_VERSION
        d["updated"] = now()
        d.setdefault("created", d["updated"])
        if not d["created"]:
            d["created"] = d["updated"]
        write_json_atomic(self._file(kind, d["id"]), d)
        return d

    def _missing(self, kind, d):
        cls = _DEF[kind][3]
        return cls.from_dict({**d, "status": "draft"}, allow_draft=True).missing

    # ------------------------------------------------------------ lore helpers
    def _lore_path(self, story_id):
        return os.path.join(self.dir("story", story_id), "lorebook.json")

    def _read_lorebook(self, story_id):
        if not os.path.isfile(self._file("story", story_id)):
            raise NotFound(f"story {story_id} not found")
        p = self._lore_path(story_id)
        if not os.path.exists(p):
            return {"schema_version": SCHEMA_VERSION, "entries": []}
        lb = migrate_lorebook(read_json(p))
        ents = []
        for e in lb.get("entries", []):
            if isinstance(e, dict) and isinstance(e.get("id"), str):
                ents.append({"id": e["id"], "title": e.get("title", "") if isinstance(e.get("title"), str) else "",
                             "keywords": [x for x in e.get("keywords", []) if isinstance(x, str)]
                             if isinstance(e.get("keywords"), list) else [],
                             "text": e.get("text", "") if isinstance(e.get("text"), str) else "",
                             "always_on": bool(e.get("always_on")),
                             "known_by": e.get("known_by", "everyone"),
                             "enabled": e.get("enabled", True) is not False,
                             "archived": bool(e.get("archived"))})
        return {"schema_version": SCHEMA_VERSION, "entries": ents}

    def _write_lorebook(self, story_id, lb):
        write_json_atomic(self._lore_path(story_id), {"schema_version": SCHEMA_VERSION, "entries": lb["entries"]})

    def _find_lore(self, lore_id, story_id=None):
        self._check_id("lore", lore_id)
        for sid in ([story_id] if story_id else self._ids("story")):
            lb = self._read_lorebook(sid)
            for n, e in enumerate(lb["entries"]):
                if e["id"] == lore_id:
                    return sid, lb, n
        raise NotFound(f"lore entry {lore_id} not found")

    # ------------------------------------------------------------ validation of changes
    def _apply(self, kind, d, changes):
        """Apply a partial update to a definition dict, checking every field. Returns the new dict."""
        if not isinstance(changes, dict):
            raise DefinitionError("changes must be a mapping of field to value")
        d = copy.deepcopy(d)
        bad = [k for k in changes if k not in EDITABLE[kind]]
        if bad:
            hint = " (pictures have their own commands; use archive / restore for archived)" \
                if set(bad) & {"images", "archived"} else ""
            raise DefinitionError(f"these fields cannot be set on a {kind}: {', '.join(sorted(bad))}{hint}")
        for k, v in changes.items():
            if k in STR_FIELDS[kind]:
                d[k] = _check_str(k, v)
            elif k in LIST_FIELDS[kind]:
                d[k] = _check_str_list(k, v, MAX_TAG if k in ("tags", "keywords") else MAX_TEXT)
            elif k == "age":
                d[k] = _check_age(v)
            elif k == "status":
                if v not in ("draft", "ready"):
                    raise DefinitionError("status must be draft or ready")
                d[k] = v
            elif k in ("innocence", "always_on", "enabled"):
                d[k] = _check_bool(k, v)
            elif k == "mode":
                if v not in ("character", "story"):
                    raise DefinitionError("mode must be character or story")
                d[k] = v
            elif k == "character_ids":
                ids = _check_char_ids(k, v)
                unknown = [c for c in ids if not os.path.isfile(self._file("character", c))]
                if unknown:
                    raise DefinitionError(f"unknown characters: {', '.join(unknown)}")
                d[k] = ids
            elif k == "player_roles":
                if not isinstance(v, dict) or not all(isinstance(a, str) and isinstance(b, str)
                                                      for a, b in v.items()):
                    raise DefinitionError("player_roles must map character ids to text")
                d[k] = {a: _check_str("player_roles", b) for a, b in v.items()}
            elif k == "known_by":
                d[k] = _check_known_by(v)
        if kind == "story":
            ids = d.get("character_ids", [])
            if "starting_scenarios" in changes:
                d["starting_scenarios"] = _check_scenarios(changes["starting_scenarios"], ids)
            if "panel_fields" in changes:
                d["panel_fields"] = _check_panel(changes["panel_fields"])
            if d.get("mode") == "character" and len(ids) > 1:
                raise DefinitionError("a character-mode story has exactly one character")
            bad_roles = [a for a in d.get("player_roles", {}) if a not in ids]
            if "player_roles" in changes and bad_roles:
                raise DefinitionError(f"player_roles names characters not in the story: {', '.join(bad_roles)}")
        return d

    def _finish(self, kind, d):
        """Normalise and check the ready rule. Returns the clean dict to write."""
        if kind == "lore":
            return d
        if d.get("status") == "ready":
            missing = self._missing(kind, d)
            if missing:
                raise MissingFields(kind, d["id"], missing)
        return self._normalize(kind, d)

    # ------------------------------------------------------------ create / get / update
    def create(self, kind, fields=None, *, story_id=None):
        """Create a new definition (a draft unless fields say status ready and it passes). Returns the new id."""
        self._kind(kind)
        fields = dict(fields or {})
        if kind == "lore":
            if not story_id:
                raise DefinitionError("a lore entry belongs to a story: give story_id")
            lb = self._read_lorebook(story_id)
            e = {"id": new_id("lore"), "title": "", "keywords": [], "text": "", "always_on": False,
                 "known_by": "everyone", "enabled": True, "archived": False}
            e = self._apply("lore", e, fields)
            while any(x["id"] == e["id"] for x in lb["entries"]):
                e["id"] = new_id("lore")
            lb["entries"].append(e)
            self._write_lorebook(story_id, lb)
            return e["id"]
        i = new_id(kind)
        while os.path.exists(self.dir(kind, i)):
            i = new_id(kind)
        base = {"schema_version": SCHEMA_VERSION, "id": i, "status": "draft", "archived": False}
        if kind == "story":
            base.update(mode="story", character_ids=[], innocence=True)
        d = self._finish(kind, self._apply(kind, base, fields))
        d["created"] = now()
        os.makedirs(self.dir(kind, i))
        try:
            self._write(kind, d)
        except BaseException:
            shutil.rmtree(self.dir(kind, i), ignore_errors=True)
            raise
        return i

    def get(self, kind, i, *, story_id=None):
        """The definition as a clean schema 2 dict (drafts and archived included). Lore: the entry dict."""
        self._kind(kind)
        if kind == "lore":
            sid, lb, n = self._find_lore(i, story_id)
            return {**lb["entries"][n], "story_id": sid}
        self._check_id(kind, i)
        return self._read(kind, i)

    def load(self, kind, i):
        """The definition as a models object, drafts allowed (for editing screens and checks, not for play)."""
        return _DEF[kind][3].from_dict(self.get(kind, i), allow_draft=True)

    def missing(self, kind, i):
        return [] if kind == "lore" else self._missing(kind, self.get(kind, i))

    def update(self, kind, i, changes, *, story_id=None):
        """Partial update. Every field is checked; nothing is written if any check fails. Returns the new dict."""
        self._kind(kind)
        if kind == "lore":
            sid, lb, n = self._find_lore(i, story_id)
            lb["entries"][n] = self._apply("lore", lb["entries"][n], changes)
            self._write_lorebook(sid, lb)
            return {**lb["entries"][n], "story_id": sid}
        d = self._finish(kind, self._apply(kind, self._read(kind, i), changes))
        return self._write(kind, d)

    def set_status(self, kind, i, status):
        if kind == "lore":
            raise DefinitionError("lore entries have no draft status; use enabled true / false")
        return self.update(kind, i, {"status": status})

    # ------------------------------------------------------------ archive / restore
    def archive(self, kind, i, *, story_id=None):
        return self._set_archived(kind, i, True, story_id)

    def restore(self, kind, i, *, story_id=None):
        return self._set_archived(kind, i, False, story_id)

    def _set_archived(self, kind, i, value, story_id):
        self._kind(kind)
        if kind == "lore":
            sid, lb, n = self._find_lore(i, story_id)
            lb["entries"][n]["archived"] = value
            self._write_lorebook(sid, lb)
            return lb["entries"][n]
        d = self._read(kind, i)
        d["archived"] = value
        return self._write(kind, d)

    # ------------------------------------------------------------ duplicate
    def duplicate(self, kind, i, *, story_id=None):
        """A copy with a new id, name + " (copy)" and its pictures copied under new names. Returns the new id."""
        self._kind(kind)
        if kind == "lore":
            sid, lb, n = self._find_lore(i, story_id)
            e = copy.deepcopy(lb["entries"][n])
            e["id"] = new_id("lore")
            e["title"] = (e["title"] + " (copy)")[:MAX_NAME]
            lb["entries"].insert(n + 1, e)
            self._write_lorebook(sid, lb)
            return e["id"]
        d = self._read(kind, i)
        ni = new_id(kind)
        while os.path.exists(self.dir(kind, ni)):
            ni = new_id(kind)
        d["id"] = ni
        if kind == "story":
            d["title"] = (d["title"] + " (copy)")[:MAX_NAME] if d["title"] else ""
        elif kind == "persona":
            # persona names are speaker labels: plain letters only, so no brackets
            d["name"] = (d["name"] + " copy")[:31].rstrip() if d["name"] else ""
        else:
            d["name"] = (d["name"] + " (copy)")[:MAX_NAME] if d["name"] else ""
        d["archived"] = False
        d["created"] = now()
        src_dir, dst_dir = self.dir(kind, i), self.dir(kind, ni)
        os.makedirs(dst_dir)
        try:
            mapping = {}
            for name in sorted(imgs.referenced(d["images"])):
                sp = os.path.join(src_dir, "images", name)
                if imgs.IMG_NAME_RE.match(name) and os.path.isfile(sp):
                    with open(sp, "rb") as f:
                        mapping[name] = imgs.save_png(f.read(), os.path.join(dst_dir, "images"))
            d["images"] = _remap_images(d["images"], mapping)
            if kind == "story":
                lb = self._read_lorebook(i)
                for e in lb["entries"]:
                    e["id"] = new_id("lore")
                self._write(kind, d)
                if lb["entries"]:
                    self._write_lorebook(ni, lb)
            else:
                self._write(kind, d)
        except BaseException:
            shutil.rmtree(dst_dir, ignore_errors=True)
            raise
        return ni

    # ------------------------------------------------------------ delete
    def in_use(self, kind, i):
        """(chat ids, story ids) that use this definition."""
        if kind == "story":
            return list(self.chats_using("story", i)), []
        if kind == "persona":
            return list(self.chats_using("persona", i)), []
        if kind == "character":
            stories, chats = [], []
            for sid in self._ids("story"):
                try:
                    raw = read_json(self._file("story", sid))
                except (OSError, ValueError):
                    raise DefinitionError(f"story {sid} could not be read, so it is unclear whether it uses {i}")
                if i in (raw.get("character_ids") or []):
                    stories.append(sid)
                    chats += list(self.chats_using("story", sid))
            return chats, stories
        return [], []

    def delete(self, kind, i, *, story_id=None):
        """Delete for good. Raises InUse if chats (or stories) use it; nothing is deleted then."""
        self._kind(kind)
        if kind == "lore":
            sid, lb, n = self._find_lore(i, story_id)
            del lb["entries"][n]
            self._write_lorebook(sid, lb)
            return
        d = self.dir(kind, i)
        if not os.path.isfile(os.path.join(d, _DEF[kind][1])):
            raise NotFound(f"{kind} {i} not found")
        chats, stories = self.in_use(kind, i)
        if chats or stories:
            raise InUse(chats, stories)
        # rename first (atomic), then remove: a failure leaves a hidden folder, never half a definition
        trash = os.path.join(os.path.dirname(d), f".deleting_{i}_{secrets.token_hex(3)}")
        os.replace(d, trash)
        shutil.rmtree(trash, ignore_errors=True)

    def definitions(self, kind):
        """[(id, dict or None, error text or None)] for every character, persona or story (drafts and archived
        included), in id order. A file that cannot be read gives (id, None, error)."""
        self._kind(kind)
        if kind == "lore":
            raise DefinitionError("lore entries are listed per story")
        out = []
        for i in self._ids(kind):
            try:
                out.append((i, self._read(kind, i), None))
            except (OSError, ValueError) as e:
                out.append((i, None, str(e)))
        return out

    def lore_entries(self, story_id):
        """Every lore entry of a story (archived included), as dicts with story_id."""
        self._check_id("story", story_id)
        return [{**e, "story_id": story_id} for e in self._read_lorebook(story_id)["entries"]]

    # ------------------------------------------------------------ list / search
    def _summary(self, kind, d, story_id=None):
        if kind == "lore":
            return {"kind": "lore", "id": d["id"], "story_id": story_id, "name": d["title"], "status": "ready",
                    "archived": d["archived"], "enabled": d["enabled"], "tags": d["keywords"],
                    "short_description": d["text"][:120], "missing": []}
        return {"kind": kind, "id": d["id"], "name": d.get("title") if kind == "story" else d.get("name"),
                "short_name": d.get("short_name", ""), "status": d["status"], "archived": d["archived"],
                "tags": d.get("tags", []), "short_description": d.get("short_description", d.get("description", "")),
                "missing": self._missing(kind, d)}

    def list(self, kind=None, *, include_archived=False, include_drafts=True, story_id=None):
        """Summaries, sorted by name. kind None means characters, personas and stories. A file that cannot be read
        is listed with an "error" instead of being skipped silently. Lore needs story_id (or lists every story's)."""
        kinds = [self._kind(kind)] if kind else ["character", "persona", "story"]
        out = []
        for k in kinds:
            if k == "lore":
                for sid in ([story_id] if story_id else self._ids("story")):
                    for e in self._read_lorebook(sid)["entries"]:
                        if e["archived"] and not include_archived:
                            continue
                        out.append(self._summary("lore", e, sid))
                continue
            for i in self._ids(k):
                try:
                    d = self._read(k, i)
                except (OSError, ValueError) as e:
                    out.append({"kind": k, "id": i, "name": "", "error": str(e)})
                    continue
                if d["archived"] and not include_archived:
                    continue
                if d["status"] == "draft" and not include_drafts:
                    continue
                out.append(self._summary(k, d))
        out.sort(key=lambda s: (KINDS.index(s["kind"]), (s.get("name") or "").lower(), s["id"]))
        return out

    def search(self, query, *, kind=None, include_archived=False):
        """Case-insensitive search over name/title, short name, tags, short and full description (lore: title,
        keywords, text). Every word must match somewhere. Ranked: name > short name > tags > descriptions."""
        words = [w for w in (query or "").lower().split() if w]
        if not words:
            return []
        kinds = [self._kind(kind)] if kind else list(KINDS)
        res = []
        for k in kinds:
            items = []
            if k == "lore":
                for sid in self._ids("story"):
                    for e in self._read_lorebook(sid)["entries"]:
                        items.append((self._summary("lore", e, sid),
                                      {"name": e["title"], "short": "", "tags": e["keywords"], "short_d": "",
                                       "full_d": e["text"]}))
            else:
                for i in self._ids(k):
                    try:
                        d = self._read(k, i)
                    except (OSError, ValueError):
                        continue
                    items.append((self._summary(k, d), {
                        "name": d.get("title", "") if k == "story" else d.get("name", ""),
                        "short": d.get("short_name", ""), "tags": d.get("tags", []),
                        "short_d": d.get("short_description", ""),
                        "full_d": d.get("full_description", "") + " " + d.get("description", "")}))
            for summ, f in items:
                if summ["archived"] and not include_archived:
                    continue
                name, short = f["name"].lower(), f["short"].lower()
                tags = [t.lower() for t in f["tags"]]
                sd, fd = f["short_d"].lower(), f["full_d"].lower()
                score = 0
                for w in words:
                    s = 0
                    if name == w or short == w:
                        s = 100
                    elif any(x.startswith(w) for x in name.split()):
                        s = 60
                    elif w in name:
                        s = 50
                    elif w in short:
                        s = 40
                    elif any(w == t for t in tags):
                        s = 35
                    elif any(w in t for t in tags):
                        s = 25
                    elif w in sd:
                        s = 15
                    elif w in fd:
                        s = 10
                    if not s:
                        score = 0
                        break
                    score += s
                if score and name == " ".join(words):
                    score += 100
                if score:
                    res.append({**summ, "score": score})
        res.sort(key=lambda r: (-r["score"], (r["name"] or "").lower(), r["id"]))
        return res

    # ------------------------------------------------------------ childlike review list
    def flagged(self):
        """Every card whose text reads as childlike (models.childlike_flags), with the phrases, for review.
        Computed from the text on every call; nothing is stored, and no setting can clear it."""
        out = []
        for k in ("character", "persona", "story"):
            for i in self._ids(k):
                try:
                    d = self._read(k, i)
                except (OSError, ValueError):
                    continue
                try:            # the same texts the play loader checks (lore entries are listed below)
                    phrases = _DEF[k][3].from_dict(d, allow_draft=True).childlike
                except DefinitionError:
                    phrases = childlike_flags([v for v in d.values() if isinstance(v, str)])
                if phrases:
                    out.append({"kind": k, "id": i, "name": d.get("title") if k == "story" else d["name"],
                                "phrases": phrases, "age": d.get("age")})
        for sid in self._ids("story"):
            try:
                ents = self._read_lorebook(sid)["entries"]
            except (OSError, ValueError):
                continue
            for e in ents:
                phrases = childlike_flags([e["title"], e["text"]])
                if phrases:
                    out.append({"kind": "lore", "id": e["id"], "story_id": sid, "name": e["title"],
                                "phrases": phrases, "age": None})
        return out

    # ------------------------------------------------------------ pictures
    def add_picture(self, kind, i, src, slot):
        """Check an uploaded picture (path or bytes), save it under a new name and put it in a slot:
        avatar, expression:<neutral|happy|angry|sad>, gallery (characters); avatar (personas); cover (stories).
        Returns the new file name. On any failure nothing changes."""
        if kind not in _DEF:
            raise DefinitionError(f"a {kind} has no pictures")
        imgs.check_slot(kind, slot)
        d = self._read(kind, i)
        png = imgs.decode(src, max_side=self.max_stored_px)
        idir = os.path.join(self.dir(kind, i), "images")
        name = imgs.save_png(png, idir)
        try:
            old = imgs.set_slot(d["images"], slot, name)
            self._write(kind, d)
        except BaseException:
            _remove_file(idir, name)
            raise
        self._drop_unused(kind, i, d, old)
        return name

    def use_picture(self, kind, i, name, slot):
        """Put a picture this definition already has into another slot (for example the avatar as neutral)."""
        if kind not in _DEF:
            raise DefinitionError(f"a {kind} has no pictures")
        imgs.check_slot(kind, slot)
        d = self._read(kind, i)
        if not imgs.IMG_NAME_RE.match(name or "") or \
                not os.path.isfile(os.path.join(self.dir(kind, i), "images", name)):
            raise imgs.ImageError(f"{kind} {i} has no picture {name!r}")
        old = imgs.set_slot(d["images"], slot, name)
        self._write(kind, d)
        self._drop_unused(kind, i, d, old)
        return d["images"]

    def remove_picture(self, kind, i, slot, name=None):
        """Empty a slot (gallery: one picture by name, or all). The file is deleted only when no slot and no chat (as
        its avatar) uses it."""
        if kind not in _DEF:
            raise DefinitionError(f"a {kind} has no pictures")
        imgs.check_slot(kind, slot)
        d = self._read(kind, i)
        gone = imgs.clear_slot(d["images"], slot, name)
        if not gone:
            return []
        self._write(kind, d)
        return self._drop_unused(kind, i, d, gone)

    def _drop_unused(self, kind, i, d, names):
        used = set(imgs.referenced(d["images"]))
        if any(n and n not in used for n in names):
            used |= set(self.avatars_using(kind, i))         # a chat's avatar keeps its picture
        idir = os.path.join(self.dir(kind, i), "images")
        removed = []
        for n in names:
            if n and n not in used and imgs.IMG_NAME_RE.match(n):
                if _remove_file(idir, n):
                    removed.append(n)
        return removed

    def picture_path(self, kind, i, expression="neutral"):
        """Path of the picture to show (expression -> neutral -> avatar / cover), or None for the placeholder."""
        d = self._read(kind, i)
        return imgs.resolve_path(self.dir(kind, i), d["images"], expression)

    # ------------------------------------------------------------ export
    def export(self, kind, i, dest, *, with_characters=False, story_id=None):
        """Write a .zip (definition JSON + images/ with only the referenced pictures; a story adds lorebook.json and,
        with with_characters, its characters and their pictures). A dest ending in .json writes the bare JSON."""
        self._kind(kind)
        files = {"mimir_export.json": json.dumps({"format": EXPORT_FORMAT, "version": 1, "kind": kind}).encode()}
        if kind == "lore":
            e = {k: v for k, v in self.get("lore", i, story_id=story_id).items() if k != "story_id"}
            main_name, main = "lore.json", {"schema_version": SCHEMA_VERSION, "entries": [e]}
        else:
            main = self._read(kind, i)
            main_name = _DEF[kind][1]
            self._add_pictures(files, "images/", kind, i, main)
            if kind == "story":
                lb = self._read_lorebook(i)
                if lb["entries"]:
                    files["lorebook.json"] = _dump(lb)
                if with_characters:
                    for cid in main["character_ids"]:
                        c = self._read("character", cid)
                        files[f"characters/{cid}/character.json"] = _dump(c)
                        self._add_pictures(files, f"characters/{cid}/images/", "character", cid, c)
        files[main_name] = _dump(main)
        dest = os.path.abspath(dest)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if dest.lower().endswith(".json"):
            _atomic_bytes(dest, _dump(main))        # bare JSON: no pictures, no lorebook, no characters
            return dest
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for n, b in files.items():
                z.writestr(n, b)
        _atomic_bytes(dest, buf.getvalue())
        return dest

    def _add_pictures(self, files, prefix, kind, i, d):
        idir = os.path.join(self.dir(kind, i), "images")
        for n in sorted(imgs.referenced(d.get("images"))):
            p = os.path.join(idir, n)
            if imgs.IMG_NAME_RE.match(n) and os.path.isfile(p):
                with open(p, "rb") as f:
                    files[prefix + n] = f.read()

    # ------------------------------------------------------------ import
    def import_file(self, path, *, story_id=None, kind=None):
        """Import a .zip export or a bare .json card. Everything is checked before anything is written; any problem
        raises ImportRejected and nothing changes. Every item gets a new id.
        Lore imports go into story_id. Returns {"kind", "id", "status", "characters": [...], "lore": [...],
        "warnings": [...]}."""
        try:
            with open(path, "rb") as f:
                head = f.read(4)
        except OSError as e:
            raise ImportRejected(f"could not read {path}: {e.strerror or e}") from e
        if head.startswith(b"PK"):
            entries = _read_zip(path)
        else:
            if os.path.getsize(path) > JSON_MAX:
                raise ImportRejected(f"JSON file is too large (limit {JSON_MAX // (1024 * 1024)} MB)")
            with open(path, "rb") as f:
                raw = f.read(JSON_MAX + 1)
            entries = {"__bare__.json": raw}
        try:
            plan = _ImportPlan(self, entries, story_id=story_id, kind=kind)
        except ImportRejected:
            raise
        except (TypeError, AttributeError, KeyError, IndexError, ValueError, zlib.error) as e:
            # a malformed file (a value of the wrong type somewhere): refused, nothing was written
            raise ImportRejected(f"the file is malformed ({type(e).__name__}: {e})") from e
        return plan.write()


# ---------------------------------------------------------------------- import internals
def _dump(d):
    return json.dumps(d, ensure_ascii=False, indent=1).encode("utf-8")


def _atomic_bytes(path, data):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _remove_file(folder, name):
    p = os.path.join(folder, name)
    if os.path.dirname(os.path.abspath(p)) != os.path.abspath(folder):
        return False
    try:
        os.remove(p)
        return True
    except FileNotFoundError:
        return False


def _remap_images(images, mapping):
    out = {}
    for k, v in (images or {}).items():
        if isinstance(v, str):
            out[k] = mapping.get(v, "")
        elif isinstance(v, list):
            out[k] = [mapping[x] for x in v if isinstance(x, str) and x in mapping]
        elif isinstance(v, dict):
            out[k] = {e: mapping.get(x, "") if isinstance(x, str) else "" for e, x in v.items()}
    return out


def _read_zip(path):
    """Read a zip's entries into memory after checking names and sizes. Raises ImportRejected."""
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        raise ImportRejected(f"not a readable zip file ({e})") from e
    with z:
        infos = z.infolist()
        if len(infos) > ZIP_MAX_ENTRIES:
            raise ImportRejected(f"zip has too many entries ({len(infos)}; limit {ZIP_MAX_ENTRIES})")
        declared = 0
        seen = set()
        for info in infos:
            n = info.filename
            if "\\" in n or n.startswith("/") or ":" in n or any(p in ("..", ".") for p in n.split("/")) \
                    or "\x00" in n:
                raise ImportRejected(f"unsafe path in zip: {n!r}")
            if n.lower() in seen:
                raise ImportRejected(f"zip has the entry {n!r} twice")
            seen.add(n.lower())
            if n.endswith("/"):
                if not any(r.fullmatch(n) for r in ZIP_DIRS):
                    raise ImportRejected(f"unexpected folder in zip: {n!r}")
                continue
            if not any(r.fullmatch(n) for r in ZIP_FILES):
                raise ImportRejected(f"unexpected file in zip: {n!r}")
            if info.flag_bits & 0x1:
                raise ImportRejected(f"encrypted zip entries are not supported: {n!r}")
            limit = JSON_MAX if n.endswith(".json") else imgs.MAX_BYTES
            if info.file_size > limit:
                raise ImportRejected(f"{n} is too large ({info.file_size} bytes; limit {limit})")
            declared += info.file_size
            if declared > ZIP_MAX_TOTAL:
                raise ImportRejected(f"zip is too large when unpacked (limit {ZIP_MAX_TOTAL // (1024 * 1024)} MB)")
        out, total = {}, 0
        for info in infos:
            if info.filename.endswith("/"):
                continue
            limit = JSON_MAX if info.filename.endswith(".json") else imgs.MAX_BYTES
            try:
                with z.open(info) as f:
                    data = f.read(limit + 1)           # never trust the declared size
            except (zipfile.BadZipFile, OSError, RuntimeError, EOFError, ValueError, zlib.error) as e:
                raise ImportRejected(f"could not read {info.filename} from the zip ({e})") from e
            if len(data) > limit:
                raise ImportRejected(f"{info.filename} is too large when unpacked")
            total += len(data)
            if total > ZIP_MAX_TOTAL:
                raise ImportRejected("zip is too large when unpacked")
            out[info.filename] = data
    return out


def _parse_json(name, data):
    try:
        v = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as e:
        raise ImportRejected(f"{name} is not valid JSON ({e})") from e
    if not isinstance(v, dict):
        raise ImportRejected(f"{name} must contain a JSON object")
    return v


def _detect_kind(d):
    i = d.get("id")
    if isinstance(i, str) and i[:3] in KIND_OF_PREFIX and i[3:4] == "_":
        return KIND_OF_PREFIX[i[:3]]
    if isinstance(d.get("entries"), list):
        return "lore"
    if "character_ids" in d or "title" in d and "mode" in d:
        return "story"
    if "short_name" in d:
        return "character"
    raise ImportRejected("cannot tell what kind of card this is (character, persona, story or lore)")


def _import_version(raw, what, warnings):
    """Decide what to do with an imported card's schema_version before the normal check (_version accepts only 1
    or 2). Return the dict to import (a copy if you change it). Append a plain-English line to `warnings` for anything
    the user should know. Raise ImportRejected to refuse the file.

    The cards worth thinking about: no "schema_version" at all (hand-written, or from another app), a version as a
    string ("2"), or a future version (3) written by a newer Mimir.
    """
    v = raw.get("schema_version")
    if isinstance(v, str) and v.strip() in ("1", "2"):
        warnings.append(f"{what}: schema_version {v!r} was text; read as {int(v)}")
        return {**raw, "schema_version": int(v)}
    if isinstance(v, int) and not isinstance(v, bool) and v > 2:
        raise ImportRejected(f"{what}: made by a newer Mimir (schema_version {v}); update Mimir to import it")
    # No version stays refused: guessing the format could silently drop or misread fields.
    return raw


class _ImportPlan:
    """Checks and prepares everything in memory; write() then writes it all, or nothing."""

    def __init__(self, cat, entries, *, story_id=None, kind=None):
        self.cat = cat
        self.warnings = []
        self.pics = {}         # zip folder prefix -> {old name: png bytes}
        self.items = []        # (kind, dict, {new picture name: png bytes})
        self.lore_target = None
        self.lore_entries = []
        names = set(entries)
        if "__bare__.json" in entries:
            d = _parse_json("the file", entries["__bare__.json"])
            try:
                found = _detect_kind(d)
            except ImportRejected:
                if not kind:
                    raise
                found = None             # nothing says what it is: the kind I asked for is used
            if kind and found and found != kind:
                raise ImportRejected(f"this file holds a {found}, not a {kind}")
            k = kind or found
            if k == "lore" and isinstance(d.get("entries"), list) is False:
                d = {"schema_version": 2, "entries": [d]}
            main = (k, d)
            lorebook = None
            bundled = {}
        else:
            manifest = _parse_json("mimir_export.json", entries["mimir_export.json"]) \
                if "mimir_export.json" in names else None
            mains = [n for n in ("character.json", "profile.json", "story.json", "lore.json") if n in names]
            if len(mains) != 1:
                raise ImportRejected("the zip must contain exactly one of character.json, profile.json, story.json "
                                     "or lore.json")
            k = {"character.json": "character", "profile.json": "persona", "story.json": "story",
                 "lore.json": "lore"}[mains[0]]
            if manifest is not None and (manifest.get("format") != EXPORT_FORMAT or manifest.get("kind") != k):
                raise ImportRejected("mimir_export.json does not match the zip's contents")
            if kind and kind != k:
                raise ImportRejected(f"this file holds a {k}, not a {kind}")
            main = (k, _parse_json(mains[0], entries[mains[0]]))
            lorebook = _parse_json("lorebook.json", entries["lorebook.json"]) if "lorebook.json" in names else None
            if lorebook is not None and k != "story":
                raise ImportRejected("lorebook.json only belongs in a story export")
            bundled = {}
            for n in sorted(names):
                m = re.fullmatch(r"characters/(chr_[a-z0-9]{4,32})/character\.json", n)
                if m:
                    if k != "story":
                        raise ImportRejected("bundled characters only belong in a story export")
                    bundled[m.group(1)] = _parse_json(n, entries[n])
            # every picture is checked, referenced or not
            for n in sorted(names):
                if n.endswith(".json"):
                    continue
                if not n.lower().endswith(IMAGE_EXT):
                    raise ImportRejected(f"unexpected file in zip: {n!r}")
                folder, base = n.rsplit("/", 1)
                if folder.startswith("characters/") and folder.split("/")[1] not in bundled:
                    raise ImportRejected(f"{n} belongs to no bundled character")
                try:
                    self.pics.setdefault(folder + "/", {})[base] = imgs.decode(
                        entries[n], max_side=cat.max_stored_px)
                except imgs.ImageError as e:
                    raise ImportRejected(f"picture {n} was refused: {e}") from e
        k, d = main
        if k == "lore":
            self._plan_lore(d, story_id)
            return
        if story_id and k != "lore":
            self.warnings.append("story_id is only used for lore imports; ignored")
        char_map = {}
        if k == "story":
            for old, cd in bundled.items():
                if cd.get("id") != old:
                    raise ImportRejected(f"characters/{old}/character.json has a different id inside")
                nd, files = self._card("character", cd, f"characters/{old}/images/")
                char_map[old] = nd["id"]
                self.items.append(("character", nd, files))
        nd, files = self._card(k, d, "images/", char_map=char_map)
        if k == "story" and lorebook is not None:
            self.story_lore = self._lore_entries(lorebook, char_map, nd["character_ids"])
        else:
            self.story_lore = []
        self.main = (k, nd)
        self.items.append((k, nd, files))

    # -------------------------------------------------- cards
    def _card(self, kind, raw, pic_prefix, char_map=None):
        what = {"character": "character", "persona": "persona", "story": "story"}[kind]
        raw = _import_version(raw, what, self.warnings)
        try:
            _version(raw, what)
        except DefinitionError as e:
            raise ImportRejected(str(e)) from e
        d = _DEF[kind][4](raw)
        old_id = d.get("id", "?")
        wanted_ready = d.get("status", "ready") != "draft"
        clean = {"schema_version": SCHEMA_VERSION, "id": new_id(kind), "status": "draft", "archived": False}
        for k in STR_FIELDS[kind]:
            v = d.get(k, "")
            if not isinstance(v, str):
                self.warnings.append(f"{what} {old_id}: {k} was not text and was left out")
                continue
            try:
                clean[k] = _check_str(k, v)
            except DefinitionError as e:
                raise ImportRejected(f"{what} {old_id}: {e}") from e
        for k in LIST_FIELDS[kind]:
            v = d.get(k, [])
            try:
                clean[k] = _check_str_list(k, v if isinstance(v, list) else [], MAX_TAG if k == "tags" else MAX_TEXT)
            except DefinitionError as e:
                raise ImportRejected(f"{what} {old_id}: {e}") from e
        if kind in ("character", "persona"):
            try:
                clean["age"] = _check_age(d.get("age"))
            except DefinitionError:
                clean["age"] = None
                self.warnings.append(f"{what} {old_id}: age {d.get('age')!r} is not a whole number and was left "
                                     "out; fill it in before playing")
            if clean["age"] is None:
                self.warnings.append(f"{what} {old_id} has no age, so it was imported as a draft")
        if kind == "story":
            char_map = char_map or {}
            ids = []
            for c in d.get("character_ids", []) if isinstance(d.get("character_ids"), list) else []:
                if isinstance(c, str) and c in char_map:
                    ids.append(char_map[c])
                elif isinstance(c, str) and ID_RE.match(c) and c.startswith("chr_") and \
                        os.path.isfile(self.cat._file("character", c)):
                    ids.append(c)
                    self.warnings.append(f"story {old_id}: linked to the existing character {c}")
                else:
                    self.warnings.append(f"story {old_id}: character {c!r} was not in the file and was left out")
            remap = {**{c: c for c in ids}, **char_map}
            clean["character_ids"] = list(dict.fromkeys(ids))
            mode = d.get("mode")
            clean["mode"] = mode if mode in ("character", "story") else "story"
            if clean["mode"] == "character" and len(clean["character_ids"]) > 1:
                raise ImportRejected(f"story {old_id}: a character-mode story has exactly one character")
            inn = d.get("innocence", True)
            clean["innocence"] = inn if isinstance(inn, bool) else True
            roles = d.get("player_roles") if isinstance(d.get("player_roles"), dict) else {}
            clean["player_roles"] = {remap[a]: b for a, b in roles.items()
                                     if a in remap and isinstance(b, str) and len(b) <= MAX_TEXT}
            scen = []
            for s in d.get("starting_scenarios", []) if isinstance(d.get("starting_scenarios"), list) else []:
                if isinstance(s, dict):
                    s = dict(s)
                    s["present"] = [remap[c] for c in s.get("present", []) if isinstance(c, str) and c in remap] \
                        if isinstance(s.get("present"), list) else []
                    scen.append(s)
            try:
                clean["starting_scenarios"] = _check_scenarios(scen, clean["character_ids"])
                clean["panel_fields"] = _check_panel(d.get("panel_fields", []))
            except DefinitionError as e:
                raise ImportRejected(f"story {old_id}: {e}") from e
        # pictures: only those the card uses, under new names
        folder = self.pics.get(pic_prefix, {})
        files, mapping = {}, {}
        for n in sorted(imgs.referenced(d.get("images"))):
            if n in folder:
                mapping[n] = imgs.new_name()
                files[mapping[n]] = folder[n]
            else:
                self.warnings.append(f"{what} {old_id}: picture {n!r} was not in the file and was left out")
        clean["images"] = _remap_images(d.get("images") if isinstance(d.get("images"), dict) else {}, mapping)
        clean["created"] = clean["updated"] = now()
        try:
            missing = self.cat._missing(kind, clean)
            if wanted_ready and not missing:
                clean["status"] = "ready"
            elif wanted_ready:
                self.warnings.append(f"{what} {old_id} imported as a draft; missing: {', '.join(missing)}")
            clean = self.cat._normalize(kind, clean)
            if clean["status"] == "ready":
                _DEF[kind][3].from_dict(clean)
        except DefinitionError as e:
            raise ImportRejected(f"{what} {old_id}: {e}") from e
        clean["created"] = clean["updated"] = now()
        return clean, files

    # -------------------------------------------------- lore
    def _lore_entries(self, lorebook, char_map, allowed_chars):
        lb = migrate_lorebook(lorebook)
        out = []
        ents = lb.get("entries", [])
        if not isinstance(ents, list) or len(ents) > 2000:
            raise ImportRejected("lorebook entries must be a list (at most 2000)")
        for e in ents:
            if not isinstance(e, dict):
                raise ImportRejected("each lore entry must be a mapping")
            ne = {"id": new_id("lore"), "title": "", "keywords": [], "text": "", "always_on": False,
                  "known_by": "everyone", "enabled": True, "archived": False}
            kb = e.get("known_by", "everyone")
            if kb != "everyone":
                if not isinstance(kb, list):
                    kb = []
                mapped = [char_map.get(c, c) for c in kb if isinstance(c, str)]
                kept = [c for c in mapped if c in allowed_chars]
                if len(kept) != len(mapped):
                    self.warnings.append(f"lore {e.get('id', '?')}: known_by characters not in the story were "
                                         "left out")
                kb = kept
            changes = {"title": e.get("title", ""), "keywords": e.get("keywords", []), "text": e.get("text", ""),
                       "always_on": bool(e.get("always_on")), "known_by": kb,
                       "enabled": e.get("enabled", True) is not False}
            try:
                ne = self.cat._apply("lore", ne, changes)
            except DefinitionError as ex:
                raise ImportRejected(f"lore {e.get('id', '?')}: {ex}") from ex
            ne["archived"] = bool(e.get("archived"))
            out.append(ne)
        return out

    def _plan_lore(self, d, story_id):
        if not story_id:
            raise ImportRejected("a lore import goes into a story: give the story id")
        try:
            st = self.cat._read("story", story_id)
        except (OSError, ValueError) as e:
            raise ImportRejected(f"target story {story_id}: {e}") from e
        self.lore_target = story_id
        self.lore_entries = self._lore_entries(d, {}, st["character_ids"])
        self.main = ("lore", None)

    # -------------------------------------------------- write
    def write(self):
        cat = self.cat
        if self.lore_target:
            lb = cat._read_lorebook(self.lore_target)
            lb["entries"] += self.lore_entries
            cat._write_lorebook(self.lore_target, lb)      # one atomic write
            ids = [e["id"] for e in self.lore_entries]
            return {"kind": "lore", "id": ids[0] if ids else None, "status": "ready", "characters": [],
                    "lore": ids, "story_id": self.lore_target, "warnings": self.warnings}
        made = []
        try:
            for kind, d, files in self.items:
                folder = cat.dir(kind, d["id"])
                os.makedirs(folder)
                made.append(folder)
                for name, png in files.items():
                    idir = os.path.join(folder, "images")
                    os.makedirs(idir, exist_ok=True)
                    _atomic_bytes(os.path.join(idir, name), png)
                write_json_atomic(os.path.join(folder, _DEF[kind][1]), d)
                if kind == "story" and self.story_lore:
                    write_json_atomic(os.path.join(folder, "lorebook.json"),
                                      {"schema_version": SCHEMA_VERSION, "entries": self.story_lore})
        except BaseException:
            for folder in made:
                shutil.rmtree(folder, ignore_errors=True)
            raise
        k, d = self.main
        return {"kind": k, "id": d["id"], "status": d["status"],
                "characters": [x["id"] for kk, x, _ in self.items if kk == "character"],
                "lore": [e["id"] for e in self.story_lore], "warnings": self.warnings}
