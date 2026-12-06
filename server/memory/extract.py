"""Memory extraction: after a reply, ONE call (on the background slot) returns validated JSON with new or changed
facts, who is present, state changes and relationship changes. Side notes and () lines are never sent to it."""
import json
import re

from .db import now

from ..engine.safety import neutralise

PROTECTED_KEYS = {"age", "rank", "name", "gender", "affiliation", "short_name", "id"}
KEY_RE = re.compile(r"^[a-z][a-z_]{0,24}(?::[A-Za-z' -]{1,31})?$")
STORY_KEYS = {"location", "time", "weather"}      # plus mood:<cast name> and the story's panel field keys


def allowed_key(key, names, panel_keys=()):
    """Allow-list of state keys extraction may write (never engine keys such as present or once_notes)."""
    if key in STORY_KEYS or key in panel_keys:
        return True
    if key.startswith("mood:") and key.split(":", 1)[1] in names:
        return True
    return False


def story_state(state, panel_keys=()):
    """The part of the state that is story content (shown to the extraction model). Engine keys are left out."""
    return {k: v for k, v in state.items() if k in STORY_KEYS or k in panel_keys or k.startswith("mood:")}

SYSTEM = """You keep the memory of an interactive story. Read the newest exchange and write down only what matters
for later. Output JSON only.

- facts: new or changed facts that will still matter later (names, family, promises, secrets told, injuries,
  possessions, gifts, plans, places, debts, passwords, hiding places, important events). One short sentence each,
  third person, names instead of pronouns. Do NOT record routine actions (training, chores, orders, glances,
  gestures, moods of the moment, small talk). For a change, write only the new fact ("The east gate password is now
  iron moon.") and set replaces. Skip facts already listed under "Known facts" unless they changed. Often there is
  nothing worth recording: then return no facts. At most 4.
- known_by: the characters who saw it happen or were told in this exchange. Only characters who were there.
- replaces: if a fact changes an older one in "Known facts", give that fact's number; otherwise null.
- importance: 1 (minor detail) to 5 (crucial to the story).
- present: the characters still in the scene at the end of the exchange.
- state: things that are true right now, as key/value pairs. Keys: location, time, weather, or mood:Name
  (one or two words, e.g. "mood:Soha" = "anxious"). Never change anyone's age or rank.
- relationships: only if a character's feeling toward someone clearly changed (from, to, mood, label, reason)."""


def schema(names):
    name = {"type": "string", "enum": names}
    return {
        "type": "object",
        "properties": {
            "facts": {"type": "array", "maxItems": 6, "items": {
                "type": "object",
                "properties": {"text": {"type": "string", "maxLength": 240},
                               "known_by": {"type": "array", "items": name, "maxItems": 8},
                               "replaces": {"type": ["integer", "null"]},
                               "importance": {"type": "integer", "minimum": 1, "maximum": 5}},
                "required": ["text", "known_by", "replaces", "importance"]}},
            "present": {"type": "array", "items": name, "maxItems": 12},
            "state": {"type": "array", "maxItems": 6, "items": {
                "type": "object",
                "properties": {"key": {"type": "string", "maxLength": 40},
                               "value": {"type": "string", "maxLength": 80}},
                "required": ["key", "value"]}},
            "relationships": {"type": "array", "maxItems": 4, "items": {
                "type": "object",
                "properties": {"from": name, "to": name, "mood": {"type": "string", "maxLength": 30},
                               "label": {"type": "string", "maxLength": 40},
                               "reason": {"type": "string", "maxLength": 120}},
                "required": ["from", "to", "mood", "label", "reason"]}},
        },
        "required": ["facts", "present", "state", "relationships"],
    }


def build_prompt(*, chars, player, present_ids, state, candidates, player_text, reply_text, panel_keys=()):
    """chars: id -> Character. candidates: existing memories that may be updated (shown with numbers)."""
    cast = "\n".join(f"- {c.short_name}: {c.name}, age {c.age}" + (f", {c.rank}" if c.rank else "")
                     for c in chars.values())
    present = ", ".join(chars[i].short_name for i in present_ids if i in chars) or "nobody"
    st = "\n".join(f"- {k}: {v}" for k, v in story_state(state, panel_keys).items()) or "- (nothing yet)"
    known = "\n".join(f"[{m['id']}] {m['text']}" for m in candidates) or "(none)"
    user = (f"Cast:\n{cast}\n- {player.name}: the user's character, age {player.age}\n\n"
            f"Present at the start: {present} and {player.name}\n\nCurrent state:\n{st}\n\n"
            f"Known facts:\n{known}\n\nNewest exchange:\n[{player.name}]\n{player_text}\n\n[Story]\n{reply_text}")
    return (f"<|turn>system\n{SYSTEM}<turn|>\n<|turn>user\n{neutralise(user)}<turn|>\n<|turn>model\n")


def validate(raw, *, chars, player, present_before, reply_speakers, candidates, panel_keys=()):
    """Parse and validate extraction output. Returns (result_dict, rejected_list)."""
    rejected = []
    data = json.loads(raw)
    by_name = {c.short_name: cid for cid, c in chars.items()}
    by_name[player.name] = player.id
    cand_ids = {m["id"] for m in candidates}
    cand_text = {m["text"].strip().lower() for m in candidates}

    present_after = [by_name[n] for n in data.get("present", []) if n in by_name and by_name[n] in chars]
    if not present_after and reply_speakers:
        present_after = list(present_before)   # an empty list with people talking is a mistake: keep the old one
        rejected.append("present: empty while characters spoke; kept the previous list")
    # Witnesses: who was there when it happened, or spoke in it. NOT who is present at the end (they may have just
    # arrived and missed it).
    witnesses = set(present_before) | set(reply_speakers)

    facts = []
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
        facts.append({"text": text, "known_by": npc, "player_knows": player.id in known,
                      "replaces": rep, "importance": max(1, min(5, int(f.get("importance", 3))))})

    state = []
    cast_names = {c.short_name for c in chars.values()}
    for s in data.get("state", []):
        key, value = str(s.get("key", "")).strip(), " ".join(str(s.get("value", "")).split())
        base = key.split(":")[0].lower()
        if base in PROTECTED_KEYS or key.lower() in PROTECTED_KEYS:
            rejected.append(f"state {key}: age, rank and identity cannot change")
            continue
        if not value or not allowed_key(key, cast_names, panel_keys):
            rejected.append(f"state {key!r}: not an allowed key")
            continue
        if key.startswith("mood:"):
            who = by_name.get(key.split(":", 1)[1])
            if who not in witnesses and who not in present_after:
                rejected.append(f"state {key}: that character was not there")
                continue
        state.append((key, value))

    rels = []
    for r in data.get("relationships", []):
        a, b = by_name.get(r.get("from")), by_name.get(r.get("to"))
        if not a or not b or a == b or a == player.id:
            rejected.append(f"relationship {r.get('from')}->{r.get('to')}: invalid")
            continue
        if a not in witnesses:
            rejected.append(f"relationship from {r.get('from')}: was not there to see it")
            continue
        rels.append({"from": a, "to": b, "mood": r.get("mood", ""), "label": r.get("label", ""),
                     "reason": r.get("reason", "")})
    return {"facts": facts, "present": present_after, "state": state, "relationships": rels}, rejected


EXTRACTED_KEYS_SQL = ("key='present' OR key IN ('location','time','weather') OR key LIKE 'mood:%' "
                      "OR key IN (SELECT value FROM json_each(?))")


def apply(store, chat_id, message_id, result, panel_keys=()):
    """Write a validated extraction in ONE transaction (all or nothing). Idempotent: what extraction previously
    derived from this message is replaced. Engine-owned state (once_notes, hand-made rows) is never touched.
    If a later memory replaced one of the old facts, it is re-pointed at the matching new fact."""
    with store.db.transaction() as c:
        old = [dict(r) for r in c.execute("SELECT id, text, supersedes_id FROM memories WHERE source_message_id=?",
                                          (message_id,))]
        old_ids = [m["id"] for m in old]
        # who replaced the old facts (later memories), so they can be re-pointed
        replacers = {}
        for m in old:
            for (rid,) in c.execute("SELECT id FROM memories WHERE supersedes_id=?", (m["id"],)).fetchall():
                if rid not in old_ids:
                    replacers.setdefault(m["id"], []).append(rid)
        c.execute("UPDATE memories SET supersedes_id=NULL WHERE supersedes_id IN (SELECT value FROM json_each(?))",
                  (json.dumps(old_ids),))
        c.execute("DELETE FROM memories WHERE source_message_id=?", (message_id,))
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
            new_ids.append((cur.lastrowid, f["text"]))
        for oid, rids in replacers.items():
            otext = next(m["text"] for m in old if m["id"] == oid)
            best = max(new_ids, key=lambda n: _overlap(n[1], otext), default=None)
            target = best[0] if best and _overlap(best[1], otext) >= 0.4 else \
                next(m["supersedes_id"] for m in old if m["id"] == oid)
            for rid in rids:
                c.execute("UPDATE memories SET supersedes_id=? WHERE id=?", (target, rid))
        c.execute("INSERT INTO state_changes(chat_id, source_message_id, key, value) VALUES (?,?,?,?)",
                  (chat_id, message_id, "present", json.dumps(result["present"])))
        for k, v in result["state"]:
            c.execute("INSERT INTO state_changes(chat_id, source_message_id, key, value) VALUES (?,?,?,?)",
                      (chat_id, message_id, k, json.dumps(v, ensure_ascii=False)))
        for r in result["relationships"]:
            c.execute("INSERT INTO relationships(chat_id, source_message_id, from_id, to_id, mood, label, reason)"
                      " VALUES (?,?,?,?,?,?,?)", (chat_id, message_id, r["from"], r["to"], r["mood"], r["label"],
                                                  r["reason"]))


def _overlap(a, b):
    wa, wb = set(re.findall(r"[a-z]{3,}", a.lower())), set(re.findall(r"[a-z]{3,}", b.lower()))
    return len(wa & wb) / max(1, len(wa | wb))
