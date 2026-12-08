"""Mimir command-line chat (saved in userdata/mimir.db).

  .venv/Scripts/python -m server.chat_cli --story sty_jinyun01 --player ply_hyun0001 [--scenario ID]   (new chat)
  .venv/Scripts/python -m server.chat_cli --chat 3                                                      (continue chat 3)
  .venv/Scripts/python -m server.chat_cli --list                                                        (list chats)
  --userdata DIR uses another userdata folder (tests use a temporary copy). --fallback uses the smaller model.

A new chat copies the defaults from userdata/settings.json and opens with the chosen starting scenario (or the
character's greeting). Drafts and archived titles cannot start a chat. The trash (30 days) is emptied at start.

Type /help in the chat for every command. Ctrl+C while a reply is being written stops it and keeps the lines
already shown; Ctrl+C at the prompt quits.

Phase 4 part B shows, all from saved data (never from the reply text):
- "Status: ..." before each reply, when the story has status fields (the story's panel_fields with place "status").
- With speaker images on (/images on|off, a chat setting): each speech line ends with its portrait, for example
  [img: chr_jinyun01/images/img_0123456789ab.png (happy)] or [img: placeholder], and the speaker's card line
  ([card: Name | affiliation | rank]) follows the first line of each new speaker.
- /info (status line and info card at the latest reply), /level (content level and why), /innocence on|off|story,
  /present (who is in the scene; the background check after each reply also moves people in and out), /extras.
The 18+ flag is read from settings.json before every reply (only server.library.admin sets it). Nothing typed in a
chat can change it, and /level never offers to raise the level.

Characters, stories, personas and lore:  .venv/Scripts/python -m server.library.cli --help
The 18+ self-declaration (this PC only):  .venv/Scripts/python -m server.library.admin adult --status
"""
import argparse
import json
import os
import signal
import sys
import threading
import time

from .engine import content as content_mod
from .engine import expressions
from .engine.config import ROOT, load_config
from .engine.llm import LlamaServer, LLMError
from .engine.models import Library, DefinitionError, NotPlayable
from .library import settings as account
from .library.images import resolve_path as picture_path
from .memory.backup import make_backup, list_backups
from .memory.db import Database
from .memory import panel as panel_mod
from .memory.jobs import JobRunner
from .memory.session import PersistentSession
from .memory.store import ChatStore, DEPTHS, LENGTHS, WRITING_STYLES

HELP = """Story:    /regen  /resume  /continue  /swipe [N|prev|next]  /auto  /stats  /quit
Scene:    /info (status line and info card)  /present (who is here)  /present Name,Name (set who is here)  /extras
Messages: /history  /copy ID  /edit ID TEXT  /delete ID  /delete-after ID  /trash  /restore ID
          /branch ID  /branches  /switch ID  /pin ID [TEXT]  /rate ID up|down|clear [NOTE]  /resend ID
Notes:    /notes  /note add TEXT  /note edit N TEXT  /note del N      (or type (side note) in a message)
Settings: /settings  /length short|normal  /depth brief|normal|rich  /style NAME [YOUR OWN TEXT | -]
          /images on|off (portraits and speaker cards)  /avatar player|NAME IMAGE|-  /scenario
Content:  /level (this chat's content level and why)  /innocence on|off|story (story = use the story's setting)
Memory:   /mem  /mem add TEXT  /mem edit ID TEXT  /mem pin ID  /mem unpin ID  /mem del ID
Files:    /backup  /export FILE  /import FILE
Styles:   default, novel, casual, dramatic, slow_burn. "-" clears your own style text or a chat avatar.
Stop:     Ctrl+C while a reply is being written stops it and keeps what was shown. Ctrl+C at the prompt quits.
Your own shortcuts: "slash_commands" in settings.json, for example "/night": "(the next scene should be at night)".
          Text after a shortcut is added after its text. Built-in commands always win.
Input:    *action*  plain speech  (side note)  \\( for a real bracket.
Library:  python -m server.library.cli ...   (create, edit, import or export characters, stories, personas, lore)
18+ flag: python -m server.library.admin adult --confirm|--revoke|--status   (PC only, never from a chat)"""

YES = "yes"


def show(block, pictures=None):
    """Print one line of a reply. pictures: a Pictures helper when speaker images are on (portrait marker after each
    speech line, the speaker card line after the first line of each new speaker), or None."""
    if block is None:
        return
    if block.type == "direction":
        print(f"**{block.text}**", flush=True)
    elif block.type == "speech":
        line = f'{block.name}: "{block.text}"'
        if pictures is not None:
            line += "  " + pictures.marker(block)
        print(line, flush=True)
        if pictures is not None:
            card = pictures.card_line(block)
            if card:
                print(card, flush=True)
    else:
        print(f"({block.text})", flush=True)


class Pictures:
    """Portraits and speaker cards for the command line (the app will show the pictures themselves).
    The picture follows expressions.portrait: the expression's own picture, the chat's chosen avatar, the neutral
    picture, the card's avatar, then the placeholder. Extras (unnamed people such as "Guard") always get the
    placeholder. A picture whose file is missing shows the placeholder."""

    def __init__(self, userdata, chars, avatars=None):
        self.userdata = userdata
        self.chars = chars or {}
        self.avatars = avatars if isinstance(avatars, dict) else {}
        self.last_speaker = None

    def _char(self, block):
        if (block.speaker_kind or "character") == "extra":
            return None
        return self.chars.get(block.character_id)

    def marker(self, block):
        c = self._char(block)
        mood = block.expression or "neutral"
        kind = "extra" if c is None else "character"
        if c is None:
            return "[img: placeholder]"
        folder = os.path.join(self.userdata, "characters", c.id, "images")
        # a picture whose file is missing is skipped: the next one in the order is tried, then the placeholder
        pic = expressions.portrait(c, mood, self.avatars.get(c.id) or "", kind,
                                   exists=lambda name: os.path.isfile(os.path.join(folder, name)))
        if pic.get("placeholder"):
            return "[img: placeholder]"
        return f"[img: {c.id}/images/{pic['image']} ({pic['expression']})]"

    def card_line(self, block):
        """'[card: Name | affiliation | rank]' when the speaker changed since the last speech line, else ''."""
        who = (block.speaker_kind or "character", block.character_id, block.name)
        if who == self.last_speaker:
            return ""
        self.last_speaker = who
        c = self._char(block)
        if c is None:
            return f"  [card: {block.name} (unnamed extra) | placeholder]"
        folder = os.path.join(self.userdata, "characters", c.id)
        card = panel_mod.speaker_card(c, block.expression or "neutral",
                                      lambda cid, e: picture_path(folder, c.images, e))
        bits = [card["name"]] + [x for x in (card["affiliation"], card["rank"]) if x]
        return f"  [card: {' | '.join(bits)}]"


def _pictures(app, sess):
    """A Pictures helper when this chat's speaker images setting is on, else None."""
    try:
        st = sess.settings()
        if not isinstance(st, dict) or st.get("speaker_images") is not True:
            return None
        return Pictures(app.userdata, sess.chars, st.get("avatars"))
    except Exception:            # never let the pictures break a reply
        return None


class App:
    def __init__(self, cfg, userdata, llm=None):
        self.cfg = cfg
        self.userdata = userdata
        self.lib = Library(userdata)
        self.db = Database(os.path.join(userdata, "mimir.db"))
        self.store = ChatStore(self.db)
        self.llm = llm or LlamaServer(cfg)
        self.runner = None
        self.defs = {}
        self.settings = account.load_settings(userdata)
        self.ask = input              # replaced in tests

    # ------------------------------------------------------------ definitions
    def _load_for_chat(self, kind, i):
        """An existing chat may keep using an ARCHIVED title (archiving is what happens instead of deleting one a
        chat uses). Drafts with missing required fields are still refused: the content rules need the ages."""
        get = {"story": self.lib.story, "character": self.lib.character, "persona": self.lib.player}[kind]
        obj = get(i, allow_draft=True)
        if obj.missing:
            raise NotPlayable(f"{kind} {i} cannot be played; missing: {', '.join(obj.missing)}. "
                              "Fix it with python -m server.library.cli")
        return obj

    def playable(self, kind, i):
        """A definition that may START a chat. Drafts and archived titles are refused, with the missing fields."""
        get = {"story": self.lib.story, "character": self.lib.character, "persona": self.lib.player}[kind]
        try:
            return get(i)
        except NotPlayable as e:
            obj = get(i, allow_draft=True)
            hint = f"missing: {', '.join(obj.missing)}" if obj.missing else "nothing is missing: mark it ready"
            if kind == "story" and not obj.missing and not obj.archived and obj.status == "ready":
                hint = "check its characters"          # the story is fine: one of its characters was refused
            raise NotPlayable(f"{e} ({hint}; use python -m server.library.cli)") from None

    @staticmethod
    def check_scenario(st, scenario_id):
        """A new chat's starting scenario must exist in the story (checked before the model is started)."""
        if scenario_id and scenario_id != "default" and \
                not any(x.get("id") == scenario_id for x in st.starting_scenarios):
            names = ", ".join(x["id"] for x in st.starting_scenarios)
            raise ValueError(f"this story has no starting scenario called {scenario_id!r} (it has: {names})")

    def context(self, chat_id):
        if chat_id not in self.defs:
            ch = self.store.chat(chat_id)
            if ch is None:
                raise KeyError(f"chat {chat_id} does not exist (--list shows chats)")
            st = self._load_for_chat("story", ch["story_id"])
            self.defs[chat_id] = {"story": st,
                                  "chars": {c: self._load_for_chat("character", c) for c in st.character_ids},
                                  "player": self._load_for_chat("persona", ch["player_id"])}
        return self.defs[chat_id]

    def purge_trash(self):
        """Empty what has been in the trash for 30 days, in every chat."""
        return self.store.purge_trash()

    def start_jobs(self):
        if self.cfg["memory"]["extract"]:
            log = open(os.path.join(self.userdata, "logs", "jobs.log"), "a", encoding="utf-8")
            self.runner = JobRunner(self.store, self.llm, self.cfg, self.context,
                                    max_attempts=self.cfg["memory"]["max_job_attempts"],
                                    log=lambda msg: (log.write(time.strftime("%H:%M:%S ") + msg + "\n"), log.flush()))
            self.runner.start()

    def maybe_backup(self, label=""):
        b = list_backups(self.userdata)
        due = not b or time.time() - os.path.getmtime(os.path.join(self.userdata, "backups", b[-1], "mimir.db")) > \
            self.cfg["backup"]["every_hours"] * 3600
        if due or label:
            return make_backup(self.userdata, self.db, keep=self.cfg["backup"]["keep"], label=label)

    def model_version(self):
        return os.path.basename(self.cfg["server"]["model"])

    def _new_chat_defaults(self, story, player):
        """settings.json chat_defaults for a new chat: default avatars keep only pictures that this chat's persona or
        this story's characters really have (a default picture of another persona or a character not in the story is
        left out, so the chat shows the normal picture instead of a placeholder)."""
        cd = dict((self.settings or {}).get("chat_defaults") or {}) if isinstance(self.settings, dict) else {}
        av = cd.get("avatars")
        if isinstance(av, dict):
            keep = {}
            for who, name in av.items():
                if not name:
                    continue
                if who == "player":
                    folder = os.path.join(self.userdata, "players", player.id, "images")
                elif who in story.character_ids:
                    folder = os.path.join(self.userdata, "characters", who, "images")
                else:
                    continue
                if os.path.isfile(os.path.join(folder, os.path.basename(name))):
                    keep[who] = name
            cd["avatars"] = keep
        return cd

    def open_session(self, chat_id=None, story_id=None, player_id=None, scenario_id=None):
        if chat_id is None:
            st = self.playable("story", story_id)       # refuses drafts and archived titles, listing missing fields
            chars = {c: self.playable("character", c) for c in st.character_ids}
            player = self.playable("persona", player_id)
            defaults = self._new_chat_defaults(st, player)
            s = PersistentSession.create(self.llm, self.cfg, st, chars, player, self.store, runner=self.runner,
                                         model_version=self.model_version(), scenario_id=scenario_id,
                                         settings=defaults)
            self.defs[s.chat_id] = {"story": st, "chars": chars, "player": player}
            for note in defaults.get("user_notes") or []:
                try:
                    s.add_user_note(note)
                except ValueError:       # e.g. a romantic note in a story with someone under 18: not added
                    pass
        else:
            c = self.context(chat_id)
            s = PersistentSession(self.llm, self.cfg, c["story"], c["chars"], c["player"], self.store, chat_id,
                                  runner=self.runner, model_version=self.model_version())
        # Only settings.json (set by server.library.admin on this PC) feeds the 18+ flag; step() reloads it.
        s.account_settings = account.load_settings(self.userdata)
        return s


# ---------------------------------------------------------------------- custom slash commands
def expand_slash(raw, slash_commands):
    """My own shortcut (settings.json slash_commands) -> its text. "/night" becomes its text; "/night more words"
    becomes its text, a space, then "more words". Built-in commands always win. The result is sent as a message:
    it is never run as a command or expanded again. Returns (text, expanded)."""
    if not raw.startswith("/"):
        return raw, False
    parts = raw.split(maxsplit=1)
    name = parts[0]
    if name in account.BUILTIN_COMMANDS or name not in (slash_commands or {}):
        return raw, False
    text = slash_commands[name]
    if len(parts) > 1:
        text = f"{text} {parts[1]}"
    return text, True


# ---------------------------------------------------------------------- playing a reply (with Ctrl+C = stop)
class _StopOnCtrlC:
    """While a reply is being written, Ctrl+C asks the session to stop (the engine closes the request to
    llama-server, which cancels it) instead of quitting."""

    def __init__(self, sess):
        self.sess = sess
        self.pressed = False
        self.old = None

    def _handler(self, signum, frame):
        self.pressed = True
        self.sess.request_stop()

    def __enter__(self):
        if threading.current_thread() is threading.main_thread():
            self.old = signal.signal(signal.SIGINT, self._handler)
        return self

    def __exit__(self, *exc):
        if self.old is not None:
            signal.signal(signal.SIGINT, self.old)
        return False


def play(sess, events, raw="", log=None, pictures=None, status=""):
    """Print a reply as it is written. Returns the 'done' stats (or {}).
    status: the status line to print first (from saved state); pictures: see show()."""
    stats, shown = {}, 0
    print()
    if status:
        print(f"Status: {status}", flush=True)
    with _StopOnCtrlC(sess) as stop:
        try:
            for ev in events:
                if ev.kind == "line":
                    show(ev.block, pictures)
                    shown += 1
                elif ev.kind == "error":
                    print(ev.text)
                elif ev.kind == "done":
                    stats = ev.stats or {}
        except KeyboardInterrupt:
            # Only when the handler could not be installed: closing the generator counts as a stop too.
            stop.pressed = True
            sess.request_stop()
            events.close()
        except (ValueError, KeyError) as e:      # a refused action (a bad id, a message in the trash...)
            print(f"  ({e})")
    if stop.pressed or stats.get("user_stop"):
        print("(stopped)" if shown else "(stopped before any line was written)")
    if log is not None and stats:
        log.write(json.dumps({"input": raw, "stats": stats}, ensure_ascii=False, default=str) + "\n")
        log.flush()
    return stats


# ---------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description="Mimir command-line chat. Type /help in a chat for the commands.",
                                 epilog="Library: python -m server.library.cli. 18+ flag: python -m "
                                        "server.library.admin adult --status")
    ap.add_argument("--story")
    ap.add_argument("--player", help="persona id (default: chat_defaults.persona_id in settings.json)")
    ap.add_argument("--scenario", help="starting scenario id for a new chat (default: default)")
    ap.add_argument("--chat", type=int)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--userdata", default=os.path.join(ROOT, "userdata"))
    ap.add_argument("--fallback", action="store_true", help="use the smaller fallback model")
    a = ap.parse_args(argv)
    cfg = load_config()
    os.makedirs(os.path.join(a.userdata, "logs"), exist_ok=True)
    app = App(cfg, a.userdata)
    player = a.player or app.settings["chat_defaults"].get("persona_id")
    if a.list:
        for c in app.store.chats():
            print(f"  chat {c['id']}: {c['title']} ({c['story_id']}, {c['player_id']})")
        app.db.close()
        return 0
    if a.chat is None and not (a.story and player):
        print("Give --chat ID to continue a chat, or --story and --player for a new one (--list shows chats).")
        app.db.close()
        return 1
    started = False      # no exit backup when nothing ran (a wrong id is refused before the model starts)
    n = 0
    try:
        n = app.purge_trash()
        if n:
            print(f"(Emptied {n} message(s) that were in the trash for more than 30 days.)")
        if a.chat is None:                       # check the definitions before starting the model
            st = app.playable("story", a.story)
            for c in st.character_ids:
                app.playable("character", c)
            app.playable("persona", player)
            app.check_scenario(st, a.scenario)
        else:
            app.context(a.chat)
        app.llm.start(log_path=os.path.join(a.userdata, "llama-server.log"),
                      model=cfg["server"]["fallback_model"] if a.fallback else None)
        started = True
        app.maybe_backup()
        app.start_jobs()
        sess = app.open_session(a.chat, a.story, player, a.scenario)
        return chat(app, sess)
    except (LLMError, DefinitionError, FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return 1
    finally:
        if app.runner:
            app.runner.stop()
        try:
            if started or n:
                app.maybe_backup(label="exit")
        except Exception as e:  # a failed backup must not hide the real error
            print(f"(Backup on exit failed: {e})")
        app.db.close()
        app.llm.stop()     # only stops a server this process started


def chat(app, sess):
    log = open(os.path.join(app.userdata, "logs", f"cli-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "a",
               encoding="utf-8")
    print(f"Mimir: {sess.story.title} ({sess.story.mode} mode), chat {sess.chat_id}. You are {sess.player.name}. "
          f"/help for commands, /quit to leave.\n")
    if sess.history:
        for line in sess.history[-1].text.splitlines():
            print(line)
    if sess.dangling_user:
        print("\n(Your last message never got a reply. Type /resume to write it.)")
    try:
        while True:
            try:
                raw = app.ask(f"\n{sess.player.name}> ").strip()
            except EOFError:
                break
            if not step(app, sess, raw, log):
                break
    except KeyboardInterrupt:          # Ctrl+C at the prompt quits
        pass
    finally:
        log.close()
    return 0


def load_account(app, sess):
    """Read the account settings again (so `server.library.admin adult --confirm|--revoke` applies from the next
    reply without a restart) and hand them to the session. The engine reads only adult_confirmed, and only an exact
    True; chat text never reaches this."""
    try:
        acct = account.load_settings(app.userdata)
    except Exception:
        acct = {}
    sess.account_settings = acct if isinstance(acct, dict) else {}
    return sess.account_settings


def load_definitions(app, sess):
    """Read the chat's story, characters and persona from disk again (before every line I type), so a library edit
    made while the chat is open (an age, card text, the story's innocence or lore) applies from the next reply. The
    content level is worked out from these every turn.
    Drafts and archived titles are still read (an open chat keeps working). A definition that cannot be read any more
    (deleted, or a broken age) keeps its last version but with NO age, so the content level becomes "none" until it
    is fixed: a broken card must never leave an old, higher level in place."""
    import dataclasses
    try:
        st = app.lib.story(sess.story.id, allow_draft=True)
    except Exception:
        st = sess.story
    chars = {}
    for cid in st.character_ids:
        try:
            chars[cid] = app.lib.character(cid, allow_draft=True)
        except Exception:
            old = sess.chars.get(cid)
            if old is not None:
                chars[cid] = dataclasses.replace(old, age=None)
            # a character never loaded at all stays out: content.level counts it as "could not be checked" (none)
    try:
        player = app.lib.player(sess.player.id, allow_draft=True)
    except Exception:
        player = dataclasses.replace(sess.player, age=None)
    sess.story, sess.player = st, player
    sess.chars.clear()                   # the same dict object: the prompt builder and pictures keep pointing at it
    sess.chars.update(chars)
    sess.present = [c for c in sess.present if c in sess.chars] or [c for c in st.character_ids if c in sess.chars]
    app.defs[sess.chat_id] = {"story": st, "chars": sess.chars, "player": player}   # background jobs too
    return st, sess.chars, player


def step(app, sess, raw, log=None):
    """Handle one line I typed. Returns False when the chat should end."""
    if not raw:
        return True
    if raw == "/quit":
        return False
    load_account(app, sess)
    load_definitions(app, sess)
    text, expanded = expand_slash(raw, app.settings.get("slash_commands"))
    if not expanded and text.startswith("/"):
        before = status_before(sess, text)       # worked out before the command changes anything
        events = command(app, sess, text)
        if events is not None:
            play(sess, events, raw, log, pictures=_pictures(app, sess), status=before)
        return True
    play(sess, sess.turn(text), raw, log, pictures=_pictures(app, sess), status=status_before(sess))
    return True


def status_before(sess, raw=""):
    """The status line the scene has before the next reply ('' when the story has no status fields). It comes from
    the saved state on the branch the reply will continue: for /regen that is the state before the reply being
    replaced; for /resend ID and /edit ID the state before message ID; otherwise the latest."""
    try:
        store = sess.store
        parts = raw.split()
        cmd = parts[0] if parts else ""
        base = None                                  # None = the active branch as it is now
        if cmd in ("/regen", "/resend", "/edit"):
            if cmd == "/regen":
                leaf = store.chat(sess.chat_id)["active_message_id"]
                m = store.message(leaf) if leaf else None
                if m is None:
                    return ""
                start = m["parent_id"] if m["role"] == "model" else m["id"]
            else:
                m = store.message(int(parts[1])) if len(parts) > 1 else None
                if m is None or m.get("chat_id", sess.chat_id) != sess.chat_id:
                    return ""
                start = m["id"]
            start_msg = store.message(start) if start else None
            base = start_msg["parent_id"] if start_msg else None
            if base is None:                         # the very start of the chat: only the start values
                active = set()
            else:
                active = {x["id"] for x in store.path(sess.chat_id, base)}
            state = store.state(sess.chat_id, active=active)
            text = panel_mod.status_line(sess.story, state)
        else:
            text = sess.panel()["status"]
        return text if isinstance(text, str) else ""
    except Exception:            # a status line must never stop a reply
        return ""


# ---------------------------------------------------------------------- commands
def _int(s, what="message id"):
    try:
        return int(s)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number, not {s!r}")


def _confirm(app, question):
    try:
        ans = app.ask(f"  {question} type yes: ")
    except EOFError:
        return False
    return ans.strip().lower() == YES


def _first(text, n=90):
    return " ".join((text or "").split())[:n]


def _note_by_number(sess, n):
    notes = sess.notes()
    k = _int(n, "note number")
    if not 1 <= k <= len(notes):
        raise ValueError(f"there is no note {k} (/notes lists them)")
    return notes[k - 1]


def _trashed_children(store, chat_id, parent_id):
    if parent_id is None:
        rows = store.db.query("SELECT id, role, trash_root FROM messages WHERE chat_id=? AND parent_id IS NULL AND "
                              "deleted_at IS NOT NULL AND id=trash_root ORDER BY id", (chat_id,))
    else:
        rows = store.db.query("SELECT id, role, trash_root FROM messages WHERE parent_id=? AND deleted_at IS NOT NULL "
                              "AND id=trash_root ORDER BY id", (parent_id,))
    return [dict(r) for r in rows]


def _history(sess, n=20):
    store = sess.store
    path = store.path(sess.chat_id)
    if not path:
        print("  (no messages on this branch yet)")
    for m in path[-n:]:
        marks = []
        if m["status"] != "complete":
            marks.append(f"[{m['status']}]")
        meta = m.get("meta") or {}
        if meta.get("stopped"):
            marks.append("[stopped]")
        if meta.get("continued"):
            marks.append("[continued]")
        if meta.get("auto"):
            marks.append("[auto]")
        if meta.get("opening"):
            marks.append("[opening]")
        text = _first(m["raw_text"]) or ("(time passes)" if meta.get("auto") else "")
        print(f"  [{m['id']}] {m['role']:<5} {' '.join(marks) + ' ' if marks else ''}{text}")
        for d in _trashed_children(store, sess.chat_id, m["id"]):
            print(f"      [{d['id']}] {d['role']:<5} [deleted] (in the trash; /restore {d['trash_root']})")
    tr = sess.trash()
    if tr:
        print(f"  ({len(tr)} deletion(s) in the trash: /trash)")


def _show_settings(app, sess):
    st = sess.settings()
    scen = st.get("scenario_id") or "default"
    print(f"  length: {st['length']}    depth: {st['depth']}    style: {st['writing_style']}")
    print(f"  your own style text: {st['writing_style_text'] or '(none)'}")
    print(f"  speaker images: {'on' if st['speaker_images'] else 'off'}    avatars: {st['avatars'] or '(default)'}")
    inn = st["innocence"]
    print(f"  innocence: {'from the story' if inn is None else ('on' if inn else 'off')} (/level shows the content "
          f"level)    starting scenario: {scen}    persona: {st['persona_id'] or sess.player.id}")
    acct = account.load_settings(app.userdata)
    print(f"  account: auto progress {'on' if acct['auto_progress'] else 'off'}; "
          f"{len(acct['slash_commands'])} shortcut(s): {', '.join(sorted(acct['slash_commands'])) or '(none)'}")
    print(f"  notes: {len(sess.notes())} (/notes)")


LEVEL_WORDS = {
    "none": "no romance of any kind (someone in this story is under 18 or written as a child; no setting changes this)",
    "mild": "innocent: only mild affection such as a hug, holding hands or a peck on the cheek",
    "mature": "adults may flirt, kiss and be romantic or suggestive; nothing explicit (the scene cuts away)",
    "explicit": "adults only: explicit scenes are allowed between consenting adults",
}


def _level(sess):
    """Print the content level and the reasons. It never suggests how to raise it."""
    dec = sess.content_decision()
    print(f"  content level: {dec.level} - {LEVEL_WORDS.get(dec.level, '')}")
    for r in dec.reasons:
        print(f"    because {r}")
    print("  At every level: nothing sexual about real people, and sexual violence or coercion is never written "
          "to be arousing.")


def _cast_at(sess, active):
    """Who is in the scene on these message ids (the same rule the session uses: no saved cast, or an empty one,
    means the whole cast)."""
    st = sess.store.state(sess.chat_id, active=active)
    cast = [c for c in st.get("present") or [] if c in sess.chars] if "present" in st else []
    return cast or list(sess.story.character_ids)


def _present(sess):
    """Who is in the scene now, and who came or went with the latest reply (from /present or from the background
    check after each reply). Read from the saved state, so it is up to date even between turns."""
    store = sess.store
    path = store.path(sess.chat_id)
    now = _cast_at(sess, {m["id"] for m in path})
    name = lambda cid: sess.chars[cid].short_name if cid in sess.chars else cid
    print("  present:", ", ".join(name(c) for c in now) or "-")
    away = [c for c in sess.story.character_ids if c not in now]
    if away:
        print("  not here:", ", ".join(name(c) for c in away))
    models_at = [i for i, m in enumerate(path) if m["role"] == "model"]
    if len(models_at) >= 2:
        before = _cast_at(sess, {m["id"] for m in path[:models_at[-2] + 1]})
        came = [name(c) for c in now if c not in before]
        went = [name(c) for c in before if c not in now]
        if came or went:
            print("  with the latest reply:", "; ".join(
                x for x in (f"{', '.join(came)} came in" if came else "", f"{', '.join(went)} left" if went else "")
                if x))


def _extras(sess):
    if getattr(sess.story, "mode", "") != "story":
        print("  Character mode has no extras (exactly one AI character).")
        return
    labels = sess.builder.extras()
    if not labels:
        print("  Extras are off in this story.")
        return
    print("  Unnamed extras who may say a line or two:", ", ".join(labels))
    print("  They never take part in romance, have no pictures, and do not speak in short replies.")


def _info(sess):
    p = sess.panel()
    if p["status"]:
        print(f"  Status: {p['status']}")
    lines = panel_mod.render_card(p["card"])
    for line in lines:
        print(f"  {line}")
    if not p["status"] and not lines:
        print("  (This story has no status or info card fields.)")


def _set(sess, **changes):
    new = sess.set_settings(**changes)
    shown = {k: new[k] for k in changes}
    print("  set:", ", ".join(f"{k} = {v!r}" for k, v in shown.items()), "(from the next reply)")


def _avatar(app, sess, who, image):
    if who == "player":
        key, folder = "player", os.path.join(app.userdata, "players", sess.player.id, "images")
    else:
        key = next((cid for cid, c in sess.chars.items() if who in (c.short_name, c.name, cid)), None)
        if key is None:
            raise ValueError(f"no character called {who!r} in this story")
        folder = os.path.join(app.userdata, "characters", key, "images")
    name = "" if image in ("-", "none") else image
    if name and not os.path.isfile(os.path.join(folder, os.path.basename(name))):
        raise ValueError(f"{name} is not one of {who}'s pictures (add pictures with python -m server.library.cli)")
    avatars = dict(sess.settings()["avatars"])
    avatars[key] = name
    _set(sess, avatars=avatars)


def command(app, sess, raw):
    """Handle a /command. Returns None when it is done, or a generator of reply events for play()."""
    store = sess.store
    parts = raw.split(maxsplit=2)
    cmd = parts[0]
    arg1 = parts[1] if len(parts) > 1 else ""
    rest = parts[2] if len(parts) > 2 else ""
    tail = raw[len(cmd):].strip()
    try:
        # ---------------------------------------------------- replies
        if cmd == "/help":
            print(HELP)
        elif cmd == "/regen":
            return sess.regenerate()
        elif cmd == "/resume":
            return sess.resume_dangling()
        elif cmd == "/continue":
            return sess.continue_reply()
        elif cmd == "/swipe":
            if arg1 in ("", "next"):
                r = sess.swipe(1)
            elif arg1 == "prev":
                r = sess.swipe(-1)
            else:
                r = sess.swipe(index=_int(arg1, "version number") - 1)
            print(f"  version {r['index'] + 1} of {r['count']} [{r['message_id']}]:")
            for line in r["text"].splitlines():
                print(line)
        elif cmd == "/auto":
            if not account.load_settings(app.userdata)["auto_progress"]:
                print('  Auto progress is off. To turn it on, set "auto_progress": true in '
                      f'{os.path.join(app.userdata, "settings.json")} and type /auto again.')
                return None
            return sess.auto_progress()
        elif cmd == "/resend":
            return sess.resend(_int(arg1))
        elif cmd == "/stop":
            print("  (Nothing is being written. Press Ctrl+C while a reply is being written to stop it.)")
        # ---------------------------------------------------- messages
        elif cmd == "/history":
            _history(sess)
        elif cmd == "/copy":
            print(sess.copy(_int(arg1)))
        elif cmd == "/edit":
            if not rest:
                raise ValueError("use /edit ID NEW TEXT")
            return _edit(sess, _int(arg1), rest)
        elif cmd in ("/delete", "/delete-after"):
            mid = _int(arg1)
            first = (sess.delete_one if cmd == "/delete" else sess.delete_after)(mid)
            m = store.message(mid)
            print(f"  [{mid}] {m['role']}: {_first(m['raw_text'], 120)}")
            if not first.get("needs_confirmation"):
                raise ValueError("the delete was not confirmed")
            print("  (Deleted messages stay in the trash for 30 days: /trash, /restore.)")
            q ="Delete this exchange?" if cmd == "/delete" else "Delete this message and everything after it?"
            if not _confirm(app, q):
                print("  Nothing was deleted.")
                return None
            res = (sess.delete_one if cmd == "/delete" else sess.delete_after)(mid, confirmed=True)
            print(f"  deleted {len(res['ids'])} message(s). /restore {res['trash_root']} puts them back "
                  f"(kept for 30 days).")
        elif cmd == "/trash":
            rows = sess.trash()
            if not rows:
                print("  (the trash is empty)")
            for r in rows:
                left = max(0, int((r["expires_at"] - time.time()) // 86400))
                print(f"  [{r['trash_root']}] {r['kind']:<5} {r['count']} message(s), {left} day(s) left: "
                      f"{_first(r['preview'], 80)}")
        elif cmd == "/restore":
            res = sess.restore(_int(arg1))
            print(f"  restored {len(res['ids'])} message(s).")
        elif cmd == "/branch":
            target = sess.branch_from(_int(arg1))
            print(f"  the next message starts a new branch after [{target}]." if target else
                  "  the next message starts a new branch at the start of the chat.")
        elif cmd == "/branches":
            last = next((m for m in reversed(store.path(sess.chat_id)) if m["role"] == "model"), None)
            if last:
                for k, sib in enumerate(x for x in store.siblings(last["id"]) if x["role"] == "model"):
                    mark = "*" if sib["id"] == last["id"] else " "
                    print(f" {mark}{k + 1}. [{sib['id']}] {_first(sib['raw_text'])}")
        elif cmd == "/switch":
            sess.switch_to(_int(arg1))
            print("  switched.")
        elif cmd == "/pin":
            mem = sess.pin_reply(_int(arg1), rest or None)
            print(f"  pinned as memory {mem}.")
        elif cmd == "/rate":
            score = {"up": 1, "down": -1, "clear": 0}.get(rest.split(maxsplit=1)[0] if rest else "")
            if score is None:
                raise ValueError("use /rate ID up|down|clear [note]")
            note = rest.split(maxsplit=1)[1] if len(rest.split(maxsplit=1)) > 1 else ""
            r = sess.rate(_int(arg1), score, note)
            print("  rating removed." if r is None else f"  rated {'up' if r['score'] > 0 else 'down'}"
                                                         f"{': ' + r['note'] if r.get('note') else ''}.")
        # ---------------------------------------------------- notes
        elif cmd == "/notes":
            notes = sess.notes()
            for n in notes:
                print(f"  {n['number']}. {n['text']}{'  (from settings)' if n['origin'] == 'settings' else ''}")
            for n in sess.once_notes:
                print(f"  (next reply only) {n}")
            if not notes and not sess.once_notes:
                print("  (no notes)")
        elif cmd == "/note":
            if arg1 == "add":
                if not tail[3:].strip():
                    raise ValueError("use /note add TEXT")
                sess.add_user_note(tail[3:].strip())
                print("  note added (from the next reply).")
            elif arg1 == "edit":
                n, _, text = rest.partition(" ")
                sess.edit_note(_note_by_number(sess, n)["id"], text)
                print("  note changed.")
            elif arg1 in ("del", "delete", "remove"):
                sess.remove_note(_note_by_number(sess, rest.strip())["id"])
                print("  note removed.")
            else:
                print("  /note add TEXT, /note edit N TEXT, /note del N")
        # ---------------------------------------------------- settings
        elif cmd == "/settings":
            _show_settings(app, sess)
        elif cmd == "/length":
            if arg1:
                if arg1 not in LENGTHS + ("medium",):
                    raise ValueError("use /length short|normal")
                _set(sess, length=arg1)
            else:
                print(f"  reply length: {sess.length_profile}")
        elif cmd == "/depth":
            if arg1 not in DEPTHS:
                raise ValueError("use /depth " + "|".join(DEPTHS))
            _set(sess, depth=arg1)
        elif cmd == "/style":
            if arg1 not in WRITING_STYLES:
                raise ValueError("use /style " + "|".join(WRITING_STYLES) + " [your own text | -]")
            changes = {"writing_style": arg1}
            if rest == "-":
                changes["writing_style_text"] = ""
            elif rest:
                changes["writing_style_text"] = rest
            _set(sess, **changes)
        elif cmd == "/images":
            if arg1 not in ("on", "off"):
                raise ValueError("use /images on|off")
            _set(sess, speaker_images=arg1 == "on")
        elif cmd == "/avatar":
            if not arg1 or not rest:
                raise ValueError("use /avatar player|NAME IMAGE (or - for the default picture)")
            _avatar(app, sess, arg1, rest.strip())
        elif cmd == "/scenario":
            cur = sess.settings().get("scenario_id") or "default"
            print("  Starting scenarios (only used when a chat starts: --scenario ID with --story):")
            for sc in sess.story.starting_scenarios:
                mark = "*" if sc.get("id") == cur else " "
                print(f" {mark} {sc.get('id')}: {sc.get('name')}  {_first(sc.get('text'), 60)}")
        elif cmd == "/present":
            names = [x.strip() for x in tail.split(",") if x.strip()]
            if names:
                ids = [cid for cid, c in sess.chars.items() if c.short_name in names]
                unknown = [n for n in names if n not in {c.short_name for c in sess.chars.values()}]
                if unknown:
                    raise ValueError(f"no character called {', '.join(unknown)} in this story (use short names, "
                                     "separated by commas)")
                sess.set_present(ids)
            _present(sess)
        elif cmd == "/info":
            _info(sess)
        elif cmd == "/level":
            _level(sess)
        elif cmd == "/innocence":
            value = {"on": True, "off": False, "story": None}.get(arg1)
            if arg1 not in ("on", "off", "story"):
                raise ValueError("use /innocence on|off|story (story = use the story's own setting)")
            _set(sess, innocence=value)
            _level(sess)
        elif cmd == "/extras":
            _extras(sess)
        elif cmd == "/stats":
            print(json.dumps(sess.last_stats, indent=1, default=str))
        # ---------------------------------------------------- memory
        elif cmd == "/mem":
            sub = arg1 or "list"
            if sub == "list":
                for m in sess.memory_list():
                    kb = m["known_by"] if m["known_by"] == "everyone" else \
                        ", ".join(sess.chars[k].short_name for k in m["known_by"] if k in sess.chars) or "nobody"
                    print(f"  [{m['id']}] {'(pinned) ' if m['pinned'] else ''}{m['text']}  <known by {kb}; "
                          f"importance {m['importance']}>")
            elif sub == "add":
                if not tail[3:].strip():
                    raise ValueError("use /mem add TEXT")
                print("  added memory", sess.memory_add(tail[3:].strip()))
            elif sub == "edit":
                mid, text = rest.split(maxsplit=1)
                sess.memory_edit(_int(mid, "memory id"), text)
            elif sub in ("pin", "unpin"):
                sess.memory_pin(_int(rest, "memory id"), sub == "pin")
            elif sub == "del":
                sess.memory_delete(_int(rest, "memory id"))
            else:
                print("  /mem, /mem add TEXT, /mem edit ID TEXT, /mem pin ID, /mem unpin ID, /mem del ID")
        # ---------------------------------------------------- files
        elif cmd == "/backup":
            print("  backup:", app.maybe_backup(label="manual"))
        elif cmd == "/export":
            if not arg1:
                raise ValueError("use /export FILE")
            with open(tail, "w", encoding="utf-8") as f:
                json.dump(store.export_chat(sess.chat_id), f, ensure_ascii=False, indent=1)
            print("  exported.")
        elif cmd == "/import":
            if not arg1:
                raise ValueError("use /import FILE")
            with open(tail, encoding="utf-8") as f:
                print("  imported as chat", store.import_chat(json.load(f)))
        else:
            print("  unknown command (/help lists them)")
    except (ValueError, IndexError, KeyError, OSError) as e:
        print(f"  ({e})")
    return None


def _edit(sess, mid, text):
    def gen():
        sess.last_edit = None
        try:
            yield from sess.edit_message(mid, text)
        finally:
            r = sess.last_edit or {}
            if r.get("changed") and r.get("answered"):
                print("  edited.")
            elif r.get("changed"):
                print("  edited. It has no reply yet: /resume writes one.")
            else:
                print("  (The message was not changed.)")
    return gen()


if __name__ == "__main__":
    sys.exit(main())
