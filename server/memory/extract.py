"""Memory extraction: after a reply, ONE call (on the background slot) returns validated JSON with new or changed
facts, who enters and leaves, state changes, list changes for the info panel and relationship changes. Side notes and
() lines are never sent to it.

Phase 4 part B:
- relationships carry a score change (-1..+1 a turn, up to -3..+3 for a major event with a reason) and a short label;
  the code keeps scores within -5..+5 (validate) and stores the change, so scores follow branches and the trash
- the cast is tracked as enters / leaves (cast members only; extras are never tracked). The code checks them against
  who was present. A /present the player set on the same exchange is never overridden (apply)
- the story's panel fields: text fields are state keys (state), list fields get add / remove changes (lists)
- improvement 1 ([improvements] extract_filter): facts that are routine actions with no lasting effect are dropped
  by a scoring step (lasting_score). With the flag off, the facts are kept exactly as before."""
import collections
import json
import re

from .db import now

from ..engine.safety import neutralise, sexual_or_romantic

PROTECTED_KEYS = {"age", "rank", "name", "gender", "affiliation", "short_name", "id"}
KEY_RE = re.compile(r"^[a-z][a-z_]{0,24}(?::[A-Za-z' -]{1,31})?$")
STORY_KEYS = {"location", "time", "weather"}      # plus mood:<cast name> and the story's panel field keys
ENGINE_KEYS = {"present", "once_notes"}           # written by the engine only: never by extraction or a panel field

SCORE_MIN, SCORE_MAX = -5, 5
STEP, MAJOR_STEP = 1, 3          # how far a score may move in one turn (normal / major event with a reason)
LABEL_MAX_WORDS = 4
LABEL_MAX_CHARS = 40
TEXT_VALUE_MAX = 80              # a text panel field (or any state value) is one short line
LIST_ITEM_MAX = 60
LIST_MAX_ITEMS = 30
LIST_MAX_ADDS = 6                # items one exchange may add to one list
TRIVIA_THRESHOLD = -0.3          # facts scoring below this are dropped when extract_filter is on


def allowed_key(key, names, panel_keys=()):
    """Allow-list of state keys extraction may write (never engine keys such as present or once_notes, even when a
    story names a panel field that way)."""
    if key in ENGINE_KEYS or key.lower() in PROTECTED_KEYS:
        return False
    if key in STORY_KEYS or key in panel_keys:
        return True
    if key.startswith("mood:") and key.split(":", 1)[1] in names:
        return True
    return False


def story_state(state, panel_keys=()):
    """The part of the state that is story content (shown to the extraction model). Engine keys are left out."""
    return {k: v for k, v in state.items() if k in STORY_KEYS or k in panel_keys or k.startswith("mood:")}


def panel_keys_of(story):
    """(text_keys, list_keys): the story's panel fields that extraction may change. 'player' and 'relationships'
    fields are built from the persona and the relationships table, never from state."""
    text, lists = [], []
    for f in getattr(story, "panel_fields", None) or []:
        if not isinstance(f, dict) or not f.get("key") or f["key"] in ENGINE_KEYS or                 str(f["key"]).lower() in PROTECTED_KEYS:
            continue
        if f.get("kind", "text") == "text":
            text.append(f["key"])
        elif f.get("kind") == "list":
            lists.append(f["key"])
    return text, lists


def as_list(value):
    """A list field's value as a list of strings (a start value may be written as one string)."""
    if isinstance(value, list):
        return [" ".join(str(x).split()) for x in value if str(x).strip()]
    if isinstance(value, str) and value.strip():
        return [" ".join(value.split())]
    return []


def list_values(story, state):
    """Current value of every list field: the saved state, or the field's start value."""
    out = {}
    for f in getattr(story, "panel_fields", None) or []:
        if isinstance(f, dict) and f.get("kind") == "list" and f.get("key"):
            out[f["key"]] = as_list(state[f["key"]]) if f["key"] in state else as_list(f.get("start"))
    return out


_FACTS = """- facts: new or changed facts that will still matter later (names, family, promises, secrets told, injuries,
  possessions, gifts, plans, places, debts, passwords, hiding places, important events). One short sentence each,
  third person, names instead of pronouns. Do NOT record routine actions (training, chores, orders, glances,
  gestures, moods of the moment, small talk). For a change, write only the new fact ("The east gate password is now
  iron moon.") and set replaces. Skip facts already listed under "Known facts" unless they changed. Often there is
  nothing worth recording: then return no facts. At most 4."""

# improvement 1: the same rule, stricter (used only with [improvements] extract_filter = true)
_FACTS_STRICT = _FACTS + """
  Before writing a fact, ask: will it still matter ten exchanges from now? Orders of the moment ("stand", "again"),
  corrections of a stance or form, greetings, bows, nods, looks, walking, sitting down, and who watched whom never
  matter later: leave them out."""

_REST = """- known_by: the characters who saw it happen or were told in this exchange. Only characters who were there.
- replaces: if a fact changes an older one in "Known facts", give that fact's number; otherwise null.
- importance: 1 (minor detail) to 5 (crucial to the story).
- enters: cast members who were NOT present at the start and arrive during the exchange. leaves: cast members who
  were present and the text says they walk out or leave. Each name at most once. Usually nobody comes or goes:
  then both are empty.
- state: things that are true right now, as key/value pairs. Keys: location, time, weather, or mood:Name
  (one or two words, e.g. "mood:Soha" = "anxious"), or a story field listed below. When the place or the time of
  day changes (a new room, evening, the next morning), write the new value. Never change anyone's age or rank.
- lists: changes to the story's list fields listed below (like an inventory): items to add, and items to remove
  (only items already in the list). Leave it empty when nothing changed.
- relationships: one entry for EACH cast member present at the start, about how they feel toward the user's
  character after this exchange (from = that cast member, to = the user's character), and, only if it clearly
  changed, an entry between two cast members. Each entry: mood, label (a short name for the relationship, at most
  4 words, e.g. "Wary Respect"), change (+1 if the exchange made them like, trust or respect the user's character
  more, -1 if less, 0 if nothing changed, which is common; major: true and up to -3 or +3 only for a big event such
  as a life saved, a betrayal or a confession), reason (what happened, or "nothing new")."""

SYSTEM = ("You keep the memory of an interactive story. Read the newest exchange and write down only what matters\n"
          "for later. Output JSON only.\n\n" + _FACTS + "\n" + _REST)
SYSTEM_STRICT = ("You keep the memory of an interactive story. Read the newest exchange and write down only what "
                 "matters\nfor later. Output JSON only.\n\n" + _FACTS_STRICT + "\n" + _REST)


def schema(names, list_keys=(), cast_names=None, min_relationships=0):
    """names: cast short names + the player's name. cast_names: who can enter or leave (default: names).
    min_relationships: at least this many relationship entries (one per cast member present at the start)."""
    name = {"type": "string", "enum": names}
    cast = {"type": "string", "enum": list(cast_names) if cast_names else names}
    props = {
        "facts": {"type": "array", "maxItems": 6, "items": {
            "type": "object",
            "properties": {"text": {"type": "string", "maxLength": 240},
                           "known_by": {"type": "array", "items": name, "maxItems": 8},
                           "replaces": {"type": ["integer", "null"]},
                           "importance": {"type": "integer", "minimum": 1, "maximum": 5}},
            "required": ["text", "known_by", "replaces", "importance"]}},
        # at most one entry per cast member (the model used to repeat the names until the limit)
        "enters": {"type": "array", "items": cast, "maxItems": max(1, len(cast["enum"]))},
        "leaves": {"type": "array", "items": cast, "maxItems": max(1, len(cast["enum"]))},
        "state": {"type": "array", "maxItems": 6, "items": {
            "type": "object",
            "properties": {"key": {"type": "string", "maxLength": 40},
                           "value": {"type": "string", "maxLength": TEXT_VALUE_MAX}},
            "required": ["key", "value"]}},
        "relationships": {"type": "array", "minItems": max(0, int(min_relationships)),
                          "maxItems": max(4, int(min_relationships) + 2), "items": {
            "type": "object",
            "properties": {"from": name, "to": name, "mood": {"type": "string", "maxLength": 30},
                           "label": {"type": "string", "maxLength": LABEL_MAX_CHARS},
                           "change": {"type": "integer", "minimum": -MAJOR_STEP, "maximum": MAJOR_STEP},
                           "major": {"type": "boolean"},
                           "reason": {"type": "string", "maxLength": 120}},
            "required": ["from", "to", "mood", "label", "change", "major", "reason"]}},
        # Phase 3 form (the cast at the end). Still accepted, no longer asked for: enters / leaves replace it.
        "present": {"type": "array", "items": name, "maxItems": 12},
    }
    required = ["facts", "enters", "leaves", "state", "relationships"]
    if list_keys:
        props["lists"] = {"type": "array", "maxItems": 4, "items": {
            "type": "object",
            "properties": {"key": {"type": "string", "enum": list(list_keys)},
                           "add": {"type": "array", "maxItems": LIST_MAX_ADDS,
                                   "items": {"type": "string", "maxLength": LIST_ITEM_MAX}},
                           "remove": {"type": "array", "maxItems": LIST_MAX_ADDS,
                                      "items": {"type": "string", "maxLength": LIST_ITEM_MAX}}},
            "required": ["key", "add", "remove"]}}
        required.insert(4, "lists")
    return {"type": "object", "properties": props, "required": required}


def build_prompt(*, chars, player, present_ids, state, candidates, player_text, reply_text, panel_keys=(),
                 list_keys=(), lists=None, strict=False, labels=None, relations=None):
    """chars: id -> Character. candidates: existing memories that may be updated (shown with numbers).
    panel_keys: the story's text fields (state keys); list_keys / lists: its list fields and their current items.
    strict: the stricter fact rule (improvement 1). labels: key -> label for the story fields.
    relations: {(from_id, to_id): {"score", "label"}} on this branch before the exchange; the ones toward the player
    are shown, so the model keeps a label that still fits."""
    cast = "\n".join(f"- {c.short_name}: {c.name}, age {c.age}" + (f", {c.rank}" if c.rank else "")
                     for c in chars.values())
    present = ", ".join(chars[i].short_name for i in present_ids if i in chars) or "nobody"
    st = "\n".join(f"- {k}: {v}" for k, v in story_state(state, panel_keys).items()) or "- (nothing yet)"
    known = "\n".join(f"[{m['id']}] {m['text']}" for m in candidates) or "(none)"
    labels = labels or {}
    fields = ""
    if panel_keys or list_keys:
        rows = [f"- {k} ({labels.get(k, k)}): text, now {state.get(k, '') or '-'}" for k in panel_keys]
        rows += [f"- {k} ({labels.get(k, k)}): list, now {', '.join((lists or {}).get(k, [])) or '(empty)'}"
                 for k in list_keys]
        fields = "Story fields:\n" + "\n".join(rows) + "\n\n"
    feel = ""
    rows = [f"- {chars[a].short_name}: {int(r.get('score') or 0):+d}" + (f", {r['label']}" if r.get("label") else "")
            for (a, b), r in (relations or {}).items() if b == player.id and a in chars]
    if rows:
        feel = f"Feelings toward {player.name} now:\n" + "\n".join(rows) + "\n\n"
    user = (f"Cast:\n{cast}\n- {player.name}: the user's character, age {player.age}\n\n"
            f"Present at the start: {present} and {player.name}\n\nCurrent state:\n{st}\n\n{fields}{feel}"
            f"Known facts:\n{known}\n\nNewest exchange:\n[{player.name}]\n{player_text}\n\n[Story]\n{reply_text}")
    system = SYSTEM_STRICT if strict else SYSTEM
    return (f"<|turn>system\n{system}<turn|>\n<|turn>user\n{neutralise(user)}<turn|>\n<|turn>model\n")


# ---------------------------------------------------------------------------------------------- trivia filter
# Improvement 1. A fact scores up for cues of a lasting effect and down for cues of a routine action of the moment.
# The model's importance and how new the fact is (against known facts) count too. Facts below TRIVIA_THRESHOLD are
# dropped. A fact that replaces an older one is always kept (it records a change).
_LASTING = [
    (1.2, r"\b(promis\w*|swore|sworn|vow\w*|oaths?|pledg\w*)\b"),
    (1.2, r"\b(injur\w*|wound\w*|bleed\w*|bled|broken|broke (?:his|her|their|a|an|the) \w+|scars?|scarred|bandag\w*|"
          r"poison\w*|sick|ill|fever|allerg\w*|died|dead|death|killed|murder\w*|crippl\w*|blind(?:ed)?|"
          r"cut (?:\w+'s |his |her |their )?(?:left |right )?(?:arm|leg|hand|face|cheek|side))\b"),
    (1.2, r"\b(secrets?|secretly|reveal\w*|confess\w*|admitt?\w*|disclos\w*|lied|liar|hid|hides|hidden|hiding|"
          r"password\w*|code word|found out|learned that|knows that)\b"),
    (1.0, r"\b(decid\w*|decision|agree[ds]?|refus\w*|plans?|planned|planning|intends?|intention|will (?!not\b)\w+|"
          r"going to|wants to|dreams? (?:of|is|to)|goal|ambition|first day of|next (?:week|month|spring|summer|"
          r"autumn|winter|year))\b"),
    (1.0, r"\b(father|mother|sister|brother|son|daughter|wife|husband|grandfather|grandmother|grandson|uncle|aunt|"
          r"cousin|parents?|family|married|marry|betroth\w*|engaged|enem(?:y|ies)|rivals?|betray\w*|forgiv\w*|"
          r"distrust\w*|hates?|in love|owes?|owed|debts?|sworn brother|apprentice|blood oath)\b"),
    (1.0, r"\b(gave|given|gifts?|gifted|received|owns?|owned|belong\w*|lost (?:his|her|their|a|an|the)|stole|stolen|"
          r"bought|sold|inherit\w*|heirloom)\b"),
    (0.8, r"\b(lives? in|lived in|born in|grew up|hometown|years ago|used to|joined|expelled|banish\w*|promot\w*|"
          r"exiled?|named|is called|was called|name is|real name|true name)\b"),
    (0.6, r"\b(taels?|silver|gold coins?|map|letter|seal|token|manual|scroll)\b"),
    # lasting traits, habits, ranks and damage (a review found these dropped: "Soha is afraid of water", "Mei
    # cannot swim", "Noah is the new head disciple", "Jinyun drinks only cold tea", "The east bridge collapsed")
    (1.0, r"\b(afraid of|scared of|terrified of|fear of|allergic|left-handed|right-handed|cannot|can't|unable to|"
          r"years old|birthday|forever|for good|permanent\w*|techniques?|head disciple|inner disciple|"
          r"new (?:head|leader|master|disciple|captain|elder|steward)|"
          r"(?:drinks|eats|wears|carries|uses|sleeps|reads) (?:only|always|never)|"
          r"(?:only|always|never) (?:drinks|eats|wears|carries|uses|sleeps|reads))\b"),
    (1.2, r"\b(snapped|shattered|destroyed|collapsed|burned down|burnt down|ruined|crumbled)\b"),
]
_ROUTINE = [
    (1.4, r"\b(command\w*|order\w*|told|tells|instruct\w*|ask\w*|urg\w*|signal\w*) (?:\w+ ){0,2}to "
          r"(?:stand|sit|rise|get up|kneel|bow|line up|wait|stop(?! \w+ing\b)|begin|start|continue|repeat|try again|hold|breathe|"
          r"focus|follow|come|go|look|watch|listen|practi[cs]e|train|move|step|lower|raise|straighten|relax|"
          r"keep (?:going|practi[cs]ing)|do (?:it )?again)\b"),
    (1.0, r"\b(stances?|postures?|footwork|grip|drills?|practi[cs]\w*|train(?:s|ed|ing)?|spar(?:s|red|ring)?|"
          r"exercises?|stretch\w*|warm(?:ed|s|ing)? up|correct\w*|adjust\w*|demonstrat\w*|repetitions?|"
          r"form (?:again|once more))\b"),
    (1.0, r"\b(greet\w*|bow(?:s|ed|ing)?|nod(?:s|ded|ding)?|smil\w*|grin\w*|glanc\w*|looked|looks at|gaz\w*|"
          r"star(?:e|ed|es|ing)\b|watch(?:es|ed|ing)|walk(?:s|ed|ing)?|stepp?\w*|turn(?:s|ed|ing)\b|sigh\w*|"
          r"laugh\w*|chuckl\w*|frown\w*|shrug\w*|wav(?:e|es|ed|ing)\b|sat|sits|sitting|stood|stands|"
          r"pour(?:s|ed)|sipp?\w*|drank|ate|swe(?:pt|eps?|eping)|clean\w*|polish\w*|chopp?\w*|stack\w*|"
          r"carr(?:y|ies|ied) water|fed|feeds|hum(?:s|med|ming)|yawn\w*|rubb?\w*|scratch\w*|paus\w*|blush\w*)\b"),
    (0.6, r"\b(again|once more|began|begins|continued|continues|resumed|for a moment|briefly|quietly|silently)\b"),
    (0.6, r"\b(weather|cold|warm|rain(?:s|ed|ing)?|wind|tea|small talk|chatted|morning greeting)\b"),
    (0.5, r"\b(seem(?:s|ed)?|appear(?:s|ed)?|felt|looked) (?:\w+ )?(?:tired|annoyed|pleased|amused|calm|irritated|"
          r"happy|sad|bored|impatient|satisfied|focused|curious)\b"),
]
_LASTING_RE = [(w, re.compile(p, re.I)) for w, p in _LASTING]
_ROUTINE_RE = [(w, re.compile(p, re.I)) for w, p in _ROUTINE]
_PROPER_RE = re.compile(r"(?<![.!?]\s)(?<!^)\b[A-Z][a-z]{2,}(?:[- ][A-Z][a-z]+)?\b")


def lasting_score(text, importance=3, known=(), names=()):
    """Score a proposed fact: > 0 leans lasting, < 0 leans routine trivia. known: texts of facts already stored
    (a near-copy scores down). names: character and player names (not counted as proper nouns)."""
    t = " ".join(str(text).split())
    up = sum(w for w, rx in _LASTING_RE if rx.search(t))
    skip = {n.lower() for n in names if n} | {w for n in names if n for w in n.lower().split()}
    propers = {p for p in _PROPER_RE.findall(t) if p.lower() not in skip and p.split()[0].lower() not in skip}
    plain = t                    # routine words inside a proper name do not count ("the Cloud Step technique")
    for p in propers:
        plain = plain.replace(p, " ")
    down = sum(w for w, rx in _ROUTINE_RE if rx.search(plain))
    if up >= 1.0:
        down *= 0.5              # a lasting cue outweighs the routine words around it ("sword snapped during sparring")
    up += 0.4 * min(2, len(propers))                    # a specific name or place: likely a fact worth keeping
    importance_term = 0.35 * (max(1, min(5, int(importance))) - 3)
    if importance_term < 0 and down == 0:
        importance_term = 0      # a low rating alone never drops a fact; it only adds to routine cues
    score = up - down + importance_term
    best = max((_overlap(t, k) for k in known if k), default=0.0)
    if best >= 0.7:
        score -= 1.5                                    # nearly the same as a fact already stored
    elif best >= 0.5:
        score -= 0.5
    return round(score, 2)


def is_trivia(text, importance=3, known=(), names=(), threshold=TRIVIA_THRESHOLD):
    return lasting_score(text, importance, known, names) < threshold


# ---------------------------------------------------------------------------------------------- validation
def _no_romance(person):
    """Under 18, childlike, or no age that can be checked."""
    age = getattr(person, "age", None)
    return bool(getattr(person, "is_minor", False)) or not isinstance(age, int) or isinstance(age, bool)


def validate(raw, *, chars, player, present_before, reply_speakers, candidates, panel_keys=(), list_keys=(),
             lists=None, prev_rels=None, filter_trivia=False, story_minor=False, evidence=None):
    """Parse and validate extraction output. Returns (result_dict, rejected_list).
    panel_keys: the story's text fields. list_keys / lists: its list fields and their current items.
    prev_rels: {(from_id, to_id): {"score", "label"}} before this exchange (on this branch).
    filter_trivia: improvement 1 (drop routine facts; see lasting_score).
    story_minor: the story itself describes someone as a child. With anyone under 18 (or childlike) in the story,
    a romantic or sexual relationship label, mood or reason is never stored (hard rule above every content level).
    evidence: {"player": the player's message, "blocks": the reply's blocks}. When given, who enters and leaves is
    checked against the text (cast_evidence): the model's proposals alone are not enough."""
    rejected = []
    panel_keys = [k for k in panel_keys if k not in ENGINE_KEYS and str(k).lower() not in PROTECTED_KEYS]
    list_keys = [k for k in list_keys if k not in ENGINE_KEYS and str(k).lower() not in PROTECTED_KEYS]
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("extraction output is not a JSON object")
    by_name = {c.short_name: cid for cid, c in chars.items()}
    by_name[player.name] = player.id
    cand_ids = {m["id"] for m in candidates}
    cand_text = {m["text"].strip().lower() for m in candidates}

    if isinstance(data.get("enters"), list) or isinstance(data.get("leaves"), list):
        present_after = _cast_changes(data, chars, by_name, present_before, rejected, evidence=evidence)
    else:                                                # Phase 3 form: the cast at the end
        present_after = [by_name[n] for n in data.get("present", []) if n in by_name and by_name[n] in chars]
        if not present_after and reply_speakers:
            present_after = list(present_before)   # an empty list with people talking is a mistake: keep the old one
            rejected.append("present: empty while characters spoke; kept the previous list")
    # Witnesses: who was there when it happened, or spoke in it. NOT who is present at the end (they may have just
    # arrived and missed it).
    witnesses = set(present_before) | set(reply_speakers)

    facts = []
    names = [player.name] + [n for c in chars.values() for n in (c.short_name, c.name)]
    kept_texts = [m["text"] for m in candidates]
    for f in data.get("facts", []):
        text = " ".join(f.get("text", "").split())
        if len(text) < 8:
            rejected.append(f"fact too short: {text!r}")
            continue
        if text.lower() in cand_text:
            rejected.append(f"fact already known: {text!r}")
            continue
        known = [by_name[n] for n in f.get("known_by", []) if n in by_name]
        npc = [k for k in known if k in chars]
        absent = [k for k in npc if k not in witnesses]
        if absent:
            rejected.append(f"known_by: {', '.join(chars[k].short_name for k in absent)} not present: removed")
        npc = [k for k in npc if k in witnesses]
        if not npc and player.id not in known:
            npc = sorted(k for k in witnesses if k in chars)   # nobody listed: everyone who was there saw it
        rep = f.get("replaces")
        if rep is not None and rep not in cand_ids:
            rejected.append(f"replaces {rep}: not a listed fact")
            rep = None
        importance = max(1, min(5, int(f.get("importance", 3))))
        if filter_trivia and rep is None:
            score = lasting_score(text, importance, kept_texts, names)
            if score < TRIVIA_THRESHOLD:
                rejected.append(f"trivia (score {score}): {text!r}")
                continue
        kept_texts.append(text)
        facts.append({"text": text, "known_by": npc, "player_knows": player.id in known,
                      "replaces": rep, "importance": importance})

    state = []
    cast_names = {c.short_name for c in chars.values()}
    for s in data.get("state", []):
        key, value = str(s.get("key", "")).strip(), " ".join(str(s.get("value", "")).split())
        base = key.split(":")[0].lower()
        if base in PROTECTED_KEYS or key.lower() in PROTECTED_KEYS:
            rejected.append(f"state {key}: age, rank and identity cannot change")
            continue
        if key in list_keys:
            rejected.append(f"state {key}: is a list field (changed with lists, not state)")
            continue
        if not value or not allowed_key(key, cast_names, panel_keys):
            rejected.append(f"state {key!r}: not an allowed key")
            continue
        if key in panel_keys and len(value) > TEXT_VALUE_MAX:
            rejected.append(f"state {key}: value longer than {TEXT_VALUE_MAX} characters")
            continue
        if key.startswith("mood:"):
            who = by_name.get(key.split(":", 1)[1])
            if who not in witnesses and who not in present_after:
                rejected.append(f"state {key}: that character was not there")
                continue
        state.append((key, value))

    state += _list_changes(data.get("lists"), list_keys, lists or {}, rejected)

    rels, seen = [], set()
    prev_rels = prev_rels or {}
    # Anyone under 18 or childlike, and also anyone with no age: content level "none" treats a missing age like
    # under 18, so no romantic labels are stored then either.
    minors = bool(story_minor) or _no_romance(player) or any(_no_romance(c) for c in chars.values())
    for r in data.get("relationships", []):
        a, b = by_name.get(r.get("from")), by_name.get(r.get("to"))
        if not a or not b or a == b or a == player.id:
            rejected.append(f"relationship {r.get('from')}->{r.get('to')}: invalid")
            continue
        if a not in witnesses:
            rejected.append(f"relationship from {r.get('from')}: was not there to see it")
            continue
        if (a, b) in seen:
            rejected.append(f"relationship {r.get('from')}->{r.get('to')}: listed twice; the first one counts")
            continue
        seen.add((a, b))
        rels.append(_relationship(r, a, b, prev_rels.get((a, b)) or {}, rejected, minors=minors))
    return {"facts": facts, "present": present_after, "state": state, "relationships": rels}, rejected


def _cast_changes(data, chars, by_name, present_before, rejected, evidence=None):
    """Who is present after the exchange, from enters / leaves. Only story characters (extras are never tracked);
    someone who was not there cannot leave; an empty scene keeps its last known cast.
    With evidence (the exchange's text), a proposal must also agree with the text (cast_evidence): someone leaves only
    when the text says so and they do not speak after that; someone enters only when they speak or the text says they
    arrive. A character who was not there but speaks in the reply is counted as present even if not proposed."""
    present = list(present_before)
    ev = cast_evidence(evidence, chars) if evidence is not None else None
    entered = []
    for n in _names(data.get("enters")):
        cid = by_name.get(n)
        if cid not in chars:
            rejected.append(f"enters: {n!r} is not a story character")
        elif cid in present:
            rejected.append(f"enters: {n} was already there")
        elif ev is not None and cid not in ev["arrived"] and cid not in ev["spoke"]:
            rejected.append(f"enters: {n}: the text does not say they arrive and they do not speak")
        else:
            present.append(cid)
            entered.append(cid)
    if ev is not None:
        for cid in ev["spoke"]:
            if cid in chars and cid not in present:
                rejected.append(f"enters: {chars[cid].short_name} spoke in the reply; counted as present")
                present.append(cid)
                entered.append(cid)
    for n in _names(data.get("leaves")):
        cid = by_name.get(n)
        if cid not in chars:
            rejected.append(f"leaves: {n!r} is not a story character")
        elif cid not in present:
            rejected.append(f"leaves: {n} was not there")
        elif ev is not None and cid not in ev["left"]:
            rejected.append(f"leaves: {n}: the text does not say they leave"
                            + (" (they speak after it)" if cid in ev["left_then_spoke"] else ""))
        else:
            present.remove(cid)
    if not present and present_before:
        rejected.append("leaves: everyone would have left; kept the last known cast")
        return list(present_before)
    return present


# ---------------------------------------------------------------------------------------------- cast evidence
# Who comes and goes is checked against the text of the exchange (the player's message and the reply). The model
# proposes enters / leaves; the code accepts a proposal only when the text agrees (validate with evidence). Plain
# English word lists, like the other checks: strict, so a missed cue keeps the cast as it was (the safe side).
_LEAVE_CUE = re.compile(
    r"\b(?:leaves|leaving|departs|departed|departing|exits|exited|exiting|"
    r"(?:has |had )?left(?! (?:hand|arm|side|foot|leg|eye|shoulder|forearm|wrist|cheek|flank|palm|fist|knee|ear|"
    r"temple|sleeve|behind|over|untouched|unsaid|unspoken|alone|unanswered|to|open|ajar|unlocked|unfinished|"
    r"unopened)\b)|"
    r"(?:walk|stride|strode|hurr(?:y|ie)|head|stomp|storm|waddle|slip|slipp|march|rush|stalk|limp|go|goe|went|run|ran|"
    r"sweep|swept|stalk|shuffle|trudge|amble)(?:s|ed|ing)? (?:off|out|away)\b|"
    r"out of (?:the )?(?:hall|room|yard|courtyard|door|doorway|gate|kitchen|chamber|building|house|pavilion)\b|"
    r"(?:takes?|took|taking) (?:his|her|their) leave|disappear(?:s|ed)\b|vanish(?:es|ed)\b|is gone\b|was gone\b|"
    # going home or to one's own room: "heads home", "goes back to her room", "returns to his quarters", "retires"
    r"(?:head|go|goe|went|hurr(?:y|ie)|walk|return|slip|wander|make)(?:s|ed|ing)?(?: (?:his|her|their) way)? "
    r"(?:back )?(?:home|upstairs|to (?:his|her|their) (?:own )?(?:room|rooms|quarters|chambers?|study|bed|tent|house|"
    r"home|residence|cell|office))\b|"
    r"retir(?:es|ed|ing) (?:to|for)\b|excus(?:es|ed|ing) (?:himself|herself|themselves)\b|"
    r"(?:shuts|closes|shut|closed|slides|slid) the door behind (?:him|her|them)\b)",
    re.I)
# bare "leave" / "go" only right after the name ("I watch Teacher Jinyun leave the hall")
_LEAVE_BARE = re.compile(r"^\s*(?:leave|go|walk off|walk away|walk out|depart|exit)\b", re.I)
_ARRIVE_CUE = re.compile(
    # "returns" only as coming back ("Gwak returns.", "returns from the market", "returns to the hall"), never
    # "returns the ledger", "returns to his quarters" (going away) or "returns his attention"
    r"\b(?:arriv(?:es|ed|ing)|(?:re-?)?enter(?:s|ed|ing)|return(?:s|ed|ing)(?=\s*(?:[.,!?;]|$|from\b|with\b|"
    r"to the\b|here\b|at last\b|inside\b|back\b|just\b|now\b|shortly\b|soon\b))|rejoin(?:s|ed)?|joins|joined|"
    r"(?:come|comes|came|coming|walk(?:s|ed)?|step(?:s|ped)?|burst(?:s)?|stride(?:s)?|strode|hurr(?:y|ies|ied)|"
    r"stamp(?:s|ed)?|rush(?:es|ed)?|run(?:s)?|ran|slip(?:s|ped)?) (?:back )?(?:in|into|inside|back)\b|"
    r"back from\b|is back\b)", re.I)
_OTHER_SUBJECT = re.compile(r"(?:\b(?:the|a|an|another|his|her|their|its)\s+[\w'-]+(?:\s+[\w'-]+)?|"
                            r"\b[\w-]+['’]s\s+[\w'-]+)\s*,?\s*$", re.I)
# "Gwak watches Soha's brother walk away": after a seeing verb, the cue is about whoever is watched.
_PERCEIVE = re.compile(r"\b(?:watch(?:es|ed|ing)?|sees?|saw|seeing|stares? at|stared at|gazes? at|gazed at|"
                       r"notices?|noticed|hears?|heard|glances? at|glanced at|looks? at|looked at)\b", re.I)
_SAME_SUBJECT = re.compile(r"(?:\band|\bthen|,)\s*(?:then\s*)?$", re.I)
_SENTENCE = re.compile(r"[^.!?;]+[.!?;]?")


def _name_hits(sentence, chars):
    """(start, end, character id) of each cast name in a sentence (short or full name, never a possessive like
    "Soha's", which is about something of hers)."""
    out = []
    for cid, c in chars.items():
        for n in {c.short_name, c.name} - {""}:
            for m in re.finditer(rf"\b{re.escape(n)}\b(?!['’]s\b)", sentence):
                out.append((m.start(), m.end(), cid))
    return sorted(out)


def _cue_people(sentence, cue_re, chars, last_named):
    """Cast members a leave / arrive cue in this sentence is about: the cast name nearest before the cue (at most 10
    words before, with no other subject like "the messenger" right before the cue), or for a sentence that starts with
    He / She, the cast member of that gender named last before it."""
    found = set()
    hits = _name_hits(sentence, chars)
    cues = [(m.start(), m.end()) for m in cue_re.finditer(sentence)]
    for _, end, cid in hits:                            # "Jinyun leave the hall": bare verb right after the name
        if _LEAVE_BARE.match(sentence[end:]) and cue_re is _LEAVE_CUE:
            found.add(cid)
    for start, _ in cues:
        before = [h for h in hits if h[1] <= start]
        if before:
            _, end, cid = before[-1]
            gap = sentence[end:start]
            # "Gwak gathers his ledgers and strides out": after "and" / "then" the subject is still the name
            if len(gap.split()) <= 10 and (_SAME_SUBJECT.search(gap) or
                                           (not _OTHER_SUBJECT.search(gap) and not _PERCEIVE.search(gap))):
                found.add(cid)
            continue
        lead = re.match(r"\s*(he|she)\b", sentence, re.I)
        if lead and not _OTHER_SUBJECT.search(sentence[lead.end():start]):
            want = "male" if lead.group(1).lower() == "he" else "female"
            for cid in reversed(last_named):
                if (chars[cid].gender or "").lower() == want:
                    found.add(cid)
                    break
    return found


def cast_evidence(evidence, chars):
    """What the text of one exchange says about who comes and goes.
    evidence: {"player": the player's message (its *action* parts count, not its speech), "blocks": the reply's
    blocks (dicts or objects with type, text, character_id)}.
    Returns {"left": ids the text says leave and who do not speak after that, "left_then_spoke": ids said to leave
    who speak later in the reply, "arrived": ids the text says arrive, "spoke": ids with a speech line}."""
    lines = []                                           # (kind, text, character id of a speech line)
    for raw_line in str((evidence or {}).get("player") or "").splitlines():
        t = raw_line.strip()
        if t and not t.startswith('"'):
            lines.append(("direction", t.strip("*").strip(), ""))
    for b in (evidence or {}).get("blocks") or []:
        get = b.get if isinstance(b, dict) else (lambda k, _b=b: getattr(_b, k, None))
        lines.append((get("type") or "", str(get("text") or ""), get("character_id") or ""))
    left_at, arrived, spoke_at = {}, set(), collections.defaultdict(list)
    last_named = []
    for i, (kind, text, cid) in enumerate(lines):
        if kind == "speech":
            if cid in chars:
                spoke_at[cid].append(i)
            continue
        if kind != "direction":
            continue
        for m in _SENTENCE.finditer(text):
            sent = m.group(0)
            for who in _cue_people(sent, _LEAVE_CUE, chars, last_named):
                left_at[who] = i
            arrived |= _cue_people(sent, _ARRIVE_CUE, chars, last_named)
            for _, _, who in _name_hits(sent, chars):
                if who in last_named:
                    last_named.remove(who)
                last_named.append(who)
    left = {c for c, i in left_at.items() if not any(j > i for j in spoke_at.get(c, []))}
    return {"left": left, "left_then_spoke": set(left_at) - left, "arrived": arrived, "spoke": set(spoke_at)}


def _names(v):
    out = []
    for n in v if isinstance(v, list) else []:
        if isinstance(n, str) and n not in out:
            out.append(n)
    return out


def _list_changes(changes, list_keys, lists, rejected):
    """Validated add / remove changes to list fields. Returns [(key, new_list)] for the lists that changed."""
    if not isinstance(changes, list):
        return []
    current = {k: list(lists.get(k, [])) for k in list_keys}
    changed = []
    for ch in changes:
        if not isinstance(ch, dict):
            continue
        key = ch.get("key")
        if key not in current:
            rejected.append(f"lists {key!r}: not a list field of this story")
            continue
        items = current[key]
        for x in _names(ch.get("remove")):
            x = " ".join(x.split())
            hit = next((i for i in items if i.lower() == x.lower()), None)
            if hit is None:
                rejected.append(f"lists {key}: cannot remove {x!r}, it is not in the list")
            else:
                items.remove(hit)
                changed.append(key)
        added = 0
        for x in _names(ch.get("add")):
            x = " ".join(x.split())
            if not x:
                continue
            if len(x) > LIST_ITEM_MAX:
                rejected.append(f"lists {key}: item longer than {LIST_ITEM_MAX} characters")
            elif any(i.lower() == x.lower() for i in items):
                rejected.append(f"lists {key}: {x!r} is already in the list")
            elif added >= LIST_MAX_ADDS:
                rejected.append(f"lists {key}: at most {LIST_MAX_ADDS} new items a turn")
            elif len(items) >= LIST_MAX_ITEMS:
                rejected.append(f"lists {key}: the list is full ({LIST_MAX_ITEMS} items)")
            else:
                items.append(x)
                added += 1
                changed.append(key)
    return [(k, current[k]) for k in dict.fromkeys(changed)]


def _relationship(r, a, b, prev, rejected, minors=False):
    """One checked relationship change. The score moves at most STEP a turn, or MAJOR_STEP when the extraction marks
    the event as major and gives a reason, and stays within SCORE_MIN..SCORE_MAX. The label is at most 4 words;
    an empty or too long label keeps the previous one."""
    who = f"relationship {a}->{b}"
    old = int(prev.get("score") or 0)
    raw = r.get("change", 0)
    change = raw if isinstance(raw, int) and not isinstance(raw, bool) else 0
    if raw not in (0, None) and change == 0 and not isinstance(raw, int):
        rejected.append(f"{who}: change {raw!r} is not a whole number")
    reason = " ".join(str(r.get("reason") or "").split())[:120]
    if minors and reason and sexual_or_romantic(reason, ignore_negated=True):
        rejected.append(f"{who}: romantic reason with someone under 18 in the story; not stored")
        reason = ""
    major = r.get("major") is True
    cap = MAJOR_STEP if major and reason else STEP
    if major and not reason:
        rejected.append(f"{who}: major change without a reason counts as a normal one")
    if abs(change) > cap:
        rejected.append(f"{who}: change {change} limited to {cap if change > 0 else -cap}")
        change = cap if change > 0 else -cap
    new = max(SCORE_MIN, min(SCORE_MAX, old + change))
    label = " ".join(str(r.get("label") or "").split())
    if label and (len(label.split()) > LABEL_MAX_WORDS or len(label) > LABEL_MAX_CHARS):
        rejected.append(f"{who}: label {label!r} is too long (at most {LABEL_MAX_WORDS} words); kept the old one")
        label = ""
    mood = " ".join(str(r.get("mood") or "").split())[:30]
    if minors:                                  # someone under 18 in the story: never a romantic relationship
        if label and sexual_or_romantic(label, ignore_negated=True):
            rejected.append(f"{who}: romantic label {label!r} with someone under 18 in the story; not stored")
            label = ""
        if mood and sexual_or_romantic(mood, ignore_negated=True):
            rejected.append(f"{who}: romantic mood with someone under 18 in the story; not stored")
            mood = ""
        if prev.get("label") and sexual_or_romantic(str(prev["label"]), ignore_negated=True):
            prev = {**prev, "label": ""}
    # The label changes only together with the score (live run: with a free label it changed every exchange,
    # "Commanding", "Authoritative", "Observant", ... while nothing happened). A first label is always taken.
    if prev.get("label") and new == old:
        label = ""
    # set_label: the label THIS exchange sets ('' = keeps the one before). Only that is stored, so a label set by an
    # exchange that is later deleted or edited does not live on in later rows (ChatStore.relationships replays it).
    set_label = label
    label = label or str(prev.get("label") or "")
    # change: how far the score moved now (after clamping to -5..+5). step: the capped step before that clamping,
    # which is what is stored (score_change): the replay clamps each step, so deleting an earlier exchange gives the
    # same score as extracting without it.
    return {"from": a, "to": b, "mood": mood, "label": label, "set_label": set_label, "reason": reason, "score": new,
            "change": new - old, "step": change}


EXTRACTED_KEYS_SQL = ("key='present' OR key IN ('location','time','weather') OR key LIKE 'mood:%' "
                      "OR key IN (SELECT value FROM json_each(?))")


def apply(store, chat_id, message_id, result, panel_keys=()):
    """Write a validated extraction in ONE transaction (all or nothing). Idempotent: what extraction previously
    derived from this message is replaced. Engine-owned state (once_notes, hand-made rows) is never touched, and
    pinned memories (pinned by me, e.g. "pin this reply") are kept. panel_keys: all of the story's text and list
    field keys (their old rows from this message are replaced too).
    If a later memory replaced one of the old facts, it is re-pointed at the matching new fact.
    If the player set the cast by hand (/present) on this exchange's player message, that choice is kept: the reply
    records that cast, not the extraction's."""
    with store.db.transaction() as c:
        old = [dict(r) for r in c.execute("SELECT id, text, supersedes_id FROM memories WHERE source_message_id=? "
                                          "AND pinned=0", (message_id,))]
        old_ids = [m["id"] for m in old]
        # who replaced the old facts (later memories), so they can be re-pointed
        replacers = {}
        for m in old:
            for (rid,) in c.execute("SELECT id FROM memories WHERE supersedes_id=?", (m["id"],)).fetchall():
                if rid not in old_ids:
                    replacers.setdefault(m["id"], []).append(rid)
        c.execute("UPDATE memories SET supersedes_id=NULL WHERE supersedes_id IN (SELECT value FROM json_each(?))",
                  (json.dumps(old_ids),))
        c.execute("DELETE FROM memories WHERE source_message_id=? AND pinned=0", (message_id,))
        c.execute("DELETE FROM relationships WHERE source_message_id=?", (message_id,))
        c.execute(f"DELETE FROM state_changes WHERE source_message_id=? AND ({EXTRACTED_KEYS_SQL})",
                  (message_id, json.dumps(list(panel_keys))))
        new_ids = []
        for f in result["facts"]:
            rep = f["replaces"]
            if rep is not None and not c.execute("SELECT 1 FROM memories WHERE id=? AND chat_id=?",
                                                 (rep, chat_id)).fetchone():
                rep = None                                   # deleted meanwhile, or another chat: ignore
            cur = c.execute("INSERT INTO memories(chat_id, source_message_id, text, known_by, importance, pinned,"
                            " supersedes_id, created) VALUES (?,?,?,?,?,0,?,?)",
                            (chat_id, message_id, f["text"], json.dumps(f["known_by"]), f["importance"], rep, now()))
            new_ids.append((cur.lastrowid, f["text"], rep))
        for oid, rids in replacers.items():
            otext = next(m["text"] for m in old if m["id"] == oid)
            best = max(new_ids, key=lambda n: _overlap(n[1], otext), default=None)
            target = best[0] if best and _overlap(best[1], otext) >= 0.4 else \
                next(m["supersedes_id"] for m in old if m["id"] == oid)
            for rid in rids:
                c.execute("UPDATE memories SET supersedes_id=? WHERE id=?", (target, rid))
        # A new fact that replaces X goes back into the chain: a LATER memory (from a message after this one) that
        # also replaced X now replaces the new fact, so the older fact never comes back next to the newer one
        # (A <- B <- C; B's message edited and re-extracted as B' replacing A: C now replaces B').
        later = {r[0] for r in c.execute(
            "WITH RECURSIVE d(id) AS (SELECT id FROM messages WHERE parent_id=? UNION ALL "
            "SELECT m.id FROM messages m JOIN d ON m.parent_id=d.id) SELECT id FROM d", (message_id,))}
        mine = {n[0] for n in new_ids}
        for nid, _text, rep in new_ids:
            if rep is None:
                continue
            for rid, src in c.execute("SELECT id, source_message_id FROM memories WHERE supersedes_id=?",
                                      (rep,)).fetchall():
                if rid not in mine and src in later:
                    c.execute("UPDATE memories SET supersedes_id=? WHERE id=?", (nid, rid))
        present = result["present"]
        parent = c.execute("SELECT parent_id FROM messages WHERE id=?", (message_id,)).fetchone()
        if parent and parent[0] is not None:
            hand = c.execute("SELECT value FROM state_changes WHERE source_message_id=? AND key='present' "
                             "ORDER BY id DESC LIMIT 1", (parent[0],)).fetchone()
            if hand:                                         # /present on this exchange: the player's choice wins
                present = json.loads(hand[0])
        c.execute("INSERT INTO state_changes(chat_id, source_message_id, key, value) VALUES (?,?,?,?)",
                  (chat_id, message_id, "present", json.dumps(present)))
        for k, v in result["state"]:
            c.execute("INSERT INTO state_changes(chat_id, source_message_id, key, value) VALUES (?,?,?,?)",
                      (chat_id, message_id, k, json.dumps(v, ensure_ascii=False)))
        for r in result["relationships"]:
            c.execute("INSERT INTO relationships(chat_id, source_message_id, from_id, to_id, mood, label, reason,"
                      " score, score_change) VALUES (?,?,?,?,?,?,?,?,?)",
                      (chat_id, message_id, r["from"], r["to"], r["mood"], r.get("set_label", r["label"]), r["reason"],
                       int(r.get("score") or 0), int(r.get("step", r.get("change")) or 0)))
        # State and relationships count newest row first. When an OLDER reply is extracted again (after an edit), its
        # new rows must not win over what later messages recorded (a later reply's cast, a /present choice on the
        # next player message): those later rows are written again after the new ones, in their old order.
        if later:
            _move_after(c, "state_changes", ("chat_id", "source_message_id", "key", "value"), later)
            _move_after(c, "relationships", ("chat_id", "source_message_id", "from_id", "to_id", "mood", "label",
                                             "reason", "score", "score_change"), later)


def _move_after(c, table, cols, sources):
    rows = c.execute(f"SELECT id, {', '.join(cols)} FROM {table} WHERE source_message_id IN "
                     "(SELECT value FROM json_each(?)) ORDER BY id", (json.dumps(sorted(sources)),)).fetchall()
    for r in rows:
        c.execute(f"DELETE FROM {table} WHERE id=?", (r[0],))
        c.execute(f"INSERT INTO {table}({', '.join(cols)}) VALUES ({','.join('?' * len(cols))})", tuple(r[1:]))


def _overlap(a, b):
    wa, wb = set(re.findall(r"[a-z]{3,}", a.lower())), set(re.findall(r"[a-z]{3,}", b.lower()))
    return len(wa & wb) / max(1, len(wa | wb))
