"""Definitions (characters, player profiles, stories, lorebooks) loaded from JSON, as in STRUCTURE.md.

Content rule enforced here: every character and player must have an integer `age`.
"""
import json
import os
import re
import tempfile
from dataclasses import dataclass, field

SCHEMA_VERSION = 1
ID_RE = re.compile(r"^(chr|ply|sty|lor)_[a-z0-9]{4,32}$")


class DefinitionError(ValueError):
    pass


def _check_age(d, what):
    age = d.get("age")
    if isinstance(age, bool) or not isinstance(age, int):
        raise DefinitionError(f"{what} '{d.get('name', '?')}' needs an integer 'age' (required by the content rules)")
    if age < 0 or age > 100000:
        raise DefinitionError(f"{what} '{d.get('name', '?')}' has an impossible age: {age}")
    return age


def _check_id(d, prefix, what):
    i = d.get("id", "")
    if not ID_RE.match(i) or not i.startswith(prefix + "_"):
        raise DefinitionError(f"{what} has an invalid id: {i!r}")
    return i


def _str(d, k):
    v = d.get(k, "")
    return v if isinstance(v, str) else ""


@dataclass
class Character:
    id: str
    name: str
    short_name: str
    age: int
    gender: str = ""
    affiliation: str = ""
    rank: str = ""
    summary: str = ""
    appearance: str = ""
    personality: str = ""
    speaking_style: str = ""
    backstory: str = ""
    goals: str = ""
    secrets: str = ""
    example_lines: list = field(default_factory=list)
    greeting: str = ""

    @property
    def is_minor(self):
        return self.age < 18

    @classmethod
    def from_dict(cls, d):
        _version(d, "character")
        cid = _check_id(d, "chr", "character")
        name = _str(d, "name").strip()
        if not name:
            raise DefinitionError(f"character {cid} needs a name")
        short = _str(d, "short_name").strip() or name.split()[-1]
        if not re.fullmatch(r"[A-Za-z][A-Za-z' -]{0,30}", short):
            raise DefinitionError(f"character {cid}: short_name must be plain letters (used as the speaker label)")
        return cls(id=cid, name=name, short_name=short, age=_check_age(d, "character"),
                   **{k: _str(d, k) for k in ("gender", "affiliation", "rank", "summary", "appearance", "personality",
                                              "speaking_style", "backstory", "goals", "secrets", "greeting")},
                   example_lines=[x for x in d.get("example_lines", []) if isinstance(x, str)])


@dataclass
class Player:
    id: str
    name: str
    age: int
    gender: str = ""
    appearance: str = ""
    abilities: str = ""
    skills: str = ""
    background: str = ""

    @property
    def is_minor(self):
        return self.age < 18

    @classmethod
    def from_dict(cls, d):
        _version(d, "profile")
        pid = _check_id(d, "ply", "profile")
        name = _str(d, "name").strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z' -]{0,30}", name or ""):
            raise DefinitionError(f"profile {pid}: name must be plain letters")
        return cls(id=pid, name=name, age=_check_age(d, "player"),
                   **{k: _str(d, k) for k in ("gender", "appearance", "abilities", "skills", "background")})


@dataclass
class LoreEntry:
    id: str
    keywords: list
    text: str
    always_on: bool = False
    known_by: object = "everyone"


@dataclass
class Story:
    id: str
    mode: str
    title: str = ""
    setting: str = ""
    rules: str = ""
    tone: str = ""
    opening_scene: str = ""
    character_ids: list = field(default_factory=list)
    player_roles: dict = field(default_factory=dict)
    panel_fields: list = field(default_factory=list)
    lore: list = field(default_factory=list)

    @classmethod
    def from_dict(cls, d):
        _version(d, "story")
        sid = _check_id(d, "sty", "story")
        mode = d.get("mode")
        ids = d.get("character_ids", [])
        if mode not in ("character", "story"):
            raise DefinitionError(f"story {sid}: mode must be 'character' or 'story'")
        if not ids or not all(isinstance(i, str) for i in ids):
            raise DefinitionError(f"story {sid}: needs character_ids")
        if mode == "character" and len(ids) != 1:
            raise DefinitionError(f"story {sid}: character mode needs exactly one character")
        return cls(id=sid, mode=mode, character_ids=list(ids),
                   player_roles={k: v for k, v in d.get("player_roles", {}).items() if isinstance(v, str)},
                   panel_fields=list(d.get("panel_fields", [])),
                   **{k: _str(d, k) for k in ("title", "setting", "rules", "tone", "opening_scene")})


def _version(d, what):
    v = d.get("schema_version")
    if v != SCHEMA_VERSION:
        raise DefinitionError(f"{what}: unsupported schema_version {v!r} (expected {SCHEMA_VERSION})")


# ---------------------------------------------------------------------- files
def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json_atomic(path, data):
    """Write JSON via a temporary file and rename (STRUCTURE.md rule)."""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


class Library:
    """Loads definitions from userdata/ by id. Paths are built from ids only, never names."""

    def __init__(self, root):
        self.root = root

    def _path(self, kind, i, fname):
        prefix = {"characters": "chr", "players": "ply", "stories": "sty"}[kind]
        if not ID_RE.match(i or "") or not i.startswith(prefix + "_"):
            raise DefinitionError(f"bad id {i!r}")
        return os.path.join(self.root, kind, i, fname)

    def character(self, i):
        return Character.from_dict(read_json(self._path("characters", i, "character.json")))

    def player(self, i):
        return Player.from_dict(read_json(self._path("players", i, "profile.json")))

    def story(self, i):
        st = Story.from_dict(read_json(self._path("stories", i, "story.json")))
        lp = self._path("stories", i, "lorebook.json")
        if os.path.exists(lp):
            lb = read_json(lp)
            st.lore = [LoreEntry(id=e["id"], keywords=list(e.get("keywords", [])), text=e.get("text", ""),
                                 always_on=bool(e.get("always_on")), known_by=e.get("known_by", "everyone"))
                       for e in lb.get("entries", [])]
        return st
