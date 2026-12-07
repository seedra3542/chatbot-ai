"""Account settings: userdata/settings.json (STRUCTURE.md, settings.json schema 1).

- load_settings(userdata): the stored settings, with defaults for anything missing or invalid. Never fails on a bad file.
- save_settings(userdata, changes): checks and saves a partial update. chat_defaults are merged key by key;
  slash_commands replaces the whole set. adult_confirmed and adult_confirmed_at are NEVER changed here: whatever the
  caller passes for them is ignored and the stored values are kept.
- set_adult_confirmed(userdata, on): the only code path that changes the 18+ flag. Only server/library/admin.py calls
  it, after a typed confirmation on this PC. It is a self-declaration, not real age verification.
- chat_defaults(userdata): the dict to copy into a new chat's settings.
- Saving changes only the keys being saved. Everything else in the file is written back exactly as it was, even a
  value load_settings ignores until it is fixed (so a typo in one slash command never erases the others). If the
  file is not valid JSON, nothing is saved (SettingsError) until it is fixed by hand.
"""
import copy
import datetime
import os
import re

from ..engine.models import ID_RE, read_json, write_json_atomic

SETTINGS_SCHEMA = 1
FILE = "settings.json"

# Built-in chat commands. Custom slash commands may not use these names. The CLI uses this list too.
BUILTIN_COMMANDS = (
    "/regen", "/resume", "/notes", "/present", "/length", "/stats", "/quit", "/mem", "/history", "/edit", "/delete",
    "/delete-after",
    "/branches", "/switch", "/backup", "/export", "/import", "/help", "/settings", "/stop", "/continue", "/swipe",
    "/branch", "/pin", "/rate", "/resend", "/trash", "/restore", "/copy", "/note", "/auto", "/scenario", "/style",
    "/depth", "/avatar", "/images", "/info", "/level", "/innocence", "/extras",
)
SLASH_RE = re.compile(r"^/[a-z][a-z0-9_-]{0,20}$")
SLASH_TEXT_MAX = 500
MAX_SLASH_COMMANDS = 100

LENGTHS = ("short", "normal")
DEPTHS = ("brief", "normal", "rich")         # the same values as server/memory/store.py DEPTHS
WRITING_STYLES = ("default", "novel", "casual", "dramatic", "slow_burn")
STYLE_TEXT_MAX = 600                           # the same limit as store.MAX_STYLE_TEXT

DEFAULTS = {
    "schema_version": SETTINGS_SCHEMA,
    "adult_confirmed": False,
    "adult_confirmed_at": None,
    "slash_commands": {},
    "show_speaker_images": True,
    "auto_progress": False,
    "chat_defaults": {"length": "normal", "depth": "normal", "writing_style": "default", "writing_style_text": "",
                      "speaker_images": True, "innocence": None, "persona_id": None},
}
PROTECTED = ("adult_confirmed", "adult_confirmed_at")


class SettingsError(ValueError):
    pass


def _path(userdata):
    return os.path.join(userdata, FILE)


# ---------------------------------------------------------------------- checks (each raises SettingsError)
def check_slash_commands(v):
    if not isinstance(v, dict):
        raise SettingsError("slash_commands must be a mapping of /name to text")
    if len(v) > MAX_SLASH_COMMANDS:
        raise SettingsError(f"at most {MAX_SLASH_COMMANDS} slash commands")
    out = {}
    for name, text in v.items():
        if not isinstance(name, str) or not SLASH_RE.match(name):
            raise SettingsError(f"bad slash command name {name!r}: use / then a lowercase letter, then up to 20 "
                                "lowercase letters, digits, - or _")
        if name in BUILTIN_COMMANDS:
            raise SettingsError(f"{name} is a built-in command and cannot be replaced")
        if not isinstance(text, str) or not text.strip():
            raise SettingsError(f"{name} needs some text")
        if len(text) > SLASH_TEXT_MAX:
            raise SettingsError(f"{name} text is too long ({len(text)} characters; the limit is {SLASH_TEXT_MAX})")
        out[name] = text
    return out


def _check_bool(k, v):
    if not isinstance(v, bool):
        raise SettingsError(f"{k} must be true or false")
    return v


def check_chat_defaults(v, base=None):
    """Merge a partial chat_defaults dict onto `base` (default: the built-in defaults) and check it."""
    if not isinstance(v, dict):
        raise SettingsError("chat_defaults must be a mapping")
    out = copy.deepcopy(base if base is not None else DEFAULTS["chat_defaults"])
    for k, x in v.items():
        if k not in DEFAULTS["chat_defaults"]:
            raise SettingsError(f"unknown chat default {k!r}")
        if k == "length" and x not in LENGTHS:
            raise SettingsError(f"length must be one of: {', '.join(LENGTHS)}")
        if k == "depth" and x not in DEPTHS:
            raise SettingsError(f"depth must be one of: {', '.join(DEPTHS)}")
        if k == "writing_style" and x not in WRITING_STYLES:
            raise SettingsError(f"writing_style must be one of: {', '.join(WRITING_STYLES)}")
        if k == "writing_style_text" and (not isinstance(x, str) or len(x) > STYLE_TEXT_MAX):
            raise SettingsError(f"writing_style_text must be text of at most {STYLE_TEXT_MAX} characters")
        if k == "speaker_images":
            _check_bool(k, x)
        if k == "innocence" and x is not None and not isinstance(x, bool):
            raise SettingsError("innocence must be true, false or null (null means: use the story's value)")
        if k == "persona_id" and x is not None and (not isinstance(x, str) or not ID_RE.match(x)
                                                    or not x.startswith("ply_")):
            raise SettingsError("persona_id must be a persona id (ply_...) or null")
        out[k] = x
    return out


# ---------------------------------------------------------------------- load / save
def load_settings(userdata):
    """Stored settings with defaults filled in. A bad value falls back to its default (the file is not changed)."""
    out = copy.deepcopy(DEFAULTS)
    p = _path(userdata)
    try:
        raw = read_json(p) if os.path.exists(p) else {}
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    out["adult_confirmed"] = raw.get("adult_confirmed") is True
    at = raw.get("adult_confirmed_at")
    out["adult_confirmed_at"] = at if out["adult_confirmed"] and isinstance(at, str) else None
    try:
        out["slash_commands"] = check_slash_commands(raw.get("slash_commands", {}))
    except SettingsError:
        pass
    for k in ("show_speaker_images", "auto_progress"):
        if isinstance(raw.get(k), bool):
            out[k] = raw[k]
    cd = raw.get("chat_defaults")
    if isinstance(cd, dict):
        for k, v in cd.items():
            try:
                out["chat_defaults"] = check_chat_defaults({k: v}, out["chat_defaults"])
            except SettingsError:
                pass
    return out


def _raw_for_writing(userdata):
    """The file as it is, to change some keys in. A missing file is {}. A file that is not a JSON object raises
    SettingsError: writing over it would lose everything I wrote in it."""
    p = _path(userdata)
    if not os.path.exists(p):
        return {}
    try:
        raw = read_json(p)
    except (OSError, ValueError) as e:
        raise SettingsError(f"{p} could not be read as JSON ({e}). Fix it by hand (or delete it to start again); "
                            "nothing was saved") from e
    if not isinstance(raw, dict):
        raise SettingsError(f"{p} must hold a JSON object. Fix it by hand; nothing was saved")
    return raw


def save_settings(userdata, changes):
    """Check and save a partial update. Returns the settings now in effect (load_settings). Raises SettingsError
    (nothing written). adult_confirmed / adult_confirmed_at in `changes` are ignored: the stored values are always
    kept. Keys that are not being saved stay in the file exactly as they were."""
    if not isinstance(changes, dict):
        raise SettingsError("settings must be a mapping")
    cur = load_settings(userdata)
    raw = _raw_for_writing(userdata)
    new = copy.deepcopy(raw)
    for k, v in changes.items():
        if k in PROTECTED or k == "schema_version":
            continue
        if k == "slash_commands":
            new[k] = check_slash_commands(v)
        elif k in ("show_speaker_images", "auto_progress"):
            new[k] = _check_bool(k, v)
        elif k == "chat_defaults":
            check_chat_defaults(v, cur["chat_defaults"])
            cd = copy.deepcopy(raw.get("chat_defaults")) if isinstance(raw.get("chat_defaults"), dict) else {}
            cd.update(v)                  # only the keys being saved; the others stay as they are in the file
            new[k] = cd
        else:
            raise SettingsError(f"unknown setting {k!r}")
    new["schema_version"] = SETTINGS_SCHEMA
    write_json_atomic(_path(userdata), new)
    return load_settings(userdata)


def set_adult_confirmed(userdata, on):
    """The ONLY way to change the 18+ self-declaration in code. Called by admin.py after a typed confirmation.
    Only adult_confirmed and adult_confirmed_at change; the rest of the file stays as it is. Returns the settings now
    in effect. Raises SettingsError when the file is not valid JSON (it is not overwritten)."""
    if not isinstance(on, bool):
        raise SettingsError("adult_confirmed must be true or false")
    raw = _raw_for_writing(userdata)
    raw["adult_confirmed"] = on
    raw["adult_confirmed_at"] = datetime.datetime.now().isoformat(timespec="seconds") if on else None
    raw["schema_version"] = SETTINGS_SCHEMA
    write_json_atomic(_path(userdata), raw)
    return load_settings(userdata)


def chat_defaults(userdata):
    """A fresh copy of the defaults to put into a new chat's settings."""
    return copy.deepcopy(load_settings(userdata)["chat_defaults"])
