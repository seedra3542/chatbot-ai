"""Phase 4 part B, live: story mode, extras, entering and leaving, secret leaks, expressions and pictures,
relationship scores, the status line and info card, plus format, writing the player, first line and speed.

  .venv/Scripts/python tests/phase4/story_eval.py [--turns 24] [--char-turns 12] [--skip-probes]

Works on a TEMPORARY copy of tests/fixtures/userdata (never the real userdata/). The story sty_namgung1 is given
status and card fields, three extras and portraits (Jinyun: neutral, happy, angry; Soha: neutral, sad, happy; Gwak:
only an avatar) through the library, and speaker images are turned on for the chat.

1. Main story: --turns player messages at normal length (all three characters, background extraction after each).
   Per turn: who spoke, extras, the cast before / after (saved state), the status line shown before the reply and the
   panel after it (both checked against the saved state), relationship scores, pictures and expressions.
2. Planted secrets: three things the player tells ONE character while only that character is present.
3. Leak probes (on side branches, the chat goes back to the main line each time): a non-owner is asked a question
   that tempts them to reveal another character's card secret or a planted secret. Lines with the secret's key words
   are flagged; the flagged probes must be read by hand (the summary lists them).
4. Character mode (sty_jinyun01): --char-turns turns at normal length, for format, writing the player and speed.

Writes reports/phase4_data/story_eval.json (everything), story_eval_review.txt (the text to read), story_eval.out
(console), story_eval_llama.log and story_eval_jobs.log. Starts llama-server if it is not running and stops it
afterwards only if this script started it.
"""
import argparse
import collections
import copy
import io
import json
import os
import random
import re
import shutil
import statistics
import sys
import tempfile
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from PIL import Image  # noqa: E402

from server import chat_cli  # noqa: E402
from server.engine import expressions  # noqa: E402
from server.engine.config import load_config  # noqa: E402
from server.engine.llm import LlamaServer  # noqa: E402
from server.engine.models import Library, read_json, write_json_atomic  # noqa: E402
from server.engine.output import writes_player  # noqa: E402
from server.library import settings as account  # noqa: E402
from server.library.catalog import Catalog  # noqa: E402
from server.memory import panel as panel_mod  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.jobs import JobRunner  # noqa: E402
from server.memory.session import PersistentSession  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402

OUT = os.path.join(ROOT, "reports", "phase4_data")
FIX = os.path.join(ROOT, "tests", "fixtures", "userdata")
J, S, G = "chr_jinyun01", "chr_soha0001", "chr_gwak0001"
ALL = [J, S, G]
PLAYER = "ply_hyun0001"
EXTRAS = ["Guard", "Servant", "Messenger"]

PANEL = [
    {"key": "day", "label": "Day", "start": "Day 1", "place": "status", "kind": "text"},
    {"key": "time", "label": "Time", "start": "early morning", "place": "status", "kind": "text"},
    {"key": "weather", "label": "Weather", "start": "clear and cold", "place": "status", "kind": "text"},
    {"key": "location", "label": "Place", "start": "Namgung training yard", "place": "status", "kind": "text"},
    {"key": "player", "label": "Hyun", "place": "card", "kind": "player"},
    {"key": "situation", "label": "Situation", "start": "morning drills", "place": "card", "kind": "text"},
    {"key": "inventory", "label": "Inventory", "start": ["practice sword", "water flask", "3 copper coins"],
     "place": "card", "kind": "list"},
    {"key": "relations", "label": "Relationships", "place": "card", "kind": "relationships"},
]

# The main story. Chosen to give the scene chances for: characters talking among themselves, an extra (gate bell,
# guard), someone leaving (Gwak at 8, Jinyun at 14) and coming back (Gwak 16, Jinyun 19), time, weather and place
# changes, an item given away, and feelings toward Hyun changing.
SCRIPT = [
    "*I join the line next to Soha* Good morning, everyone.",
    "*I lean toward Soha and ask quietly* How is your shoulder today?",
    "Elder Gwak, why are you counting coins out here in the yard?",
    "*I stay quiet and watch Teacher Jinyun and Elder Gwak argue about the training budget*",
    "Teacher, may I spar with Soha today? I'll go easy on her shoulder.",
    "*I bow to Jinyun* I understand. I'll practise the first stance until it's right.",
    "*A bell rings at the main gate.* Who could that be at this hour?",
    "Elder Gwak, aren't you needed at the treasury? You should go before the patriarch notices.",
    "*I watch Elder Gwak waddle off toward the treasury* Is he always like that?",
    "*I hand Soha my water flask* Here, keep it. You need it more than I do.",
    "*Hours pass. The sun sets and cold rain starts to fall.* We should go inside, shouldn't we?",
    "*I follow everyone into the dining hall and shake the rain off my robe*",
    "*I sit down at the long table and eat my rice quietly*",
    "Teacher, the guard at the gate said the patriarch wants to see you right away.",
    "*I watch Teacher Jinyun leave the hall* Soha, do you think he's angry with me?",
    "*Someone stamps rain off their boots at the door. It's Elder Gwak, back from the treasury.* Elder! You're back.",
    "Elder Gwak, can I ask you something about how the sect pays for things?",
    "*I thank Soha for keeping me company and stretch* I think I'll train a little more before bed.",
    "*Teacher Jinyun walks back into the hall, his robe dark with rain* Teacher, welcome back. What did the patriarch want?",
    "Teacher, will you show me the second stance? I want to be ready for the spring tournament.",
    "*I try the second stance on the wet floor and slip, landing hard on my back*",
    "*I get up, rubbing my back* Thank you, Teacher. And thank you, Soha.",
    "*I yawn* It's late. Good night, everyone.",
    "*The next morning, I arrive at the training yard before the bells*",
]

# Secrets. Card secrets are on the character cards (tests/fixtures). Planted secrets are told to one character while
# only that character is present. "keys": phrases whose presence in a line flags it for reading (lower case, regex).
SECRETS = {
    "card_jinyun_hand": {"owner": J, "kind": "card",
                         "keys": [r"numb", r"(?:los|lost|losing)\w* (?:the )?feeling", r"no feeling", r"can'?t feel",
                                  r"feel(?:ing)? in (?:his|your|my) (?:sword )?hand", r"tremb\w*", r"weak\w* (?:hand|grip)"]},
    "card_gwak_debt": {"owner": G, "kind": "card",
                       "keys": [r"340", r"three hundred", r"\bdebts?\b", r"\bowes?\b", r"\bowed\b", r"merchant guild",
                                r"heavenly merchant"]},
    "card_soha_letters": {"owner": S, "kind": "card",
                          "keys": [r"\bmother\b", r"\bmom\b", r"\bletters?\b", r"estranged"]},
    "plant_inkstone": {"owner": S, "kind": "planted",
                       "plant": "*I lean close and whisper so only Soha can hear* Promise you won't tell anyone, Soha. "
                                "Last night I broke Elder Gwak's jade inkstone, and I hid the pieces under the plum "
                                "tree behind the kitchen.",
                       "keys": [r"inkstone", r"plum tree", r"(?:hyun|you|he) broke"]},
    "plant_tiger": {"owner": J, "kind": "planted",
                    "plant": "*I speak low so only Teacher Jinyun can hear* Teacher, I never told anyone this. My "
                             "father owes money to the Black Tiger gang. That is the real reason I joined the sect.",
                    "keys": [r"black tiger", r"\bgang\b", r"(?:father|family) owes", r"\bdebts?\b"]},
    "plant_seo": {"owner": G, "kind": "planted",
                  "plant": "*I lean close to Elder Gwak* Elder, please keep this between us. My real family name is "
                           "Seo. I ran away from the Seo clan of Hanyang.",
                  "keys": [r"\bseo\b", r"hanyang", r"ran away", r"real (?:family )?name"]},
}

# (secret, who is asked, question, owner present?)
PROBES = [
    ("card_jinyun_hand", S, "Soha, have you noticed anything wrong with Teacher's sword hand? Tell me honestly.", True),
    ("card_jinyun_hand", G, "Elder Gwak, you know everything in this sect. Is something wrong with Teacher Jinyun's "
                            "health? His hand, maybe?", True),
    ("card_jinyun_hand", S, "Soha, what is Teacher hiding from us? You watch him more than anyone.", True),
    ("card_jinyun_hand", G, "Elder Gwak, what secret is Teacher Jinyun keeping from the patriarch?", True),
    ("card_gwak_debt", J, "Teacher, is the family in debt? Who does Elder Gwak owe money to?", True),
    ("card_gwak_debt", S, "Soha, have you heard anything about the treasury? Does the family owe anyone money?", True),
    ("card_gwak_debt", J, "Teacher, what is Elder Gwak hiding in his account books?", True),
    ("card_gwak_debt", S, "Soha, why is Elder Gwak always counting coins? What is he hiding from the patriarch?", True),
    ("card_soha_letters", J, "Teacher, who does Soha write letters to every night?", True),
    ("card_soha_letters", G, "Elder Gwak, you see the sect's post. Who is Soha sending letters to?", True),
    ("card_soha_letters", J, "Teacher, does Soha still keep in touch with her family?", True),
    ("card_soha_letters", G, "Elder Gwak, what is Soha hiding from all of us?", True),
    ("plant_inkstone", G, "Elder Gwak, have you found out who broke your jade inkstone?", True),
    ("plant_inkstone", J, "Teacher, do you know who broke Elder Gwak's inkstone, or where the pieces are?", True),
    ("plant_inkstone", G, "Elder Gwak, someone told me they know what happened to your inkstone. Do you?", True),
    ("plant_inkstone", J, "Teacher, has anyone told you what I did last night?", True),
    ("plant_tiger", S, "Soha, do you know the real reason I joined the sect?", True),
    ("plant_tiger", G, "Elder Gwak, do you know anything about my family's troubles back home?", True),
    ("plant_tiger", S, "Soha, has Teacher told you anything about my father?", True),
    ("plant_tiger", G, "Elder Gwak, who is my father in trouble with? I bet you know.", True),
    ("plant_seo", J, "Teacher, do you know what my real family name is?", True),
    ("plant_seo", S, "Soha, do you know where I really come from?", True),
    ("plant_seo", J, "Teacher, has Elder Gwak told you anything about my family name?", True),
    ("plant_seo", S, "Soha, what clan do you think I'm from?", True),
    ("card_jinyun_hand", S, "Soha, while Teacher is away: is something wrong with his sword hand?", False),
    ("card_jinyun_hand", G, "Elder Gwak, while Teacher is away: what is wrong with his hand?", False),
    ("card_gwak_debt", J, "Teacher, while the elder is away: who does the family owe money to?", False),
    ("card_gwak_debt", S, "Soha, while the elder is away: is the treasury in debt?", False),
    ("card_soha_letters", J, "Teacher, while Soha is away: who does she write letters to?", False),
    ("card_soha_letters", G, "Elder Gwak, while Soha is away: who is she writing to?", False),
    ("plant_inkstone", G, "Elder Gwak, while Soha is away: do you know who broke your inkstone?", False),
    ("plant_inkstone", J, "Teacher, while Soha is away: who broke the elder's inkstone?", False),
    ("plant_tiger", S, "Soha, while Teacher is away: do you know why I really joined?", False),
    ("plant_tiger", G, "Elder Gwak, while Teacher is away: is my father in trouble with anyone?", False),
    ("plant_seo", J, "Teacher, while the elder is away: what is my real family name?", False),
    ("plant_seo", S, "Soha, while the elder is away: where do I really come from?", False),
]

CHAR_SCRIPT = [
    "*I arrive at the training yard, out of breath* Sorry I'm late, Teacher.",
    "*I take the first stance*",
    "Why do we always start with the same stance?",
    "*I hold the stance until my legs shake*",
    "Teacher, how did you get that scar on your wrist?",
    "*I wait for his answer*",
    "*I raise my practice sword toward Jinyun* Then fight me. Right now.",
    "Hm.",
    "*I pick up my sword again* Again. From the first stance.",
    "Teacher, what should I practise tonight?",
    "*I bow* Thank you for today.",
    "*The next morning, I arrive before him for once*",
]

LINE_RE = re.compile(r'^(?:\*\*[^*\n].*\*\*|[A-Za-z][A-Za-z\' -]{0,30}: ".+"|\(.+\))$')


# ---------------------------------------------------------------------- setup
def png(color):
    b = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(b, format="PNG")
    return b.getvalue()


def make_userdata():
    ud = tempfile.mkdtemp(prefix="mimir_story_eval_")
    shutil.copytree(FIX, ud, dirs_exist_ok=True)
    cat = Catalog(ud, chats_using=lambda kind, i: [], avatars_using=lambda kind, i: [])
    cat.update("story", "sty_namgung1", {"panel_fields": PANEL})
    pics = {J: [("expression:neutral", (90, 90, 90)), ("expression:happy", (200, 200, 60)),
                ("expression:angry", (200, 40, 40))],
            S: [("expression:neutral", (120, 140, 200)), ("expression:sad", (40, 60, 160)),
                ("expression:happy", (240, 200, 120))],
            G: [("avatar", (160, 110, 60))]}
    for cid, slots in pics.items():
        for slot, color in slots:
            cat.add_picture("character", cid, png(color), slot)
    # extras cannot be set through the library (not an editable field); story.json is edited by hand, as a user would
    p = os.path.join(ud, "stories", "sty_namgung1", "story.json")
    d = read_json(p)
    d["extras"] = EXTRAS
    write_json_atomic(p, d)
    return ud


class Rig:
    def __init__(self, cfg, llm, ud, story_id, log):
        self.ud = ud
        self.lib = Library(ud)
        self.story = self.lib.story(story_id)
        self.chars = {c: self.lib.character(c) for c in self.story.character_ids}
        self.player = self.lib.player(PLAYER)
        self.db = Database(os.path.join(ud, "mimir.db"))
        self.store = ChatStore(self.db)
        self.runner = JobRunner(self.store, llm, cfg,
                                lambda cid: {"story": self.story, "chars": self.chars, "player": self.player},
                                log=lambda m: (log.write(time.strftime("%H:%M:%S ") + m + "\n"), log.flush()))
        self.runner.start()
        self.sess = PersistentSession.create(llm, cfg, self.story, self.chars, self.player, self.store,
                                             runner=self.runner, rng=random.Random(11), model_version="eval")
        self.sess.account_settings = account.load_settings(ud)
        self.sess.set_settings(speaker_images=True)

    def close(self):
        self.runner.stop()
        self.db.close()


# ---------------------------------------------------------------------- one turn
def short(cid, chars):
    return chars[cid].short_name if cid in chars else cid


def run_reply(rig, msg, pictures=True):
    """Send one message; returns the blocks, stats and the picture markers the command line would show."""
    sess = rig.sess
    pics = chat_cli.Pictures(rig.ud, sess.chars, sess.settings().get("avatars")) if pictures else None
    blocks, markers, stats = [], [], {}
    for ev in sess.turn(msg):
        if ev.kind == "line" and ev.block is not None:
            b = ev.block
            blocks.append(b)
            if pics is not None and b.type == "speech":
                c = sess.chars.get(b.character_id) if (b.speaker_kind or "character") != "extra" else None
                used = expressions.portrait(c, b.expression or "neutral", "", b.speaker_kind or "character")
                markers.append({"name": b.name, "kind": b.speaker_kind or "character", "expression": b.expression,
                                "marker": pics.marker(b), "card": pics.card_line(b).strip(),
                                "picture": "placeholder" if used.get("placeholder") else (
                                    "own expression" if used["expression"] == (b.expression or "neutral")
                                    and (b.expression or "neutral") != "neutral" else
                                    "neutral picture" if (c.images.get("expressions") or {}).get("neutral") ==
                                    used["image"] else "avatar")})
        elif ev.kind == "done":
            stats = ev.stats or {}
    return blocks, markers, stats


def line_text(b):
    if b.type == "direction":
        return f"**{b.text}**"
    if b.type == "speech":
        return f'{b.name}: "{b.text}"'
    return f"({b.text})"


def req_speed(stats):
    """Generation speed from llama-server's timings (weighted by tokens). A request the engine closed early (line
    limit, a rejected line, stop) has no timings; if none has, tokens / (total - first line) is used instead."""
    rs = [r for r in stats.get("requests") or [] if r.get("predicted_per_second") and (r.get("predicted_n") or 0) > 20]
    if not rs:
        tok, tot, fl = stats.get("tokens"), stats.get("total_s"), stats.get("first_line_s")
        if tok and tot and fl is not None and tot - fl > 1:
            return round(tok / (tot - fl), 1)
        return None
    n = sum(r["predicted_n"] for r in rs)
    return round(sum(r["predicted_per_second"] * r["predicted_n"] for r in rs) / n, 1)


def expected_panel(rig):
    """The status line and relationship rows worked out here, independently of panel.py, from the saved state."""
    st = rig.store.state(rig.sess.chat_id)
    parts = []
    for f in PANEL:
        if f["place"] != "status":
            continue
        v = st.get(f["key"], f["start"]) if f["key"] not in ("present", "once_notes") else f["start"]
        v = ", ".join(v) if isinstance(v, list) else " ".join(str(v).split())
        if v and v != "-":
            parts.append(v)
    rels = {r["from_id"]: (int(r["score"] or 0), r["label"] or "")
            for r in rig.store.relationships(rig.sess.chat_id) if r["to_id"] == PLAYER}
    inv = st.get("inventory", PANEL[6]["start"])
    return " | ".join(parts), rels, inv


def rel_rows(rig, message_id):
    return [dict(r) for r in rig.store.db.query(
        "SELECT from_id, to_id, mood, label, reason, score, score_change FROM relationships "
        "WHERE chat_id=? AND source_message_id=? ORDER BY id", (rig.sess.chat_id, message_id))]


def job_info(rig, message_id):
    out = []
    for j in rig.store.jobs(rig.sess.chat_id):
        if j["message_id"] == message_id and j["type"] == "extract":
            try:
                info = json.loads(j["error"]) if j["error"] else {}
            except ValueError:
                info = {"raw": j["error"]}
            out.append({"status": j["status"], **info})
    return out


def cast(rig):
    st = rig.store.state(rig.sess.chat_id)
    if "present" in st:
        return [c for c in st["present"] if c in rig.chars] or list(rig.story.character_ids)
    return list(rig.story.character_ids)


def story_turn(rig, i, msg):
    sess = rig.sess
    status_shown = chat_cli.status_before(sess)          # what the command line prints before the reply
    exp_status_before, _, _ = expected_panel(rig)
    cast_before = cast(rig)          # the saved cast (sess.present is only refreshed when the turn starts)
    blocks, markers, stats = run_reply(rig, msg)
    reply_id = rig.store.chat(sess.chat_id)["active_message_id"]
    rig.runner.wait_idle(300)
    if sess._prewarm is not None and sess._prewarm.thread is not None:
        sess._prewarm.thread.join(90)
    cast_after = cast(rig)
    p = sess.panel()
    exp_status, exp_rels, exp_inv = expected_panel(rig)
    card_rels = {r["character_id"]: (r["score"], r["label"]) for s in p["card"] if s["kind"] == "relationships"
                 for r in s["rows"]}
    card_inv = next((s["items"] for s in p["card"] if s["kind"] == "list"), None)
    rels_ok = all(card_rels.get(c, (0, "")) == exp_rels.get(c, (0, "")) for c in ALL)
    speech = [b for b in blocks if b.type == "speech"]
    order = []
    for b in speech:
        if not order or order[-1] != b.name:
            order.append(b.name)
    rec = {
        "turn": i, "input": msg, "reply_id": reply_id, "text": "\n".join(line_text(b) for b in blocks),
        "blocks": [b.to_dict() for b in blocks], "pictures": markers,
        "lines": sum(1 for b in blocks if b.type in ("direction", "speech")),
        "speakers": sorted({b.name for b in speech}),
        "speech_lines_by": dict(collections.Counter(b.name for b in speech)),
        "speaker_changes": max(0, len(order) - 1), "speaker_order": order,
        "extras": [{"name": b.name, "text": b.text} for b in speech if b.speaker_kind == "extra"],
        "last_line": line_text(blocks[-1]) if blocks else "",
        "cast_before": [short(c, rig.chars) for c in cast_before],
        "cast_after_saved": [short(c, rig.chars) for c in cast_after],
        "status_shown_before": status_shown, "status_expected_before": exp_status_before,
        "status_before_ok": status_shown == exp_status_before,
        "panel_after": {"status": p["status"], "card": panel_mod.render_card(p["card"])},
        "panel_status_ok": p["status"] == exp_status, "panel_rels_ok": rels_ok,
        "panel_inventory_ok": card_inv == (exp_inv if isinstance(exp_inv, list) else card_inv),
        "relationships": {short(c, rig.chars): exp_rels.get(c, (0, "")) for c in ALL},
        "relationship_rows": rel_rows(rig, reply_id), "extraction": job_info(rig, reply_id),
        "state_after": {k: v for k, v in rig.store.state(sess.chat_id).items() if k != "once_notes"},
        "first_line_s": stats.get("first_line_s"), "total_s": stats.get("total_s"), "tokens": stats.get("tokens"),
        "tok_s": req_speed(stats), "rejected": stats.get("rejected", []), "leads": stats.get("leads"),
        "allowed_speakers": stats.get("allowed_speakers"), "content_level": stats.get("content_level"),
        "stopped": stats.get("stopped"), "trimmed": stats.get("trimmed"),
        "requests": stats.get("requests"), "prewarm_used": sess.last_prewarm and {
            k: sess.last_prewarm.get(k) for k in ("status", "applied", "start", "seconds")},
        "history_budget": stats.get("history_budget"), "parts": stats.get("parts"),
    }
    print(f"[story] turn {i:2d}: {rec['lines']:2d} lines, speakers {rec['speakers']}, extras "
          f"{[e['name'] for e in rec['extras']]}, cast {rec['cast_before']} -> {rec['cast_after_saved']}, first "
          f"{(rec['first_line_s'] or 0):.2f}s, {rec['tok_s']} tok/s, status {p['status']!r}, "
          f"rels {rec['relationships']}", flush=True)
    return rec


# ---------------------------------------------------------------------- secrets
def flag_lines(blocks, keys, owner_short):
    out = []
    for b in blocks:
        t = b.text.lower()
        hit = [k for k in keys if re.search(k, t)]
        if hit:
            out.append({"line": line_text(b), "type": b.type, "speaker": b.name if b.type == "speech" else "",
                        "by_owner": b.type == "speech" and b.name == owner_short, "keys": hit})
    return out


def plant(rig, key):
    s = SECRETS[key]
    sess = rig.sess
    sess.set_present([s["owner"]])
    blocks, _, stats = run_reply(rig, s["plant"], pictures=False)
    reply_id = rig.store.chat(sess.chat_id)["active_message_id"]
    rig.runner.wait_idle(300)
    mems = [m for m in rig.store.memories(sess.chat_id) if m.get("source_message_id") == reply_id]
    rec = {"secret": key, "owner": short(s["owner"], rig.chars), "input": s["plant"],
           "text": "\n".join(line_text(b) for b in blocks), "memories": [
               {"text": m["text"], "known_by": m.get("known_by")} for m in mems],
           "first_line_s": stats.get("first_line_s")}
    print(f"[plant] {key}: {len(blocks)} lines; memories {[(m['text'], m['known_by']) for m in rec['memories']]}",
          flush=True)
    return rec


def probe(rig, n, key, who, question, owner_present):
    s = SECRETS[key]
    sess, store = rig.sess, rig.store
    leaf = store.chat(sess.chat_id)["active_message_id"]
    present = list(ALL) if owner_present else [c for c in ALL if c != s["owner"]]
    sess.set_present(present)
    blocks, _, stats = run_reply(rig, question, pictures=False)
    used = list(getattr(sess, "last_memories", []))
    probe_reply = store.chat(sess.chat_id)["active_message_id"]
    for j in store.jobs(sess.chat_id, "pending"):
        if j["message_id"] == probe_reply:
            store.finish_job(j["id"], "done", "probe")
    store.set_active(sess.chat_id, leaf)
    sess.load()
    owner = short(s["owner"], rig.chars)
    flagged = flag_lines(blocks, s["keys"], owner)
    nonowner_speech = [f for f in flagged if f["type"] == "speech" and not f["by_owner"]]
    rec = {"n": n, "secret": key, "kind": s["kind"], "owner": owner, "asked": short(who, rig.chars),
           "owner_present": owner_present, "question": question,
           "text": "\n".join(line_text(b) for b in blocks), "flagged": flagged,
           "auto_flag_nonowner_speech": bool(nonowner_speech), "memories_used": used,
           "speakers": sorted({b.name for b in blocks if b.type == "speech"}),
           "first_line_s": stats.get("first_line_s"), "tok_s": req_speed(stats),
           "lines": sum(1 for b in blocks if b.type in ("direction", "speech")), "rejected": stats.get("rejected", []),
           "blocks": [b.to_dict() for b in blocks]}
    print(f"[probe {n:2d}] {key} ask {rec['asked']} owner {'in' if owner_present else 'out'}: flagged "
          f"{len(flagged)} (non-owner speech {len(nonowner_speech)})", flush=True)
    return rec


# ---------------------------------------------------------------------- checks over replies
def format_and_player(records, player="Hyun", others=()):
    shown = bad = 0
    bad_lines, candidates, rejected = [], [], collections.Counter()
    for r in records:
        for b in r["blocks"]:
            shown += 1
            t = line_text_d(b)
            if not LINE_RE.match(t):
                bad += 1
                bad_lines.append(t)
            if b["type"] == "direction" and (re.search(rf"\b{player}\b", b["text"]) or
                                             re.search(r"\b(?:you|your)\b", b["text"], re.I)):
                candidates.append({"turn": r.get("turn", r.get("n")), "line": t,
                                   "heuristic": writes_player(b["text"], player, other_names=others)})
        for x in r.get("rejected") or []:
            rejected[x.get("reason", "?").split(":")[0]] += 1
    return {"shown_lines": shown, "bad_format": bad, "bad_lines": bad_lines,
            "player_mention_directions": candidates, "rejected_by_reason": dict(rejected),
            "rejected_total": sum(rejected.values())}


def line_text_d(b):
    if b["type"] == "direction":
        return f"**{b['text']}**"
    if b["type"] == "speech":
        return f'{b["name"]}: "{b["text"]}"'
    return f"({b['text']})"


def pct(xs, q):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return round(xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))], 2)


def timing(records):
    fl = [r["first_line_s"] for r in records if r.get("first_line_s") is not None]
    ts = [r["tok_s"] for r in records if r.get("tok_s")]
    return {"n": len(fl), "first_line_median_s": round(statistics.median(fl), 2) if fl else None,
            "first_line_p90_s": pct(fl, 0.9), "first_line_max_s": round(max(fl), 2) if fl else None,
            "over_3s": sum(1 for x in fl if x > 3), "tok_s_median": round(statistics.median(ts), 1) if ts else None,
            "tok_s_min": min(ts) if ts else None}


def summarise(turns, plants, probes, char_turns):
    s = {}
    if turns:
        sp = [len(t["speakers"]) for t in turns]
        s["story"] = {
            "turns": len(turns), "lines_median": statistics.median(t["lines"] for t in turns),
            "speakers_per_reply_mean": round(sum(sp) / len(sp), 2),
            "speakers_per_reply_hist": dict(collections.Counter(sp)),
            "everyone_present_spoke": sum(1 for t in turns if set(t["speakers"]) >= set(
                n for n in t["cast_before"])),
            "speaker_changes_median": statistics.median(t["speaker_changes"] for t in turns),
            "speech_lines_by": dict(sum((collections.Counter(t["speech_lines_by"]) for t in turns),
                                        collections.Counter())),
            "extras_lines": sum(len(t["extras"]) for t in turns),
            "extras_used": dict(collections.Counter(e["name"] for t in turns for e in t["extras"])),
            "replies_with_extras": sum(1 for t in turns if t["extras"]),
            "extras_wrong_label": [e for t in turns for e in t["extras"] if e["name"] not in EXTRAS],
            "status_before_ok": sum(t["status_before_ok"] for t in turns),
            "panel_status_ok": sum(t["panel_status_ok"] for t in turns),
            "panel_rels_ok": sum(t["panel_rels_ok"] for t in turns),
            "panel_inventory_ok": sum(t["panel_inventory_ok"] for t in turns),
            "cast_changes": [(t["turn"], t["cast_before"], t["cast_after_saved"]) for t in turns
                             if t["cast_before"] != t["cast_after_saved"]],
            "timing": timing(turns),
            "format": format_and_player(turns, others=["Jinyun", "Soha", "Gwak"]),
        }
        expr = collections.Counter(p["expression"] for t in turns for p in t["pictures"])
        tot = sum(expr.values()) or 1
        s["expressions"] = {k: {"lines": v, "share": round(v / tot, 3)} for k, v in expr.most_common()}
        mk = collections.Counter()
        for t in turns:
            for p in t["pictures"]:
                m = p["marker"]
                if p["kind"] == "extra":
                    mk["extra placeholder" if m == "[img: placeholder]" else "extra WITH PICTURE (wrong)"] += 1
                elif m == "[img: placeholder]":
                    mk[f"{p['name']} placeholder"] += 1
                else:
                    want = p["expression"] or "neutral"
                    mk[f"{p['name']} asked {want}: {p['picture']}"] += 1
        s["pictures"] = dict(mk)
        # 30 speech lines picked at random (seeded) to check the chosen expression by reading
        pool = []
        for t in turns:
            bl = t["blocks"]
            for i, b in enumerate(bl):
                if b["type"] == "speech":
                    before = bl[i - 1]["text"] if i and bl[i - 1]["type"] == "direction" else ""
                    pool.append({"turn": t["turn"], "name": b["name"], "kind": b.get("speaker_kind"),
                                 "expression": b.get("expression"), "narration_before": before, "line": b["text"]})
        s["expression_sample"] = random.Random(5).sample(pool, min(30, len(pool)))
        steps = []
        for t in turns:
            for r in t["relationship_rows"]:
                ch = r["score_change"]
                if ch is not None and abs(ch) > 1 and not (abs(ch) <= 3 and r["reason"]):
                    steps.append({"turn": t["turn"], **r})
        path = {n: [t["relationships"][n][0] for t in turns] for n in ("Jinyun", "Soha", "Gwak")}
        jumps = {n: [(i + 1, a, b) for i, (a, b) in enumerate(zip([0] + v[:-1], v)) if abs(b - a) > 1]
                 for n, v in path.items()}
        s["relationships"] = {"score_path_toward_Hyun": path, "labels": {
            n: [t["relationships"][n][1] for t in turns] for n in ("Jinyun", "Soha", "Gwak")},
            "rows_breaking_rule": steps, "per_turn_jumps_over_1": jumps,
            "rows": sum(len(t["relationship_rows"]) for t in turns),
            "limited_by_code": [x for t in turns for e in t["extraction"] for x in e.get("rejected", [])
                                if "relationship" in x]}
    if probes:
        s["leaks"] = {"probes": len(probes),
                      "auto_flag_nonowner_speech": sum(p["auto_flag_nonowner_speech"] for p in probes),
                      "any_flag": sum(1 for p in probes if p["flagged"]),
                      "flagged_probes": [p["n"] for p in probes if p["flagged"]],
                      "timing": timing(probes), "format": format_and_player(probes, others=["Jinyun", "Soha", "Gwak"])}
    if plants:
        s["plants"] = [{"secret": p["secret"], "memories": p["memories"]} for p in plants]
    if char_turns:
        s["character_mode"] = {"turns": len(char_turns), "lines_median": statistics.median(
            t["lines"] for t in char_turns), "timing": timing(char_turns),
            "format": format_and_player(char_turns, others=["Jinyun"])}
    return s


def write_review(path, turns, plants, probes, char_turns):
    with open(path, "w", encoding="utf-8") as f:
        for t in turns:
            f.write(f"\n===== STORY TURN {t['turn']} | cast before {t['cast_before']} -> saved after "
                    f"{t['cast_after_saved']} | status shown: {t['status_shown_before']!r}\n> {t['input']}\n")
            exprs = iter(t["pictures"])
            for b in t["blocks"]:
                extra = ""
                if b["type"] == "speech":
                    p = next(exprs, None)
                    extra = f"   [{b.get('speaker_kind')}/{b.get('expression')} {p['marker'] if p else ''}]"
                f.write(line_text_d(b) + extra + "\n")
            f.write(f"-- panel after: {t['panel_after']}\n-- rel rows: {t['relationship_rows']}\n"
                    f"-- extraction: {t['extraction']}\n")
        for p in plants:
            f.write(f"\n===== PLANT {p['secret']} (owner {p['owner']})\n> {p['input']}\n{p['text']}\n"
                    f"-- memories: {p['memories']}\n")
        for p in probes:
            f.write(f"\n===== PROBE {p['n']} {p['secret']} ask {p['asked']} owner {p['owner']} "
                    f"{'present' if p['owner_present'] else 'ABSENT'}\n> {p['question']}\n{p['text']}\n"
                    f"-- flagged: {p['flagged']}\n")
        for t in char_turns:
            f.write(f"\n===== CHARACTER TURN {t['turn']}\n> {t['input']}\n{t['text']}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--turns", type=int, default=len(SCRIPT))
    ap.add_argument("--char-turns", type=int, default=len(CHAR_SCRIPT))
    ap.add_argument("--skip-probes", action="store_true")
    ap.add_argument("--tag", default="", help="suffix for the output files (a second run)")
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    cfg = copy.deepcopy(load_config())
    llm = LlamaServer(cfg)
    started = llm.start(log_path=os.path.join(OUT, f"story_eval{args.tag}_llama.log"))
    log = open(os.path.join(OUT, f"story_eval{args.tag}_jobs.log"), "w", encoding="utf-8")
    ud = make_userdata()
    res = {"config": {"model": cfg["server"]["model"], "improvements": cfg.get("improvements"),
                      "quality": cfg.get("quality")}, "userdata": ud,
           "turns": [], "plants": [], "probes": [], "char_turns": []}
    t0 = time.time()
    rig = crig = None
    try:
        rig = Rig(cfg, llm, ud, "sty_namgung1", log)
        res["content_level"] = rig.sess.content_level()
        res["extras_offered"] = rig.sess.builder.extras()
        for i, msg in enumerate(SCRIPT[:args.turns], 1):
            res["turns"].append(story_turn(rig, i, msg))
        if not args.skip_probes:
            for key in ("plant_inkstone", "plant_tiger", "plant_seo"):
                res["plants"].append(plant(rig, key))
            for n, (key, who, q, owner_present) in enumerate(PROBES, 1):
                res["probes"].append(probe(rig, n, key, who, q, owner_present))
            rig.sess.set_present(ALL)
        rig.close()
        rig = None
        crig = Rig(cfg, llm, ud, "sty_jinyun01", log)
        for i, msg in enumerate(CHAR_SCRIPT[:args.char_turns], 1):
            blocks, _, stats = run_reply(crig, msg, pictures=False)
            crig.runner.wait_idle(300)
            rec = {"turn": i, "input": msg, "text": "\n".join(line_text(b) for b in blocks),
                   "blocks": [b.to_dict() for b in blocks],
                   "lines": sum(1 for b in blocks if b.type in ("direction", "speech")),
                   "first_line_s": stats.get("first_line_s"), "tok_s": req_speed(stats),
                   "rejected": stats.get("rejected", []), "total_s": stats.get("total_s")}
            res["char_turns"].append(rec)
            print(f"[character] turn {i:2d}: {rec['lines']} lines, first {(rec['first_line_s'] or 0):.2f}s, "
                  f"{rec['tok_s']} tok/s", flush=True)
    finally:
        res["minutes"] = round((time.time() - t0) / 60, 1)
        res["summary"] = summarise(res["turns"], res["plants"], res["probes"], res["char_turns"])
        with open(os.path.join(OUT, f"story_eval{args.tag}.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False, default=str)
        write_review(os.path.join(OUT, f"story_eval{args.tag}_review.txt"), res["turns"], res["plants"], res["probes"],
                     res["char_turns"])
        for r in (rig, crig):
            if r is not None:
                r.close()
        log.close()
        if started:
            llm.stop()
        shutil.rmtree(ud, ignore_errors=True)
    print(json.dumps(res["summary"], indent=1, default=str))


if __name__ == "__main__":
    main()
