"""The info panel, status line and speaker cards (Phase 4 part B).

Built only from SAVED data: the state and relationships stored for the active branch (or up to a given reply), the
story's panel_fields, the persona and the character cards. Never from the text of a reply, and the model never writes
them directly (it proposes changes during extraction, and the code checks them: server/memory/extract.py).

- status_line(story, state): the story's status fields joined with " | ", e.g. "Day 1 | Monday | rain | Homeroom 117"
- info_card(story, state, player, relationships, characters): the card's sections, in the story's order
- speaker_card(character, expression, images): the speaker's portrait, name, affiliation and rank
- panel_at(store, chat_id, story, player, characters, message_id): both, as they were at one reply
"""
import os

from ..engine import content, safety
from .extract import ENGINE_KEYS, as_list

EXPRESSIONS = ("neutral", "happy", "angry", "sad")


def _value(field, state):
    """A text or list field's value: the saved state, or the field's start value."""
    key = field.get("key")
    raw = state[key] if key in state and key not in ENGINE_KEYS else field.get("start", "")
    if field.get("kind") == "list":
        return as_list(raw)
    if isinstance(raw, list):
        return ", ".join(as_list(raw))
    return " ".join(str(raw if raw is not None else "").split())


def status_line(story, state):
    """The status line shown at the start of a reply: the story's fields with place 'status' (text or list), joined
    with ' | '. Empty values are skipped; no fields gives ''."""
    parts = []
    for f in getattr(story, "panel_fields", None) or []:
        if not isinstance(f, dict) or f.get("place") != "status" or f.get("kind", "text") not in ("text", "list"):
            continue
        v = _value(f, state or {})
        v = ", ".join(v) if isinstance(v, list) else v
        if v and v != "-":
            parts.append(v)
    return " | ".join(parts)


def relationship_text(name, score, label):
    """'Name [score / label]', or 'Name [score]' without a label."""
    return f"{name} [{score} / {label}]" if label else f"{name} [{score}]"


def info_card(story, state, player, relationships, characters):
    """The info card's sections (fields with place 'card', in the story's order). Each section is a dict:
    - text:          {"key", "label", "kind": "text", "value"}
    - list:          {"key", "label", "kind": "list", "items"}
    - player:        {"key", "label", "kind": "player", "name", "gender", "age", "avatar"}
    - relationships: {"key", "label", "kind": "relationships", "rows": [{"character_id", "name", "score", "label",
                      "mood", "text"}]}: how each of the story's characters feels about the player character, in the
                      story's cast order ('text' is 'Name [score / label]')
    relationships: rows from ChatStore.relationships for the same branch. characters: id -> Character."""
    state = state or {}
    toward_player = {r["from_id"]: r for r in relationships or [] if r.get("to_id") == getattr(player, "id", None)}
    out = []
    for f in getattr(story, "panel_fields", None) or []:
        if not isinstance(f, dict) or f.get("place", "card") != "card":
            continue
        kind = f.get("kind", "text")
        base = {"key": f.get("key"), "label": f.get("label") or f.get("key"), "kind": kind}
        if kind == "text":
            out.append({**base, "value": _value(f, state)})
        elif kind == "list":
            out.append({**base, "items": _value(f, state)})
        elif kind == "player":
            images = getattr(player, "images", None) or {}
            out.append({**base, "name": getattr(player, "name", ""), "gender": getattr(player, "gender", ""),
                        "age": getattr(player, "age", None), "avatar": images.get("avatar", "") or ""})
        elif kind == "relationships":
            rows = []
            for cid in getattr(story, "character_ids", None) or []:
                c = characters.get(cid)
                if c is None:
                    continue
                r = toward_player.get(cid) or {}
                score, label = int(r.get("score") or 0), r.get("label") or ""
                rows.append({"character_id": cid, "name": c.short_name, "score": score, "label": label,
                             "mood": r.get("mood") or "", "text": relationship_text(c.short_name, score, label)})
            out.append({**base, "rows": rows})
    return out


def render_card(sections):
    """Plain text lines for an info card (for the command line)."""
    lines = []
    for s in sections:
        if s["kind"] == "text":
            lines.append(f"{s['label']}: {s['value'] or '-'}")
        elif s["kind"] == "list":
            lines.append(f"{s['label']}: {', '.join(s['items']) or '-'}")
        elif s["kind"] == "player":
            bits = [x for x in (s["name"], s["gender"], str(s["age"]) if s["age"] is not None else "") if x]
            lines.append(f"{s['label']}: {', '.join(bits)}")
        elif s["kind"] == "relationships":
            lines.append(f"{s['label']}: " + (", ".join(r["text"] for r in s["rows"]) or "-"))
    return lines


def speaker_card(character, expression="neutral", images=None, *, name=None):
    """Data for a speaker card / the portrait on a speech block. character: a Character, or None for an extra
    (e.g. "Guard"; give its name). expression: neutral, happy, angry or sad (anything else counts as neutral).
    images: a function (character_id, expression) -> picture path or None, e.g.
    lambda cid, e: library.picture_path("character", cid, e); it falls back from the expression to neutral to the
    avatar. No picture gives placeholder: True (the app shows its placeholder image).
    Returns {"character_id", "name", "short_name", "affiliation", "rank", "expression", "image", "placeholder",
    "extra"}. "expression" is the picture actually chosen: the asked one, "neutral" or "avatar" (None if none)."""
    expression = expression if expression in EXPRESSIONS else "neutral"
    if character is None:
        return {"character_id": None, "name": name or "", "short_name": name or "", "affiliation": "", "rank": "",
                "expression": None, "image": None, "placeholder": True, "extra": True}
    pics = getattr(character, "images", None) or {}
    ex = pics.get("expressions") if isinstance(pics.get("expressions"), dict) else {}
    if ex.get(expression):
        used = expression
    elif ex.get("neutral"):
        used = "neutral"
    elif pics.get("avatar"):
        used = "avatar"
    else:
        used = None
    path = None
    if images is not None and used is not None:
        try:
            path = images(character.id, expression)
        except Exception:            # a missing or unreadable picture shows the placeholder
            path = None
    if path is None:
        used = None
    else:
        # the picture actually shown: the callback falls back when a file is missing, so name it from the path
        base = os.path.basename(str(path))
        used = next((k for k, name in ((expression, ex.get(expression)), ("neutral", ex.get("neutral")),
                                       ("avatar", pics.get("avatar"))) if name and name == base), used)
    return {"character_id": character.id, "name": character.name, "short_name": character.short_name,
            "affiliation": getattr(character, "affiliation", "") or "", "rank": getattr(character, "rank", "") or "",
            "expression": used, "image": path, "placeholder": path is None, "extra": False}


def panel_at(store, chat_id, story, player, characters, message_id=None):
    """The status line and info card as they were at one reply (default: the active leaf): state and relationships
    of the messages up to and including it. Returns {"status": str, "card": [sections]}."""
    if message_id is None:
        active = store.active_ids(chat_id)
    else:
        active = {m["id"] for m in store.path(chat_id, message_id)}
    state = store.state(chat_id, active=active)
    rels = store.relationships(chat_id, active=active)
    if content.level(story, characters, player).level == "none":
        # under the under-18 rules, a romantic label or mood saved while the level was higher is not shown
        rels = [{**r, "label": "" if safety.sexual_or_romantic(r.get("label") or "") else r.get("label"),
                 "mood": "" if safety.sexual_or_romantic(r.get("mood") or "") else r.get("mood")} for r in rels]
    return {"status": status_line(story, state), "card": info_card(story, state, player, rels, characters)}
