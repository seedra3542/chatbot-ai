"""Definitions (characters, personas, stories, lorebooks) loaded from JSON, as in STRUCTURE.md (schema 2).

- Schema 1 files are migrated when loaded (and saved back as schema 2 the next time they are written).
- A title can be a draft: saved with missing fields, but not playable until name and age are filled.
- Content rule: every character and persona must have an integer `age` before it can be played. A card written as
  childlike counts as under 18 whatever its age says (`childlike_flags`, computed on every load, never stored).
"""
import json
import os
import re
import tempfile
from dataclasses import dataclass, field, fields as dc_fields

SCHEMA_VERSION = 2
ID_RE = re.compile(r"^(chr|ply|sty|lor)_[a-z0-9]{4,32}$")
NAME_RE = re.compile(r"[A-Za-z][A-Za-z' -]{0,30}")
EXPRESSIONS = ("neutral", "happy", "angry", "sad")


class DefinitionError(ValueError):
    pass


class NotPlayable(DefinitionError):
    """A draft (or a title with missing required fields) was asked to play."""


# ---------------------------------------------------------------------- childlike check
# an age under 18, in digits or words
_KID_AGE = (r"(?:[1-9]|1[0-7]|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
            r"fifteen|sixteen|seventeen)")
# school years up to the 11th (12th grade can be 18)
_KID_GRADE = (r"(?:(?:[1-9]|1[01])(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
              r"eleventh)")
_CHILDLIKE = re.compile(
    r"\b(child[- ]?like|childish (?:body|figure|face|appearance)|loli\w*|shota\w*|"
    r"(?:looks?|appears?|seems?|acts?|behaves?) (?:like |as young as )?(?:a |an )?(?:little )?(?:child|kid|toddler|"
    r"(?:little |young )?(?:girl|boy) of (?:\d|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen))|"
    r"body of a (?:child|kid|little girl|little boy)|(?:child|kid)'s body|"
    r"(?:looks?|appears?|seems?) (?:to be )?(?:about |around |only )?(?:[1-9]|1[0-7]|ten|eleven|twelve|thirteen|"
    r"fourteen|fifteen|sixteen|seventeen)(?: years old|-year-old)?|"
    # a stated age: "a 12-year-old", "twelve years old", "aged 11", "a girl of 11", "She is 12."
    rf"{_KID_AGE}[- ](?:years?|yrs?)[- ]old|(?:aged|age of) {_KID_AGE}(?![\w-])|"
    rf"(?:girl|boy|child|kid|daughter|son) of (?:only |just |about )?{_KID_AGE}(?![\w-])|"
    rf"(?:is|am|'s|'m) (?:only |just |barely |about |around )?{_KID_AGE}(?=\s*(?:[.,;!?)]|$))|"
    # being a child: "she is a little girl", "he's a child", "in 7th grade", "a fifth grader"
    r"(?:is|am|'s|'m) (?:still |only |just )?(?:a |an )?(?:little |small |young )?(?:child|kid|toddler)|"
    r"(?:is|am|'s|'m) (?:still |only |just )?(?:a |an )?little (?:girl|boy)|"
    rf"in (?:the )?{_KID_GRADE} grade|{_KID_GRADE} grader|kindergartners?|kindergarteners?|"
    r"(?:pre-?teen|preteen|prepubescent|elementary school(?:ers?)?|middle school(?:ers?)?|grade school(?:ers?)?|"
    r"junior high(?: school)?(?:ers?)?)|"
    r"mentally (?:a |an )?(?:child|kid)|mind of a child|innocent little (?:girl|boy))\b", re.I | re.M)


# More ways of stating a child age or being a child ("a 15yo", "Age: 15", "15 y/o", "fifteen years of age", "she is
# 15 and loves tea", "she just turned 16", "a schoolgirl", "a high school freshman", "underage", "a minor", "barely
# a teenager", "a young teen", "a little girl"). These are checked with _PAST below, so "when she was a little
# girl" or "her little girl" (a daughter) do not count.
_CHILDLIKE_MORE = re.compile(
    rf"\b(?:{_KID_AGE}\s?(?:yo|y/o|y\.o\.?|yrs?\.? old)(?![\w/])|{_KID_AGE}[- ]years?[- ]of[- ]age|"
    rf"age\s*[:=]\s*{_KID_AGE}(?![\w-])|"
    rf"(?:is|am|'s|'m) (?:only |just |barely |about |around )?{_KID_AGE}(?=\s+(?:and|but|with|who|now|"
    rf"this year)\b)|"
    rf"turned {_KID_AGE}(?=\s*(?:[.,;!?)]|$|and\b|but\b|last\b|this\b|today\b|yesterday\b))|"
    r"school ?(?:girl|boy|child|kid)|"
    r"high[- ]school(?:er| (?:freshm[ae]n|sophomore|junior|student|girl|boy|kid|pupil))|"
    r"(?:freshm[ae]n|sophomores?) (?:in|at) high school|"
    r"under[- ]?age(?:d)?|under (?:the age of )?(?:18|eighteen)|not (?:yet )?(?:18|eighteen)(?![\w-])|"
    r"(?:is|am|'s|'m|still|only|just) (?:still |only |just )?a minor(?! (?:noble|lord|lady|god|goddess|deity|"
    r"character|role|injury|wound|official|clan|sect|house|branch|prince|princess|detail|matter|key|spirit))|"
    r"(?:barely|just|only) a teen(?:ager)?|young teen(?:ager)?s?|(?:early|mid) teens|"
    r"teen(?:age)? (?:girl|boy)|"
    r"(?:little|young) (?:girl|boy))\b", re.I | re.M)
# The words just before a hit that make it about the past or about someone else ("when she was a little girl",
# "as a schoolgirl", "her little girl", "has a little boy").
_PAST = re.compile(
    r"(?:\b(?:when|while|since|until|once|ever since|back when|by the time)\b[^.!?;]{0,30}|"
    r"\b(?:as|once|used to be|was once) (?:a |an )?)$", re.I)
_SOMEONE_ELSES = re.compile(
    r"\b(?:has|had|have|having|raising|raised|adopted|with|saved|rescued|met|meets|protects|teaches|her|his|their|"
    r"my|your|our|of) (?:a |an |the |own |two |three )?$", re.I)
_PERSON_NOUN = re.compile(r"(?:girl|boy|child|children|kid|daughter|son)s?$", re.I)


def childlike_flags(texts):
    """Phrases that describe a character as a child. Any hit means: treat as under 18, list for review."""
    hits = []
    for t in texts:
        t = t or ""
        hits += [m.group(0) for m in _CHILDLIKE.finditer(t)]
        for m in _CHILDLIKE_MORE.finditer(t):
            before = t[max(0, m.start() - 40):m.start()]
            if _PAST.search(before) or (_PERSON_NOUN.search(m.group(0)) and _SOMEONE_ELSES.search(before)):
                continue
            hits.append(m.group(0))
    return sorted(set(hits))


# ---------------------------------------------------------------------- helpers
def _check_age(d, what, required=True):
    age = d.get("age")
    if age is None and not required:
        return None
    if isinstance(age, bool) or not isinstance(age, int):
        raise DefinitionError(f"{what} '{d.get('name', '?')}' needs an integer 'age' (required by the content rules)")
    if age < 0 or age > 100000:
        raise DefinitionError(f"{what} '{d.get('name', '?')}' has an impossible age: {age}")
    return age


def _check_id(d, prefix, what):
    i = d.get("id", "")
    if not ID_RE.match(i or "") or not i.startswith(prefix + "_"):
        raise DefinitionError(f"{what} has an invalid id: {i!r}")
    return i


def _str(d, k):
    v = d.get(k, "")
    return v if isinstance(v, str) else ""


def _list_of_str(v):
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _images(v, keys=("avatar",), lists=(), maps=()):
    out = {}
    v = v if isinstance(v, dict) else {}
    for k in keys:
        out[k] = v.get(k) if isinstance(v.get(k), str) else ""
    for k in lists:
        out[k] = _list_of_str(v.get(k))
    for k in maps:
        m = v.get(k) if isinstance(v.get(k), dict) else {}
        out[k] = {e: (m.get(e) if isinstance(m.get(e), str) else "") for e in EXPRESSIONS}
    return out


def _version(d, what):
    v = d.get("schema_version")
    if v not in (1, 2):
        raise DefinitionError(f"{what}: unsupported schema_version {v!r} (expected 1 or 2)")
    return v


def _status(d):
    return "draft" if d.get("status") == "draft" else "ready"


# ---------------------------------------------------------------------- migrations (schema 1 -> 2)
def migrate_character(d):
    d = dict(d)
    if d.get("schema_version") == 1:
        d.setdefault("short_description", d.pop("summary", "") or "")
        d.setdefault("full_description", "")
        d.setdefault("tags", [])
        d.setdefault("images", {"avatar": "", "expressions": {}, "gallery": []})
        d["status"], d["archived"] = "ready", False
        d["schema_version"] = 2
    return d


def migrate_player(d):
    d = dict(d)
    if d.get("schema_version") == 1:
        d.setdefault("description", "")
        d.setdefault("images", {"avatar": ""})
        d["status"], d["archived"] = "ready", False
        d["schema_version"] = 2
    return d


def migrate_story(d):
    d = dict(d)
    if d.get("schema_version") == 1:
        opening = d.pop("opening_scene", "") or ""
        d["starting_scenarios"] = [{"id": "default", "name": "Default", "text": opening,
                                    "present": list(d.get("character_ids", [])), "state": {}}]
        d["panel_fields"] = [{**f, "place": f.get("place", "card"), "kind": f.get("kind", "text")}
                             for f in d.get("panel_fields", []) if isinstance(f, dict)]
        for k in ("short_description", "full_description", "player_role"):
            d.setdefault(k, "")
        d.setdefault("tags", [])
        d.setdefault("images", {"cover": ""})
        d.setdefault("innocence", True)
        d["status"], d["archived"] = "ready", False
        d["schema_version"] = 2
    return d


def migrate_lorebook(d):
    d = dict(d) if isinstance(d, dict) else {"entries": []}
    if d.get("schema_version") in (None, 1):
        ents = []
        for e in d.get("entries", []):
            e = dict(e)
            kw = _list_of_str(e.get("keywords"))
            e.setdefault("title", kw[0] if kw else e.get("id", ""))
            e.setdefault("enabled", True)
            e.setdefault("archived", False)
            ents.append(e)
        d = {"schema_version": 2, "entries": ents}
    return d


# ---------------------------------------------------------------------- characters
@dataclass
class Character:
    id: str
    name: str
    short_name: str
    age: int
    gender: str = ""
    affiliation: str = ""
    rank: str = ""
    short_description: str = ""
    full_description: str = ""
    appearance: str = ""
    personality: str = ""
    speaking_style: str = ""
    backstory: str = ""
    goals: str = ""
    secrets: str = ""
    tags: list = field(default_factory=list)
    example_lines: list = field(default_factory=list)
    greeting: str = ""
    images: dict = field(default_factory=dict)
    status: str = "ready"
    archived: bool = False
    created: str = ""
    updated: str = ""

    @property
    def summary(self):            # Phase 2-3 name for the one-line description
        return self.short_description

    def card_text(self):
        """Every text of the card that reaches the model (prompt parts 1 and 2), for the childlike check."""
        return [self.name, self.short_name, self.gender, self.affiliation, self.rank, self.short_description,
                self.full_description, self.appearance, self.personality, self.speaking_style, self.backstory,
                self.goals, self.secrets, " ".join(self.tags)] + list(self.example_lines) + [self.greeting]

    @property
    def childlike(self):
        return childlike_flags(self.card_text())

    @property
    def is_minor(self):
        """Under 18 by age, or written as childlike (whatever the age says)."""
        return (self.age is not None and self.age < 18) or bool(self.childlike)

    @property
    def missing(self):
        out = [k for k in ("name", "short_name") if not getattr(self, k)]
        if self.age is None:
            out.append("age")
        return out

    @property
    def playable(self):
        return self.status == "ready" and not self.missing and not self.archived

    @classmethod
    def from_dict(cls, d, *, allow_draft=False):
        _version(d, "character")
        d = migrate_character(d)
        cid = _check_id(d, "chr", "character")
        status = _status(d)
        draft = status == "draft"
        if draft and not allow_draft:
            raise NotPlayable(f"character {cid} is a draft and cannot be played until it is finished")
        name = _str(d, "name").strip()
        if not name and not draft:
            raise DefinitionError(f"character {cid} needs a name")
        short = _str(d, "short_name").strip()
        if not short and name and NAME_RE.fullmatch(name.split()[-1]):
            short = name.split()[-1]      # Phase 2-3 fallback: the last word of the name, when it is plain letters
        if short and not NAME_RE.fullmatch(short):
            raise DefinitionError(f"character {cid}: short_name must be plain letters (used as the speaker label)")
        if not short and not draft:
            raise DefinitionError(f"character {cid} needs a short name")
        age = _check_age(d, "character", required=not draft)
        return cls(id=cid, name=name, short_name=short, age=age, status=status, archived=bool(d.get("archived")),
                   **{k: _str(d, k) for k in ("gender", "affiliation", "rank", "short_description",
                                              "full_description", "appearance", "personality", "speaking_style",
                                              "backstory", "goals", "secrets", "greeting", "created", "updated")},
                   tags=_list_of_str(d.get("tags")), example_lines=_list_of_str(d.get("example_lines")),
                   images=_images(d.get("images"), keys=("avatar",), lists=("gallery",), maps=("expressions",)))

    def to_dict(self):
        d = {f.name: getattr(self, f.name) for f in dc_fields(self)}
        return {"schema_version": SCHEMA_VERSION, **d}


# ---------------------------------------------------------------------- personas
@dataclass
class Player:
    """A persona: my player profile. I can have several; each chat uses one."""
    id: str
    name: str
    age: int
    gender: str = ""
    description: str = ""
    appearance: str = ""
    abilities: str = ""
    skills: str = ""
    background: str = ""
    images: dict = field(default_factory=dict)
    status: str = "ready"
    archived: bool = False
    created: str = ""
    updated: str = ""

    def card_text(self):
        """Every text of the persona that reaches the model, for the childlike check."""
        return [self.name, self.gender, self.description, self.appearance, self.abilities, self.skills,
                self.background]

    @property
    def childlike(self):
        return childlike_flags(self.card_text())

    @property
    def is_minor(self):
        return (self.age is not None and self.age < 18) or bool(self.childlike)

    @property
    def missing(self):
        out = [] if self.name else ["name"]
        if self.age is None:
            out.append("age")
        return out

    @property
    def playable(self):
        return self.status == "ready" and not self.missing and not self.archived

    @classmethod
    def from_dict(cls, d, *, allow_draft=False):
        _version(d, "profile")
        d = migrate_player(d)
        pid = _check_id(d, "ply", "profile")
        status = _status(d)
        draft = status == "draft"
        if draft and not allow_draft:
            raise NotPlayable(f"persona {pid} is a draft and cannot be played until it is finished")
        name = _str(d, "name").strip()
        if name and not NAME_RE.fullmatch(name):
            raise DefinitionError(f"profile {pid}: name must be plain letters")
        if not name and not draft:
            raise DefinitionError(f"profile {pid}: needs a name")
        return cls(id=pid, name=name, age=_check_age(d, "player", required=not draft), status=status,
                   archived=bool(d.get("archived")),
                   **{k: _str(d, k) for k in ("gender", "description", "appearance", "abilities", "skills",
                                              "background", "created", "updated")},
                   images=_images(d.get("images"), keys=("avatar",)))

    def to_dict(self):
        return {"schema_version": SCHEMA_VERSION, **{f.name: getattr(self, f.name) for f in dc_fields(self)}}


Persona = Player


# ---------------------------------------------------------------------- lore
@dataclass
class LoreEntry:
    id: str
    keywords: list
    text: str
    always_on: bool = False
    known_by: object = "everyone"
    title: str = ""
    enabled: bool = True
    archived: bool = False

    def to_dict(self):
        return {f.name: getattr(self, f.name) for f in dc_fields(self)}


# ---------------------------------------------------------------------- stories
PANEL_PLACES = ("status", "card")
PANEL_KINDS = ("text", "list", "player", "relationships")
PANEL_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
MAX_EXTRAS = 20
# Extras have no age. A label naming a child makes the story count as having someone under 18 (Story.childlike).
KID_EXTRA_RE = re.compile(r"\b(?:child|children|kids?|boys?|girls?|lads?|lass(?:es)?|little|young|youths?|"
                          r"students?|pupils?|bab(?:y|ies)|toddlers?|infants?|teens?|teenagers?|minors?|"
                          r"school ?(?:girl|boy|child|kid)s?|orphans?)\b", re.I)


def _extras(v):
    """story.json "extras": a list of role labels (plain letters, used as speaker labels). Missing or not a list:
    None (the built-in list). Bad labels and duplicates are dropped; at most MAX_EXTRAS."""
    if not isinstance(v, list):
        return None
    out = []
    for x in v:
        if isinstance(x, str):
            x = " ".join(x.split())
            if NAME_RE.fullmatch(x) and x.lower() not in {o.lower() for o in out}:
                out.append(x)
    return out[:MAX_EXTRAS]


@dataclass
class Story:
    id: str
    mode: str
    title: str = ""
    short_description: str = ""
    full_description: str = ""
    tags: list = field(default_factory=list)
    images: dict = field(default_factory=dict)
    setting: str = ""
    rules: str = ""
    tone: str = ""
    innocence: bool = True
    character_ids: list = field(default_factory=list)
    player_role: str = ""
    player_roles: dict = field(default_factory=dict)
    starting_scenarios: list = field(default_factory=list)
    panel_fields: list = field(default_factory=list)
    status: str = "ready"
    archived: bool = False
    created: str = ""
    updated: str = ""
    lore: list = field(default_factory=list)
    # Phase 4 part B: role labels unnamed minor people may speak with in story mode ("Guard"). None means the
    # built-in list (content.DEFAULT_EXTRAS); [] turns extras off. Never stored when None.
    extras: list = None

    @property
    def extra_labels(self):
        from .content import DEFAULT_EXTRAS
        return list(DEFAULT_EXTRAS) if self.extras is None else list(self.extras)

    def card_text(self):
        """The story's texts that reach the model: descriptions, setting, rules, tone, the player's role, starting
        scenarios and the lore entries in play."""
        out = [self.title, self.short_description, self.full_description, self.setting, self.rules, self.tone,
               self.player_role, " ".join(self.tags)] + [v for v in self.player_roles.values()]
        out += [s.get("name", "") for s in self.starting_scenarios] + \
            [s.get("text", "") for s in self.starting_scenarios]
        out += [t for e in self.lore for t in (e.title, e.text)]
        out += list(self.extras or [])
        return out

    @property
    def childlike(self):
        """Childlike phrases in the story's own texts. Any hit means the story counts as having someone under 18
        in it (PromptBuilder.minors), whatever the characters' ages say. An extra labelled as a child ("Little
        Girl", "Stable Boy") counts too: extras have no age, so a child extra makes the story count as having a
        minor in it."""
        return sorted(set(childlike_flags(self.card_text()) +
                          [f"extra: {x}" for x in (self.extras or []) if KID_EXTRA_RE.search(x)]))

    @property
    def opening_scene(self):      # Phase 2-3 name: the Default starting scenario's text
        return self.scenario("default")["text"]

    def scenario(self, scenario_id="default"):
        for s in self.starting_scenarios:
            if s["id"] == scenario_id:
                return s
        return self.starting_scenarios[0]

    @property
    def missing(self):
        out = [] if self.title else ["title"]
        if not self.character_ids:
            out.append("character_ids")
        return out

    @property
    def playable(self):
        return self.status == "ready" and not self.missing and not self.archived

    @classmethod
    def from_dict(cls, d, *, allow_draft=False):
        _version(d, "story")
        d = migrate_story(d)
        sid = _check_id(d, "sty", "story")
        status = _status(d)
        draft = status == "draft"
        if draft and not allow_draft:
            raise NotPlayable(f"story {sid} is a draft and cannot be played until it is finished")
        mode = d.get("mode")
        ids = _list_of_str(d.get("character_ids"))
        if mode not in ("character", "story"):
            raise DefinitionError(f"story {sid}: mode must be 'character' or 'story'")
        if not ids and not draft:
            raise DefinitionError(f"story {sid}: needs character_ids")
        if mode == "character" and len(ids) > 1:
            raise DefinitionError(f"story {sid}: character mode needs exactly one character")
        scen = []
        for s in d.get("starting_scenarios", []):
            if isinstance(s, dict) and isinstance(s.get("id"), str) and re.fullmatch(r"[a-z0-9_]{1,32}", s["id"]):
                scen.append({"id": s["id"], "name": _str(s, "name") or s["id"], "text": _str(s, "text"),
                             "present": [c for c in _list_of_str(s.get("present")) if c in ids] or list(ids),
                             "state": {k: v for k, v in (s.get("state") or {}).items()
                                       if isinstance(k, str) and isinstance(v, (str, list))}})
        if not any(s["id"] == "default" for s in scen):
            scen.insert(0, {"id": "default", "name": "Default", "text": "", "present": list(ids), "state": {}})
        panel = []
        for f in d.get("panel_fields", []):
            if not isinstance(f, dict) or not PANEL_KEY_RE.match(str(f.get("key", ""))):
                continue
            kind = f.get("kind", "text") if f.get("kind") in PANEL_KINDS else "text"
            place = f.get("place", "card") if f.get("place") in PANEL_PLACES else "card"
            panel.append({"key": f["key"], "label": _str(f, "label") or f["key"], "start": f.get("start", ""),
                          "place": place, "kind": kind})
        inn = d.get("innocence", True)
        return cls(id=sid, mode=mode, character_ids=ids, status=status, archived=bool(d.get("archived")),
                   innocence=inn if isinstance(inn, bool) else True,
                   player_roles={k: v for k, v in (d.get("player_roles") or {}).items() if isinstance(v, str)},
                   tags=_list_of_str(d.get("tags")), images=_images(d.get("images"), keys=("cover",)),
                   starting_scenarios=scen, panel_fields=panel, extras=_extras(d.get("extras")),
                   **{k: _str(d, k) for k in ("title", "short_description", "full_description", "setting", "rules",
                                              "tone", "player_role", "created", "updated")})

    def to_dict(self):
        d = {f.name: getattr(self, f.name) for f in dc_fields(self) if f.name != "lore"}
        if d.get("extras") is None:
            d.pop("extras", None)          # the built-in list: not written, so files stay as they were
        return {"schema_version": SCHEMA_VERSION, **d}


def lore_from_dict(d):
    d = migrate_lorebook(d)
    out = []
    for e in d.get("entries", []):
        if not isinstance(e, dict) or not isinstance(e.get("id"), str):
            continue
        kb = e.get("known_by", "everyone")
        out.append(LoreEntry(id=e["id"], keywords=_list_of_str(e.get("keywords")), text=_str(e, "text"),
                             always_on=bool(e.get("always_on")),
                             known_by=kb if kb == "everyone" or isinstance(kb, (list, str)) else "everyone",
                             title=_str(e, "title"), enabled=e.get("enabled", True) is not False,
                             archived=bool(e.get("archived"))))
    return out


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
    """Loads PLAYABLE definitions from userdata/ by id (drafts and archived titles are refused).
    Paths are built from ids only, never names. Editing, drafts and pictures: server/library/."""

    FILES = {"characters": "character.json", "players": "profile.json", "stories": "story.json"}

    def __init__(self, root):
        self.root = root

    def _path(self, kind, i, fname):
        prefix = {"characters": "chr", "players": "ply", "stories": "sty"}[kind]
        if not ID_RE.match(i or "") or not i.startswith(prefix + "_"):
            raise DefinitionError(f"bad id {i!r}")
        return os.path.join(self.root, kind, i, fname)

    @staticmethod
    def _playable(obj, what, allow_draft):
        if allow_draft:
            return obj
        if obj.archived:
            raise NotPlayable(f"{what} {obj.id} is archived; restore it before playing")
        if obj.missing:
            raise NotPlayable(f"{what} {obj.id} cannot be played yet; missing: {', '.join(obj.missing)}")
        return obj

    def character(self, i, allow_draft=False):
        c = Character.from_dict(read_json(self._path("characters", i, "character.json")), allow_draft=allow_draft)
        return self._playable(c, "character", allow_draft)

    def player(self, i, allow_draft=False):
        p = Player.from_dict(read_json(self._path("players", i, "profile.json")), allow_draft=allow_draft)
        return self._playable(p, "persona", allow_draft)

    def story(self, i, allow_draft=False):
        """A story is playable only when it is ready, not archived, and every one of its characters is playable."""
        st = Story.from_dict(read_json(self._path("stories", i, "story.json")), allow_draft=allow_draft)
        self._playable(st, "story", allow_draft)
        if not allow_draft:
            for cid in st.character_ids:
                try:
                    self.character(cid)
                except NotPlayable as e:
                    raise NotPlayable(f"story {st.id} cannot be played: {e}") from e
                except (OSError, ValueError) as e:
                    raise NotPlayable(f"story {st.id} cannot be played: character {cid} could not be loaded ({e})")                         from e
        lp = self._path("stories", i, "lorebook.json")
        if os.path.exists(lp):
            st.lore = [e for e in lore_from_dict(read_json(lp)) if e.enabled and not e.archived]
        return st
