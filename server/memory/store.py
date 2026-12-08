"""ChatStore: everything Mimir saves about play (messages, branches, memories, state, relationships, summaries,
side notes, jobs, ratings, per-chat settings, the trash). All writes are transactions. Derived data counts only if its
source message is on the active branch (or has no source: made by hand).

Trash (Phase 4): deleting marks messages with deleted_at and trash_root instead of removing them. Deleted messages are
off every branch (path, children, siblings and leaf_of skip them), so what was derived from them stops counting at
once without being deleted. restore() puts them back; purge_trash() really deletes what has been in the trash for
30 days. Invariant: a message that is not deleted never has a deleted parent.
"""
import copy
import json
import re

from .db import now

EVERYONE = "everyone"
TRASH_DAYS = 30
SCORE_MIN, SCORE_MAX = -5, 5          # relationship scores (Phase 4 part B)

# ---------------------------------------------------------------- per-chat settings (STRUCTURE.md, chats.settings_json)
CHAT_SETTING_DEFAULTS = {
    "length": "normal",            # short | normal ('medium' is accepted and stored as normal)
    "depth": "normal",             # brief | normal | rich
    "writing_style": "default",    # default | novel | casual | dramatic | slow_burn
    "writing_style_text": "",      # my own words, at most 600 characters
    "speaker_images": True,
    "innocence": None,             # None = use the story's value. Stored only (content levels are Part B)
    "persona_id": None,
    "scenario_id": None,
    "avatars": {},                 # {"player": image_name | "", "<chr id>": image_name | ""}. Stored only
}
LENGTHS = ("short", "normal")
LENGTH_ALIASES = {"medium": "normal"}
DEPTHS = ("brief", "normal", "rich")
WRITING_STYLES = ("default", "novel", "casual", "dramatic", "slow_burn")
MAX_STYLE_TEXT = 600
_IMAGE_RE = re.compile(r"^img_[0-9a-f]{12}\.png$")
_CHR_RE = re.compile(r"^chr_[a-z0-9]{4,32}$")
_PLY_RE = re.compile(r"^ply_[a-z0-9]{4,32}$")
_SCEN_RE = re.compile(r"^[a-z0-9_]{1,32}$")


def check_setting(key, value):
    """Check one chat setting. Returns the value to store, or raises ValueError with a plain message."""
    if key == "length":
        v = LENGTH_ALIASES.get(value, value)
        if v not in LENGTHS:
            raise ValueError("length must be short or normal")
        return v
    if key == "depth":
        if value not in DEPTHS:
            raise ValueError("depth must be brief, normal or rich")
        return value
    if key == "writing_style":
        if value not in WRITING_STYLES:
            raise ValueError("writing style must be one of: " + ", ".join(WRITING_STYLES))
        return value
    if key == "writing_style_text":
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("your writing style text must be text")
        v = " ".join(value.split())           # one line: it becomes a single rule line in the prompt
        if len(v) > MAX_STYLE_TEXT:
            raise ValueError(f"your writing style text is too long (at most {MAX_STYLE_TEXT} characters)")
        return v
    if key == "speaker_images":
        if not isinstance(value, bool):
            raise ValueError("speaker images must be on or off (true or false)")
        return value
    if key == "innocence":
        if value is not None and not isinstance(value, bool):
            raise ValueError("innocence must be on, off, or empty to use the story's setting")
        return value
    if key == "persona_id":
        if value is not None and not (isinstance(value, str) and _PLY_RE.match(value)):
            raise ValueError("persona_id must be a persona id like ply_ab12, or empty")
        return value
    if key == "scenario_id":
        if value is not None and not (isinstance(value, str) and _SCEN_RE.match(value)):
            raise ValueError("scenario_id must be a starting scenario id like default, or empty")
        return value
    if key == "avatars":
        if not isinstance(value, dict):
            raise ValueError("avatars must say who uses which picture")
        out = {}
        for k, v in value.items():
            if k != "player" and not (isinstance(k, str) and _CHR_RE.match(k)):
                raise ValueError(f"avatars: {k!r} is not 'player' or a character id")
            if v is None:
                v = ""
            if not isinstance(v, str) or (v and not _IMAGE_RE.match(v)):
                raise ValueError(f"avatars: {v!r} is not a picture name like img_0123456789ab.png")
            out[k] = v
        return out
    raise ValueError(f"unknown chat setting {key!r}")


def check_settings(d, *, ignore_unknown=False):
    out = {}
    for k, v in (d or {}).items():
        if k not in CHAT_SETTING_DEFAULTS:
            if ignore_unknown:
                continue
            raise ValueError(f"unknown chat setting {k!r}")
        out[k] = check_setting(k, v)
    return out


def _row(r):
    return dict(r) if r is not None else None


class ChatStore:
    def __init__(self, db):
        self.db = db

    # ================================================================ chats
    def create_chat(self, story_id, player_id, title="", settings=None):
        """settings: the defaults for new chats (settings.json chat_defaults; the whole account settings dict also
        works, then only its chat_defaults are used). Unknown keys are ignored; bad values raise ValueError."""
        if isinstance(settings, dict) and isinstance(settings.get("chat_defaults"), dict):
            settings = settings["chat_defaults"]
        stored = check_settings(settings, ignore_unknown=True)
        with self.db.transaction() as c:
            cur = c.execute("INSERT INTO chats(story_id, player_id, title, created, updated, settings_json)"
                            " VALUES (?,?,?,?,?,?)", (story_id, player_id, title, now(), now(), json.dumps(stored)))
            return cur.lastrowid

    def chat(self, chat_id):
        return _row(self.db.one("SELECT * FROM chats WHERE id=?", (chat_id,)))

    def chats(self):
        return [dict(r) for r in self.db.query("SELECT * FROM chats ORDER BY updated DESC")]

    def rename_chat(self, chat_id, title):
        """Give a chat a new title (Phase 5, the phone API). The caller checks the text."""
        with self.db.transaction() as c:
            n = c.execute("UPDATE chats SET title=?, updated=? WHERE id=?", (title, now(), chat_id)).rowcount
        if not n:
            raise KeyError(f"chat {chat_id} does not exist")

    def delete_chat(self, chat_id):
        """Delete a chat and everything in it for good (Phase 5: there is no chat trash). Messages go newest first,
        so no delete cascades through a long chain (SQLite limits nested cascades to 1000); the rest goes with the
        chat via ON DELETE CASCADE. Returns how many messages were deleted."""
        with self.db.transaction() as c:
            if c.execute("SELECT 1 FROM chats WHERE id=?", (chat_id,)).fetchone() is None:
                raise KeyError(f"chat {chat_id} does not exist")
            ids = [r[0] for r in c.execute("SELECT id FROM messages WHERE chat_id=? ORDER BY id DESC", (chat_id,))]
            for i in ids:
                c.execute("DELETE FROM messages WHERE id=?", (i,))
            c.execute("DELETE FROM chats WHERE id=?", (chat_id,))
        return len(ids)

    def chat_settings(self, chat_id):
        """This chat's settings merged over the defaults (a bad stored value falls back to its default)."""
        r = self.db.one("SELECT settings_json FROM chats WHERE id=?", (chat_id,))
        if r is None:
            raise KeyError(f"chat {chat_id} does not exist")
        stored = _loads_dict(r[0])
        out = copy.deepcopy(CHAT_SETTING_DEFAULTS)
        for k, v in stored.items():
            if k in out:
                try:
                    out[k] = check_setting(k, v)
                except ValueError:
                    pass
        return out

    def set_chat_settings(self, chat_id, **changes):
        """Change some settings. Every change is checked first (all or nothing). Returns the merged settings."""
        clean = check_settings(changes)
        with self.db.transaction() as c:
            r = c.execute("SELECT settings_json FROM chats WHERE id=?", (chat_id,)).fetchone()
            if r is None:
                raise KeyError(f"chat {chat_id} does not exist")
            stored = _loads_dict(r[0])
            stored.update(clean)
            c.execute("UPDATE chats SET settings_json=?, updated=? WHERE id=?",
                      (json.dumps(stored, ensure_ascii=False), now(), chat_id))
        return self.chat_settings(chat_id)

    def set_active(self, chat_id, message_id):
        with self.db.transaction() as c:
            if message_id is not None:
                _check_owner(c, chat_id, message_id)
                if c.execute("SELECT deleted_at FROM messages WHERE id=?", (message_id,)).fetchone()[0] is not None:
                    raise ValueError(f"message {message_id} is in the trash")
            c.execute("UPDATE chats SET active_message_id=?, updated=? WHERE id=?", (message_id, now(), chat_id))

    def owns(self, chat_id, message_id):
        r = self.db.one("SELECT chat_id FROM messages WHERE id=?", (message_id,))
        return r is not None and r[0] == chat_id

    # ================================================================ messages
    def add_message(self, chat_id, parent_id, role, raw_text, *, prompt_text="", blocks=(), meta=None,
                    status="complete", client_message_id=None, model_version="", make_active=True):
        """Insert a message and (by default) make it the active leaf. If client_message_id was already used in this
        chat, the existing message is returned instead (safe retries from the phone)."""
        with self.db.transaction() as c:
            if parent_id is not None:
                _check_owner(c, chat_id, parent_id)
            if client_message_id:
                old = c.execute("SELECT id FROM messages WHERE chat_id=? AND client_message_id=?",
                                (chat_id, client_message_id)).fetchone()
                if old:
                    return old[0]
            if parent_id is not None and \
                    c.execute("SELECT deleted_at FROM messages WHERE id=?", (parent_id,)).fetchone()[0] is not None:
                raise ValueError(f"message {parent_id} is in the trash")
            cur = c.execute(
                "INSERT INTO messages(chat_id, parent_id, client_message_id, role, raw_text, prompt_text, blocks_json,"
                " meta_json, model_version, status, created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (chat_id, parent_id, client_message_id, role, raw_text, prompt_text, _blocks_json(blocks),
                 json.dumps(meta or {}, ensure_ascii=False), model_version, status, now()))
            mid = cur.lastrowid
            if make_active:
                c.execute("UPDATE chats SET active_message_id=?, updated=? WHERE id=?", (mid, now(), chat_id))
            return mid

    def update_message(self, message_id, *, raw_text=None, prompt_text=None, blocks=None, status=None, meta=None):
        sets, args = [], []
        for col, val in (("raw_text", raw_text), ("prompt_text", prompt_text), ("status", status)):
            if val is not None:
                sets.append(f"{col}=?")
                args.append(val)
        if blocks is not None:
            sets.append("blocks_json=?")
            args.append(_blocks_json(blocks))
        if meta is not None:
            sets.append("meta_json=?")
            args.append(json.dumps(meta, ensure_ascii=False))
        if not sets:
            return
        with self.db.transaction() as c:
            c.execute(f"UPDATE messages SET {', '.join(sets)} WHERE id=?", (*args, message_id))

    def message(self, message_id):
        r = self.db.one("SELECT * FROM messages WHERE id=?", (message_id,))
        return _msg(r)

    def path(self, chat_id, leaf_id=None):
        """Messages from the root to the leaf (default: the chat's active message), oldest first. A leaf in the
        trash has no path (it is on no branch)."""
        if leaf_id is None:
            ch = self.chat(chat_id)
            leaf_id = ch and ch["active_message_id"]
        if not leaf_id:
            return []
        rows = self.db.query(
            "WITH RECURSIVE p(id) AS (SELECT id FROM messages WHERE id=? AND deleted_at IS NULL UNION ALL "
            "SELECT m.parent_id FROM messages m JOIN p ON m.id=p.id WHERE m.parent_id IS NOT NULL) "
            "SELECT m.* FROM messages m JOIN p ON m.id=p.id WHERE m.deleted_at IS NULL", (leaf_id,))
        msgs = [_msg(r) for r in rows]
        msgs.sort(key=lambda m: m["id"])
        return msgs

    def active_ids(self, chat_id):
        return {m["id"] for m in self.path(chat_id)}

    def children(self, message_id):
        return [_msg(r) for r in self.db.query("SELECT * FROM messages WHERE parent_id=? AND deleted_at IS NULL "
                                                 "ORDER BY id", (message_id,))]

    def siblings(self, message_id):
        m = self.message(message_id)
        if m is None or m["deleted_at"] is not None:
            return []
        if m["parent_id"] is None:
            return [m]
        return self.children(m["parent_id"])

    def leaf_of(self, message_id):
        """The newest leaf below a message (used when switching to another branch)."""
        cur = message_id
        while True:
            kids = self.children(cur)
            if not kids:
                return cur
            cur = kids[-1]["id"]

    def edit_in_place(self, message_id, raw_text, prompt_text, blocks=None):
        """Edit an older message: keep the old text in message_versions, change it in place, and delete data derived
        from it (the caller re-extracts it, re-reads the side notes in a player message's new text and rebuilds
        affected summaries). Pinned memories are mine and stay."""
        with self.db.transaction() as c:
            old = c.execute("SELECT raw_text, chat_id, role FROM messages WHERE id=?", (message_id,)).fetchone()
            c.execute("INSERT INTO message_versions(message_id, old_text, replaced_at) VALUES (?,?,?)",
                      (message_id, old["raw_text"], now()))
            c.execute("UPDATE messages SET raw_text=?, prompt_text=? WHERE id=?", (raw_text, prompt_text, message_id))
            if blocks is not None:
                c.execute("UPDATE messages SET blocks_json=? WHERE id=?", (_blocks_json(blocks), message_id))
            # Memories come from a whole exchange and are stored on the reply, so the replies that followed this
            # message lose their extracted data too (the caller re-extracts them). Only extracted data goes:
            # pinned memories and what the engine or I recorded on a message (one-time notes, a /present choice)
            # stay, and the next player message's own data is never touched.
            if old["role"] == "model":
                ids = [message_id]
            else:
                ids = [r[0] for r in c.execute("SELECT id FROM messages WHERE parent_id=? AND role='model'",
                                               (message_id,)).fetchall()]
            if ids:
                q = ",".join("?" * len(ids))
                mem_ids = [r[0] for r in c.execute(f"SELECT id FROM memories WHERE source_message_id IN ({q}) "
                                                   "AND pinned=0", ids)]
                _relink(c, mem_ids)
                c.execute(f"DELETE FROM memories WHERE source_message_id IN ({q}) AND pinned=0", ids)
                c.execute(f"DELETE FROM relationships WHERE source_message_id IN ({q})", ids)
                c.execute(f"DELETE FROM state_changes WHERE source_message_id IN ({q}) AND key<>'once_notes'", ids)
            if old["role"] == "user":
                # side notes: only the ones this message's own text added or removed (the caller re-reads the new
                # text). Notes that a later side-note-only message recorded on this message are not in its text
                # and stay.
                foreign_added, foreign_removed = _foreign_note_links(c, old["chat_id"], message_id)
                for (nid,) in c.execute("SELECT id FROM side_notes WHERE source_message_id=? AND origin='message'",
                                        (message_id,)).fetchall():
                    if nid not in foreign_added:
                        c.execute("DELETE FROM side_notes WHERE id=?", (nid,))
                for (rowid, nid) in c.execute("SELECT rowid, note_id FROM side_note_removals WHERE "
                                              "source_message_id=?", (message_id,)).fetchall():
                    if nid in foreign_removed:
                        foreign_removed.remove(nid)          # one recorded removal per side-note message
                    else:
                        c.execute("DELETE FROM side_note_removals WHERE rowid=?", (rowid,))
            # summaries that covered this message are now wrong: only those whose end point is AFTER it on the
            # same branch (its descendants), not summaries on other branches
            gone = _drop_summaries(c, _descendants(c, message_id))
        return gone

    def drop_summaries_from(self, message_id):
        """Delete the summaries whose end point is this message or after it (they covered text that changed).
        Returns their end points, so the caller can queue rebuilds for those on the active branch."""
        with self.db.transaction() as c:
            return _drop_summaries(c, _descendants(c, message_id))

    def save_version(self, message_id, old_text):
        with self.db.transaction() as c:
            c.execute("INSERT INTO message_versions(message_id, old_text, replaced_at) VALUES (?,?,?)",
                      (message_id, old_text, now()))

    def versions(self, message_id):
        return [dict(r) for r in self.db.query("SELECT * FROM message_versions WHERE message_id=? ORDER BY rowid",
                                               (message_id,))]

    def clear_derived(self, message_id):
        """Remove what extraction derived from this reply (before it is extracted again). Pinned memories are mine
        and stay; engine-owned state (one-time notes) stays."""
        with self.db.transaction() as c:
            ids = [r[0] for r in c.execute("SELECT id FROM memories WHERE source_message_id=? AND pinned=0",
                                           (message_id,))]
            _relink(c, ids)
            c.execute("DELETE FROM memories WHERE source_message_id=? AND pinned=0", (message_id,))
            c.execute("DELETE FROM relationships WHERE source_message_id=?", (message_id,))
            c.execute("DELETE FROM state_changes WHERE source_message_id=? AND key<>'once_notes'", (message_id,))

    def delete_subtree(self, message_id):
        """HARD delete of a message and everything below it (derived data goes with it via ON DELETE CASCADE). For
        internal use (an empty reply that was never shown, the trash being emptied); what the player deletes goes
        to the trash. The chat's active message moves to the parent."""
        m = self.message(message_id)
        with self.db.transaction() as c:
            ch = c.execute("SELECT active_message_id FROM chats WHERE id=?", (m["chat_id"],)).fetchone()
            _check_owner(c, m["chat_id"], message_id)
            ids = _descendants(c, message_id)
            q = ",".join("?" * len(ids))
            _relink(c, [r[0] for r in c.execute(f"SELECT id FROM memories WHERE source_message_id IN ({q})", ids)])
            # newest first, so no delete ever cascades through a long chain (SQLite limits nested cascades to 1000)
            for i in sorted(ids, reverse=True):
                c.execute("DELETE FROM messages WHERE id=?", (i,))
            if ch["active_message_id"] in ids:
                c.execute("UPDATE chats SET active_message_id=?, updated=? WHERE id=?",
                          (m["parent_id"], now(), m["chat_id"]))
        return ids

    # ================================================================ trash (soft delete)
    def _live_message(self, c, chat_id, message_id):
        _check_owner(c, chat_id, message_id)
        r = _msg(c.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone())
        if r["deleted_at"] is not None:
            raise ValueError(f"message {message_id} is in the trash")
        return r

    def _put_in_trash(self, c, chat_id, root, ids, info):
        t = now()
        q = ",".join("?" * len(ids))
        # side-note exchanges going to the trash take back what they did to the notes (restore() redoes it)
        undone = _undo_note_exchanges(c, ids)
        if undone:
            info["notes"] = undone
        c.execute(f"UPDATE messages SET deleted_at=?, trash_root=? WHERE id IN ({q})", (t, root, *ids))
        meta = _loads_dict(c.execute("SELECT meta_json FROM messages WHERE id=?", (root,)).fetchone()[0])
        meta["trash"] = info
        c.execute("UPDATE messages SET meta_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), root))
        c.execute("UPDATE chats SET updated=? WHERE id=?", (t, chat_id))

    def delete_after(self, chat_id, message_id):
        """"This and everything after": move a message and its whole subtree to the trash. If the active message
        was inside, the active message moves to the parent. Returns {"trash_root", "ids", "active", "summaries"}."""
        with self.db.transaction() as c:
            m = self._live_message(c, chat_id, message_id)
            ids = _live_descendants(c, message_id)
            active = c.execute("SELECT active_message_id FROM chats WHERE id=?", (chat_id,)).fetchone()[0]
            info = {"kind": "after"}
            new_active = active
            if active in ids:
                new_active = m["parent_id"]
                info.update(active=active, set_active=new_active)
            self._put_in_trash(c, chat_id, message_id, ids, info)
            if new_active != active:
                c.execute("UPDATE chats SET active_message_id=? WHERE id=?", (new_active, chat_id))
        return {"trash_root": message_id, "ids": ids, "active": new_active, "summaries": []}

    def delete_one(self, chat_id, message_id):
        """Delete one message (rules in STRUCTURE.md, trash):
        - the latest reply on the active branch: only that reply (and anything off-branch below it) goes to the
          trash. The player message stays: it is then an unfinished message that can be answered again.
        - any other story message: the whole exchange goes to the trash (a player message with the reply that
          answered it, or a reply with the player message it answered; other replies to that player message go
          with it). What came after the exchange is attached to the exchange's parent; the original parents are
          kept in the trashed message's meta so restore() can put them back exactly. Summaries ending after the
          exchange are deleted (they covered it); their end points come back under "summaries" for rebuilding.
        - a side-note exchange (saved off the story): that note and its answer.
        Returns {"trash_root", "ids", "active", "summaries"}."""
        path = self.path(chat_id)
        story = [x for x in path if x["role"] in ("user", "model")]
        with self.db.transaction() as c:
            m = self._live_message(c, chat_id, message_id)
        if m["role"] == "model" and story and story[-1]["id"] == message_id:
            return self.delete_after(chat_id, message_id)
        if m["role"] in ("note_user", "note_reply"):
            root = message_id
            if m["role"] == "note_reply" and m["parent_id"] is not None and \
                    self.message(m["parent_id"])["role"] == "note_user":
                root = m["parent_id"]
            return self.delete_after(chat_id, root)
        on_path = {x["id"] for x in path}
        if m["role"] == "user":
            u = m
        else:
            parent = self.message(m["parent_id"]) if m["parent_id"] is not None else None
            u = parent if parent is not None and parent["role"] == "user" else None
        if u is not None:
            # The exchange is the player message and EVERY version of its reply. What comes after it is what follows
            # the version on the active branch (deleting an older, off-branch version must not trash the story
            # that follows the current version); with no version on the branch, what follows the deleted one.
            kids = [k for k in self.children(u["id"]) if k["role"] == "model"]
            r = next((k for k in kids if k["id"] in on_path), None)
            if r is None:
                r = m if m["role"] == "model" else (kids[-1] if kids else None)
        else:
            r = m
        root = u["id"] if u is not None else r["id"]
        root_parent = (u or r)["parent_id"]
        with self.db.transaction() as c:
            spliced = [k[0] for k in c.execute("SELECT id FROM messages WHERE parent_id=? AND deleted_at IS NULL "
                                               "ORDER BY id", (r["id"],)).fetchall()] if r is not None else []
            keep = set()
            for k in spliced:
                keep.update(_live_descendants(c, k))
            ids = [i for i in _live_descendants(c, root) if i not in keep]
            active = c.execute("SELECT active_message_id FROM chats WHERE id=?", (chat_id,)).fetchone()[0]
            info = {"kind": "one", "spliced": {str(k): r["id"] for k in spliced}}
            new_active = active
            if active in ids:
                new_active = root_parent
                info.update(active=active, set_active=new_active)
            # side-note exchanges that stay (they come after the exchange) keep their notes: notes anchored on a
            # message that goes to the trash move to the last player message before the exchange
            moved = _reanchor_note_exchanges(c, sorted(keep), set(ids), _anchor_before(c, root_parent))
            if moved:
                info["reanchored"] = moved
            self._put_in_trash(c, chat_id, root, ids, info)
            for k in spliced:
                c.execute("UPDATE messages SET parent_id=? WHERE id=?", (root_parent, k))
            gone = _drop_summaries(c, sorted(keep))
            if new_active != active:
                c.execute("UPDATE chats SET active_message_id=? WHERE id=?", (new_active, chat_id))
        return {"trash_root": root, "ids": ids, "active": new_active, "summaries": gone}

    def trash(self, chat_id):
        """This chat's trash, newest deletion first. One row per deletion: trash_root, deleted_at, kind ('one' or
        'after'), role of the first message, count, preview (first 120 characters) and expires_at."""
        out = []
        for r in self.db.query("SELECT * FROM messages WHERE chat_id=? AND deleted_at IS NOT NULL AND id=trash_root "
                               "ORDER BY deleted_at DESC, id DESC", (chat_id,)):
            rows = self.db.query("SELECT raw_text FROM messages WHERE trash_root=? ORDER BY id", (r["id"],))
            text = " ".join(next((x[0] for x in rows if x[0].strip()), "").split())
            out.append({"trash_root": r["id"], "deleted_at": r["deleted_at"], "role": r["role"],
                        "kind": (_loads_dict(r["meta_json"]).get("trash") or {}).get("kind", "after"),
                        "count": len(rows), "preview": text[:120] + ("…" if len(text) > 120 else ""),
                        "expires_at": r["deleted_at"] + TRASH_DAYS * 86400})
        return out

    def restore(self, chat_id, trash_root):
        """Put a deletion back. Its messages return to their branches (attachments made by delete_one are undone)
        and their memories, state, relationships and summaries count again (they were never deleted). If the
        deletion's parent was deleted later, that deletion is restored first. The active message comes back if it
        was inside and I have not moved on since.
        Returns {"ids", "active", "summaries", "extract"}: summaries deleted because they no longer match (rebuild
        those on the active branch), and restored replies that were never extracted (queue extraction)."""
        with self.db.transaction() as c:
            _check_owner(c, chat_id, trash_root)
            r = c.execute("SELECT * FROM messages WHERE id=?", (trash_root,)).fetchone()
        if r["deleted_at"] is None or r["trash_root"] != trash_root:
            raise ValueError(f"message {trash_root} is not a deletion in the trash")
        result = {"ids": [], "active": None, "summaries": [], "extract": []}
        if r["parent_id"] is not None:
            p = self.message(r["parent_id"])
            if p["deleted_at"] is not None:
                sub = self.restore(chat_id, p["trash_root"])
                for k in ("ids", "summaries", "extract"):
                    result[k] += sub[k]
        with self.db.transaction() as c:
            meta = _loads_dict(c.execute("SELECT meta_json FROM messages WHERE id=?", (trash_root,)).fetchone()[0])
            info = meta.pop("trash", None) or {}
            ids = [x[0] for x in c.execute("SELECT id FROM messages WHERE trash_root=? ORDER BY id", (trash_root,))]
            c.execute("UPDATE messages SET deleted_at=NULL, trash_root=NULL WHERE trash_root=?", (trash_root,))
            c.execute("UPDATE messages SET meta_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), trash_root))
            moved = []
            for k, orig in (info.get("spliced") or {}).items():
                k = int(k)
                row = c.execute("SELECT parent_id FROM messages WHERE id=?", (k,)).fetchone()
                if row and c.execute("SELECT 1 FROM messages WHERE id=?", (orig,)).fetchone():
                    c.execute("UPDATE messages SET parent_id=? WHERE id=?", (orig, k))
                    moved.append(k)
                    # k may still be in the trash from a LATER delete_one, which attached what followed k to k's
                    # parent at that time: those messages follow k back, so the restored exchange is on their branch
                    moved += _follow_splices(c, k, row[0], orig)
            _redo_note_exchanges(c, info.get("notes"))
            for x in reversed(info.get("reanchored") or []):
                _move_anchor(c, x["msg"], x["to"], x["from"])
            # summaries after the exchange may have been rebuilt without it: they are wrong again now
            after = set()
            for k in moved:
                after.update(_live_descendants(c, k))
            result["summaries"] += _drop_summaries(c, sorted(after))
            active = c.execute("SELECT active_message_id FROM chats WHERE id=?", (chat_id,)).fetchone()[0]
            if info.get("active") and active == info.get("set_active"):
                active = info["active"]
                c.execute("UPDATE chats SET active_message_id=?, updated=? WHERE id=?", (active, now(), chat_id))
            result["active"] = active
            for i in ids:                    # replies that were never extracted (deleted before their job ran)
                m = c.execute("SELECT role, status, meta_json FROM messages WHERE id=?", (i,)).fetchone()
                if m["role"] == "model" and m["status"] == "complete" and \
                        not _loads_dict(m["meta_json"]).get("opening") and \
                        not c.execute("SELECT 1 FROM state_changes WHERE source_message_id=? AND key='present'",
                                      (i,)).fetchone():
                    result["extract"].append(i)
        result["ids"] += ids
        return result

    def purge_trash(self, older_than_days=TRASH_DAYS, now=None, chat_id=None):
        """Really delete what has been in the trash longer than older_than_days, with everything derived from it
        (supersede chains are re-linked first). now: the current time (for tests). Returns how many messages
        were deleted."""
        t = now if now is not None else _now()
        cutoff = t - older_than_days * 86400
        with self.db.transaction() as c:
            sql = "SELECT id FROM messages WHERE deleted_at IS NOT NULL AND id=trash_root AND deleted_at<?"
            args = [cutoff]
            if chat_id is not None:
                sql += " AND chat_id=?"
                args.append(chat_id)
            roots = [r[0] for r in c.execute(sql, args)]
            if not roots:
                return 0
            ids = set()
            for root in roots:
                ids.update(x[0] for x in c.execute("SELECT id FROM messages WHERE trash_root=?", (root,)))
                # a later deletion below it would be cascaded with it: include it (everything below a deleted
                # message is deleted, so this walk never reaches a live message)
                ids.update(x[0] for x in c.execute(
                    "WITH RECURSIVE d(id) AS (SELECT ? UNION ALL SELECT m.id FROM messages m JOIN d ON m.parent_id=d.id)"
                    " SELECT d.id FROM d JOIN messages m ON m.id=d.id WHERE m.deleted_at IS NOT NULL", (root,)))
            ids = sorted(ids)
            q = ",".join("?" * len(ids))
            _relink(c, [r[0] for r in c.execute(f"SELECT id FROM memories WHERE source_message_id IN ({q})", ids)])
            # notes added by side-note exchanges that are now really deleted (they were switched off in the trash)
            for i in ids:
                links = _note_links(c, i)
                if links and links.get("added"):
                    qa = ",".join("?" * len(links["added"]))
                    c.execute(f"DELETE FROM side_notes WHERE id IN ({qa}) AND origin='message' AND active=0",
                              links["added"])
            for i in reversed(ids):          # newest first: no long cascades
                c.execute("DELETE FROM messages WHERE id=?", (i,))
        return len(ids)

    # ================================================================ memories
    def add_memory(self, chat_id, text, *, source_message_id=None, known_by=EVERYONE, importance=3, pinned=False,
                   supersedes_id=None):
        with self.db.transaction() as c:
            cur = c.execute("INSERT INTO memories(chat_id, source_message_id, text, known_by, importance, pinned,"
                            " supersedes_id, created) VALUES (?,?,?,?,?,?,?,?)",
                            (chat_id, source_message_id, text, json.dumps(known_by), int(importance), int(pinned),
                             supersedes_id, now()))
            return cur.lastrowid

    def edit_memory(self, memory_id, text=None, importance=None, known_by=None):
        sets, args = [], []
        if text is not None:
            sets.append("text=?")
            args.append(text)
        if importance is not None:
            sets.append("importance=?")
            args.append(int(importance))
        if known_by is not None:
            sets.append("known_by=?")
            args.append(json.dumps(known_by))
        if sets:
            with self.db.transaction() as c:
                c.execute(f"UPDATE memories SET {', '.join(sets)} WHERE id=?", (*args, memory_id))

    def pin_memory(self, memory_id, pinned=True):
        with self.db.transaction() as c:
            c.execute("UPDATE memories SET pinned=? WHERE id=?", (int(pinned), memory_id))

    def delete_memory(self, memory_id):
        with self.db.transaction() as c:
            _relink(c, [memory_id])
            c.execute("DELETE FROM memories WHERE id=?", (memory_id,))

    def memory(self, memory_id):
        return _mem(self.db.one("SELECT * FROM memories WHERE id=?", (memory_id,)))

    def memories(self, chat_id, active=None):
        """Current memories on the active branch: source on the active path (or hand-made), and not replaced by a
        newer memory that is itself on the active path."""
        active = self.active_ids(chat_id) if active is None else active
        rows = [_mem(r) for r in self.db.query("SELECT * FROM memories WHERE chat_id=? ORDER BY id", (chat_id,))]
        live = [m for m in rows if m["source_message_id"] is None or m["source_message_id"] in active]
        # A live memory hides the whole chain it replaced, also through links that are off this branch or in the
        # trash (A <- B <- C with B deleted: C still hides A).
        prev = {m["id"]: m["supersedes_id"] for m in rows}
        replaced = set()
        for m in live:
            i = m["supersedes_id"]
            while i and i not in replaced:
                replaced.add(i)
                i = prev.get(i)
        return [m for m in live if m["id"] not in replaced]

    def search_memories(self, chat_id, query, limit=50, only_ids=None):
        """Full-text candidates with bm25 relevance (lower = better in SQLite; we return positive scores).
        only_ids: restrict to these memory ids BEFORE the limit (live memories on the active branch)."""
        q = _fts_query(query)
        if not q:
            return []
        extra, args = "", [q, chat_id]
        if only_ids is not None:
            extra = " AND m.id IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(sorted(only_ids)))
        rows = self.db.query(
            "SELECT m.*, bm25(memories_fts) AS rank FROM memories_fts JOIN memories m ON m.id=memories_fts.rowid "
            "WHERE memories_fts MATCH ? AND m.chat_id=?" + extra + " ORDER BY rank LIMIT ?", (*args, limit))
        out = []
        for r in rows:
            m = _mem(r)
            m["relevance"] = -r["rank"]
            out.append(m)
        return out

    # ================================================================ state, relationships, side notes
    def add_state(self, chat_id, key, value, source_message_id=None):
        with self.db.transaction() as c:
            c.execute("INSERT INTO state_changes(chat_id, source_message_id, key, value) VALUES (?,?,?,?)",
                      (chat_id, source_message_id, key, json.dumps(value, ensure_ascii=False)))

    def state(self, chat_id, active=None):
        """Latest value of every state key on the active branch."""
        active = self.active_ids(chat_id) if active is None else active
        out = {}
        for r in self.db.query("SELECT * FROM state_changes WHERE chat_id=? ORDER BY id", (chat_id,)):
            if r["source_message_id"] is None or r["source_message_id"] in active:
                out[r["key"]] = json.loads(r["value"])
        return out

    def add_relationship(self, chat_id, from_id, to_id, mood="", label="", reason="", source_message_id=None,
                         score=0, score_change=None):
        """score_change None: the row sets the score to `score` (a hand-made row). An int: the row moves the score by
        that much (what extraction writes); `score` then only records the value it had when it was written."""
        score = max(SCORE_MIN, min(SCORE_MAX, int(score)))
        with self.db.transaction() as c:
            c.execute("INSERT INTO relationships(chat_id, source_message_id, from_id, to_id, mood, label, reason, score,"
                      " score_change) VALUES (?,?,?,?,?,?,?,?,?)",
                      (chat_id, source_message_id, from_id, to_id, mood, label, reason, score,
                       None if score_change is None else int(score_change)))

    def relationships(self, chat_id, active=None):
        """Latest relationship per (from, to) pair on the active branch. The score is replayed along the branch:
        a row with score_change moves the score (kept within -5..+5), a row without one sets it. So a deleted,
        edited or inactive exchange in the middle of the chat no longer counts toward later scores."""
        active = self.active_ids(chat_id) if active is None else active
        out, score, label = {}, {}, {}
        for r in self.db.query("SELECT * FROM relationships WHERE chat_id=? ORDER BY id", (chat_id,)):
            if r["source_message_id"] is None or r["source_message_id"] in active:
                pair = (r["from_id"], r["to_id"])
                d = dict(r)
                if d.get("score_change") is None:
                    score[pair] = max(SCORE_MIN, min(SCORE_MAX, int(d["score"] or 0)))
                    label[pair] = d["label"]           # a row set by hand sets the label too
                else:
                    score[pair] = max(SCORE_MIN, min(SCORE_MAX, score.get(pair, 0) + int(d["score_change"])))
                    if d["label"]:                     # an extracted row stores only the label it sets ('' = keep)
                        label[pair] = d["label"]
                d["score"] = score[pair]
                d["label"] = label.get(pair, "")
                out[pair] = d
        return list(out.values())

    def add_side_note(self, chat_id, text, source_message_id=None, origin="message"):
        """origin: 'message' (a () side note; its source is the message that carried it) or 'settings' (a user note
        added from the settings: no source, so it applies on every branch)."""
        if origin not in ("message", "settings"):
            raise ValueError("origin must be 'message' or 'settings'")
        with self.db.transaction() as c:
            return c.execute("INSERT INTO side_notes(chat_id, source_message_id, text, active, origin)"
                             " VALUES (?,?,?,1,?)", (chat_id, source_message_id, text, origin)).lastrowid

    def side_note(self, note_id):
        return _row(self.db.one("SELECT * FROM side_notes WHERE id=?", (note_id,)))

    def side_notes(self, chat_id, active=None):
        """Side notes added on the active branch (or from the settings) and not removed on it."""
        active = self.active_ids(chat_id) if active is None else active
        removed = {r["note_id"] for r in self.db.query(
            "SELECT r.note_id, r.source_message_id FROM side_note_removals r JOIN side_notes n ON n.id=r.note_id "
            "WHERE n.chat_id=?", (chat_id,)) if r["source_message_id"] is None or r["source_message_id"] in active}
        return [dict(r) for r in self.db.query("SELECT * FROM side_notes WHERE chat_id=? AND active=1 ORDER BY id",
                                               (chat_id,))
                if (r["source_message_id"] is None or r["source_message_id"] in active) and r["id"] not in removed]

    def deactivate_side_note(self, note_id, source_message_id=None):
        """Remove a side note on this branch (from source_message_id on). Other branches keep it."""
        with self.db.transaction() as c:
            c.execute("INSERT INTO side_note_removals(note_id, source_message_id) VALUES (?,?)",
                      (note_id, source_message_id))

    def edit_side_note(self, note_id, text):
        with self.db.transaction() as c:
            c.execute("UPDATE side_notes SET text=? WHERE id=?", (text, note_id))

    def set_side_note_active(self, note_id, active):
        """Turn a note on or off on every branch (used for notes from the settings)."""
        with self.db.transaction() as c:
            c.execute("UPDATE side_notes SET active=? WHERE id=?", (int(bool(active)), note_id))

    # ================================================================ summaries
    def add_summary(self, chat_id, up_to_message_id, text):
        with self.db.transaction() as c:
            return c.execute("INSERT INTO summaries(chat_id, up_to_message_id, text) VALUES (?,?,?)",
                             (chat_id, up_to_message_id, text)).lastrowid

    def summary_for(self, chat_id, active=None):
        """The newest summary whose end point is on the active branch."""
        active = self.active_ids(chat_id) if active is None else active
        rows = self.db.query("SELECT * FROM summaries WHERE chat_id=? ORDER BY up_to_message_id DESC, id DESC",
                             (chat_id,))
        for r in rows:
            if r["up_to_message_id"] in active:
                return dict(r)
        return None

    # ================================================================ ratings
    def set_rating(self, message_id, score, note=""):
        """score +1 or -1 (thumbs up or down) with an optional note; 0 removes the rating."""
        if score not in (1, -1, 0):
            raise ValueError("a rating is +1 (thumbs up), -1 (thumbs down) or 0 (remove)")
        with self.db.transaction() as c:
            if score == 0:
                c.execute("DELETE FROM ratings WHERE message_id=?", (message_id,))
            else:
                c.execute("INSERT INTO ratings(message_id, score, note) VALUES (?,?,?) ON CONFLICT(message_id) "
                          "DO UPDATE SET score=excluded.score, note=excluded.note", (message_id, int(score), note))

    def rating(self, message_id):
        return _row(self.db.one("SELECT * FROM ratings WHERE message_id=?", (message_id,)))

    # ================================================================ jobs
    def add_job(self, chat_id, type_, message_id=None):
        """Queue a job. A PENDING duplicate is reused; a RUNNING one is not (its input may have changed since it
        started, e.g. the message was edited), so a fresh job is queued."""
        with self.db.transaction() as c:
            old = c.execute("SELECT id FROM jobs WHERE chat_id=? AND type=? AND message_id IS ? AND status='pending'",
                            (chat_id, type_, message_id)).fetchone()
            if old:
                return old[0]
            return c.execute("INSERT INTO jobs(chat_id, message_id, type, status, created) VALUES (?,?,?,?,?)",
                             (chat_id, message_id, type_, "pending", now())).lastrowid

    def next_job(self):
        """Claim the oldest pending job (marks it running)."""
        with self.db.transaction() as c:
            r = c.execute("SELECT * FROM jobs WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
            if not r:
                return None
            c.execute("UPDATE jobs SET status='running', attempts=attempts+1 WHERE id=?", (r["id"],))
            return dict(r)

    def finish_job(self, job_id, status="done", error=""):
        with self.db.transaction() as c:
            c.execute("UPDATE jobs SET status=?, error=? WHERE id=?", (status, error, job_id))

    def requeue_job(self, job_id, count_attempt=False):
        with self.db.transaction() as c:
            c.execute("UPDATE jobs SET status='pending'" + ("" if count_attempt else ", attempts=attempts-1") +
                      " WHERE id=?", (job_id,))

    def recover_jobs(self):
        """After a crash: jobs left 'running' go back to 'pending'."""
        with self.db.transaction() as c:
            return c.execute("UPDATE jobs SET status='pending' WHERE status='running'").rowcount

    def jobs(self, chat_id=None, status=None):
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
        if chat_id is not None:
            sql += " AND chat_id=?"
            args.append(chat_id)
        if status:
            sql += " AND status=?"
            args.append(status)
        return [dict(r) for r in self.db.query(sql + " ORDER BY id", args)]

    # ================================================================ export / import
    EXPORT_VERSION = 2
    TABLES = ("messages", "message_versions", "memories", "state_changes", "relationships", "summaries",
              "side_notes", "side_note_removals", "ratings")

    def export_chat(self, chat_id):
        """The whole chat (schema 2): all branches and the trash, versions, ratings, derived data, side notes with
        their removals, and the chat settings."""
        ch = self.chat(chat_id)
        out = {"schema_version": self.EXPORT_VERSION, "kind": "mimir_chat", "chat": ch}
        msg_ids = [r[0] for r in self.db.query("SELECT id FROM messages WHERE chat_id=?", (chat_id,))]
        out["messages"] = [dict(r) for r in self.db.query("SELECT * FROM messages WHERE chat_id=? ORDER BY id",
                                                           (chat_id,))]
        q = ",".join("?" * len(msg_ids)) or "NULL"
        out["message_versions"] = [dict(r) for r in self.db.query(
            f"SELECT * FROM message_versions WHERE message_id IN ({q}) ORDER BY rowid", msg_ids)]
        out["ratings"] = [dict(r) for r in self.db.query(f"SELECT * FROM ratings WHERE message_id IN ({q})", msg_ids)]
        for t in ("memories", "state_changes", "relationships", "summaries", "side_notes"):
            out[t] = [dict(r) for r in self.db.query(f"SELECT * FROM {t} WHERE chat_id=? ORDER BY id", (chat_id,))]
        out["side_note_removals"] = [dict(r) for r in self.db.query(
            "SELECT r.* FROM side_note_removals r JOIN side_notes n ON n.id=r.note_id WHERE n.chat_id=? "
            "ORDER BY r.rowid", (chat_id,))]
        return out

    def import_chat(self, data):
        """Import an exported chat (schema 1 or 2) as a NEW chat. All ids are remapped; nothing in other chats is
        touched."""
        if data.get("kind") != "mimir_chat" or data.get("schema_version") not in (1, 2):
            raise ValueError("not a Mimir chat export (or an unsupported version)")
        ch = data["chat"]
        try:
            settings = check_settings(_loads_dict(ch.get("settings_json")), ignore_unknown=True)
        except ValueError:
            settings = {}
        with self.db.transaction() as c:
            new_chat = c.execute("INSERT INTO chats(story_id, player_id, title, created, updated, settings_json)"
                                 " VALUES (?,?,?,?,?,?)", (ch["story_id"], ch["player_id"], ch["title"], now(), now(),
                                                           json.dumps(settings))).lastrowid
            mmap = {}
            msgs = sorted(data["messages"], key=lambda m: m["id"])
            for m in msgs:
                mmap[m["id"]] = c.execute(
                    "INSERT INTO messages(chat_id, parent_id, client_message_id, role, raw_text, prompt_text,"
                    " blocks_json, meta_json, model_version, status, created, deleted_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (new_chat, mmap.get(m["parent_id"]), m["client_message_id"], m["role"], m["raw_text"],
                     m["prompt_text"], m["blocks_json"], m["meta_json"], m["model_version"], m["status"],
                     m["created"], m.get("deleted_at"))).lastrowid
            for m in msgs:                  # trash links and restore information hold message ids too
                if m.get("trash_root") is not None:
                    c.execute("UPDATE messages SET trash_root=? WHERE id=?",
                              (mmap.get(m["trash_root"]), mmap[m["id"]]))
                meta = _loads_dict(m["meta_json"])
                tr = meta.get("trash")
                if isinstance(tr, dict):
                    tr["spliced"] = {str(mmap[int(k)]): mmap.get(v) for k, v in (tr.get("spliced") or {}).items()
                                     if int(k) in mmap}
                    for k in ("active", "set_active"):
                        if tr.get(k) is not None:
                            tr[k] = mmap.get(tr[k])
                    c.execute("UPDATE messages SET meta_json=? WHERE id=?",
                              (json.dumps(meta, ensure_ascii=False), mmap[m["id"]]))
            for v in data["message_versions"]:
                c.execute("INSERT INTO message_versions VALUES (?,?,?)", (mmap[v["message_id"]], v["old_text"],
                                                                          v["replaced_at"]))
            for r in data["ratings"]:
                c.execute("INSERT INTO ratings VALUES (?,?,?)", (mmap[r["message_id"]], r["score"], r["note"]))
            memmap = {}
            for m in sorted(data["memories"], key=lambda m: m["id"]):
                memmap[m["id"]] = c.execute(
                    "INSERT INTO memories(chat_id, source_message_id, text, known_by, importance, pinned,"
                    " supersedes_id, created) VALUES (?,?,?,?,?,?,?,?)",
                    (new_chat, mmap.get(m["source_message_id"]), m["text"], m["known_by"], m["importance"],
                     m["pinned"], memmap.get(m["supersedes_id"]), m["created"])).lastrowid
            for s in data["state_changes"]:
                c.execute("INSERT INTO state_changes(chat_id, source_message_id, key, value) VALUES (?,?,?,?)",
                          (new_chat, mmap.get(s["source_message_id"]), s["key"], s["value"]))
            for r in data["relationships"]:
                ch_ = r.get("score_change")
                c.execute("INSERT INTO relationships(chat_id, source_message_id, from_id, to_id, mood, label, reason,"
                          " score, score_change) VALUES (?,?,?,?,?,?,?,?,?)",
                          (new_chat, mmap.get(r["source_message_id"]), r["from_id"], r["to_id"], r["mood"],
                           r["label"], r["reason"], max(SCORE_MIN, min(SCORE_MAX, int(r.get("score") or 0))),
                           max(-3, min(3, ch_)) if isinstance(ch_, int) and not isinstance(ch_, bool) else None))
            for s in data["summaries"]:
                c.execute("INSERT INTO summaries(chat_id, up_to_message_id, text) VALUES (?,?,?)",
                          (new_chat, mmap[s["up_to_message_id"]], s["text"]))
            nmap = {}
            for s in data["side_notes"]:
                origin = s.get("origin") if s.get("origin") in ("message", "settings") else "message"
                nmap[s["id"]] = c.execute(
                    "INSERT INTO side_notes(chat_id, source_message_id, text, active, origin) VALUES (?,?,?,?,?)",
                    (new_chat, mmap.get(s["source_message_id"]), s["text"], s["active"], origin)).lastrowid
            for r in data.get("side_note_removals", []):
                if r["note_id"] in nmap:
                    c.execute("INSERT INTO side_note_removals(note_id, source_message_id) VALUES (?,?)",
                              (nmap[r["note_id"]], mmap.get(r["source_message_id"])))
            for m in msgs:                  # side-note links in meta hold message and note ids too
                new_id = mmap[m["id"]]
                meta = _loads_dict(c.execute("SELECT meta_json FROM messages WHERE id=?", (new_id,)).fetchone()[0])
                if _remap_note_meta(meta, mmap, nmap):
                    c.execute("UPDATE messages SET meta_json=? WHERE id=?",
                              (json.dumps(meta, ensure_ascii=False), new_id))
            c.execute("UPDATE chats SET active_message_id=? WHERE id=?", (mmap.get(ch["active_message_id"]), new_chat))
            # replies whose extraction had not run yet when the chat was exported (no 'present' row is the sign of
            # a reply that was never extracted, as in restore()): queue it in the new chat
            for (mid,) in c.execute(
                    "SELECT m.id FROM messages m WHERE m.chat_id=? AND m.role='model' AND m.status='complete' AND "
                    "m.deleted_at IS NULL AND NOT EXISTS (SELECT 1 FROM state_changes s WHERE "
                    "s.source_message_id=m.id AND s.key='present') ORDER BY m.id", (new_chat,)).fetchall():
                meta = _loads_dict(c.execute("SELECT meta_json FROM messages WHERE id=?", (mid,)).fetchone()[0])
                if not meta.get("opening"):
                    c.execute("INSERT INTO jobs(chat_id, message_id, type, status, created) VALUES (?,?,?,?,?)",
                              (new_chat, mid, "extract", "pending", now()))
        return new_chat


def _check_owner(c, chat_id, message_id):
    r = c.execute("SELECT chat_id FROM messages WHERE id=?", (message_id,)).fetchone()
    if r is None or r[0] != chat_id:
        raise KeyError(f"message {message_id} is not in chat {chat_id}")   # chats never leak into each other


def _descendants(c, message_id):
    return [r[0] for r in c.execute(
        "WITH RECURSIVE d(id) AS (SELECT ? UNION ALL SELECT m.id FROM messages m JOIN d ON m.parent_id=d.id) "
        "SELECT id FROM d", (message_id,)).fetchall()]


def _live_descendants(c, message_id):
    """A message and everything below it that is not in the trash (an earlier deletion keeps its own trash_root)."""
    return [r[0] for r in c.execute(
        "WITH RECURSIVE d(id) AS (SELECT id FROM messages WHERE id=? AND deleted_at IS NULL UNION ALL "
        "SELECT m.id FROM messages m JOIN d ON m.parent_id=d.id WHERE m.deleted_at IS NULL) SELECT id FROM d",
        (message_id,)).fetchall()]


def _drop_summaries(c, message_ids):
    """Delete summaries that end at any of these messages; returns their end points."""
    message_ids = list(message_ids)
    if not message_ids:
        return []
    q = ",".join("?" * len(message_ids))
    gone = [r[0] for r in c.execute(f"SELECT up_to_message_id FROM summaries WHERE up_to_message_id IN ({q})",
                                    message_ids)]
    c.execute(f"DELETE FROM summaries WHERE up_to_message_id IN ({q})", message_ids)
    return gone


def _follow_splices(c, k, old_parent, new_parent):
    """k (in the trash) was moved from old_parent to new_parent. If k is the root of a delete_one, the messages that
    deletion attached to k's parent at the time (old_parent) move to new_parent too, so they stay below k's
    place. Repeats for nested deletions. Returns the moved message ids."""
    r = c.execute("SELECT deleted_at, trash_root, meta_json FROM messages WHERE id=?", (k,)).fetchone()
    if r is None or r["deleted_at"] is None or r["trash_root"] != k:
        return []
    info = _loads_dict(r["meta_json"]).get("trash") or {}
    if info.get("kind") != "one":
        return []
    out = []
    for child in (info.get("spliced") or {}):
        child = int(child)
        p = c.execute("SELECT parent_id FROM messages WHERE id=?", (child,)).fetchone()
        if p is not None and p[0] == old_parent and old_parent != new_parent:
            c.execute("UPDATE messages SET parent_id=? WHERE id=?", (new_parent, child))
            out.append(child)
            out += _follow_splices(c, child, old_parent, new_parent)
    return out


# ---------------------------------------------------------------- side-note exchanges
# A side-note-only message is saved as a note_user / note_reply pair off the story branch. The notes it adds or
# removes are recorded on the last player message on the branch (the "anchor"), so they follow that branch. The
# note_user message's meta_json["notes"] = {"anchor", "added": [note ids], "removed": [note ids], "off": [settings
# note ids it switched off]} links them, so deleting the exchange takes them back and editing the anchor keeps them.
def _remap_note_meta(meta, mmap, nmap):
    """Import: map the message and note ids inside side-note links (and the trash's record of them). Returns True if
    anything was there to map."""
    changed = False
    n = meta.get("notes")
    if isinstance(n, dict):
        n["anchor"] = mmap.get(n.get("anchor"))
        for k in ("added", "removed", "off"):
            n[k] = [nmap[x] for x in n.get(k) or [] if x in nmap]
        changed = True
    ui = meta.get("notes_ui")
    if isinstance(ui, dict):
        ui["removed"] = [nmap[x] for x in ui.get("removed") or [] if x in nmap]
        changed = True
    tr = meta.get("trash")
    if isinstance(tr, dict):
        done = tr.get("notes")
        if isinstance(done, dict):
            for k in ("deactivated", "reactivated"):
                done[k] = [nmap[x] for x in done.get(k) or [] if x in nmap]
            done["removals"] = [[nmap[a], mmap.get(b)] for a, b in done.get("removals") or [] if a in nmap]
            changed = True
        if isinstance(tr.get("reanchored"), list):
            tr["reanchored"] = [{"msg": mmap[x["msg"]], "from": mmap.get(x["from"]), "to": mmap.get(x["to"])}
                                for x in tr["reanchored"] if x.get("msg") in mmap]
            changed = True
    return changed


def _note_links(c, message_id):
    r = c.execute("SELECT role, meta_json FROM messages WHERE id=?", (message_id,)).fetchone()
    if r is None or r["role"] != "note_user":
        return None
    n = _loads_dict(r["meta_json"]).get("notes")
    return n if isinstance(n, dict) else None


def _set_note_links(c, message_id, links):
    meta = _loads_dict(c.execute("SELECT meta_json FROM messages WHERE id=?", (message_id,)).fetchone()[0])
    meta["notes"] = links
    c.execute("UPDATE messages SET meta_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), message_id))


def _foreign_note_links(c, chat_id, anchor):
    """Note changes recorded on `anchor` that did not come from its own text: by side-note-only exchanges and by
    removing a note from the notes list (meta_json["notes_ui"]["removed"]). Returns (added ids, removed ids)."""
    added, removed = set(), []
    for (meta,) in c.execute("SELECT meta_json FROM messages WHERE chat_id=? AND role='note_user'", (chat_id,)):
        n = _loads_dict(meta).get("notes")
        if isinstance(n, dict) and n.get("anchor") == anchor:
            added.update(n.get("added") or [])
            removed += list(n.get("removed") or [])
    r = c.execute("SELECT meta_json FROM messages WHERE id=?", (anchor,)).fetchone()
    ui = _loads_dict(r[0]).get("notes_ui") if r else None
    if isinstance(ui, dict):
        removed += list(ui.get("removed") or [])
    return added, removed


def _undo_note_exchanges(c, ids):
    """Side-note exchanges among `ids` are going to the trash: switch off the notes they added, drop the removals they
    recorded and switch back on the settings notes they switched off. Returns what was done (for restore)."""
    done = {"deactivated": [], "removals": [], "reactivated": []}
    for i in ids:
        n = _note_links(c, i)
        if not n:
            continue
        for nid in n.get("added") or []:
            if c.execute("UPDATE side_notes SET active=0 WHERE id=? AND origin='message' AND active=1",
                         (nid,)).rowcount:
                done["deactivated"].append(nid)
        for nid in n.get("removed") or []:
            if c.execute("DELETE FROM side_note_removals WHERE rowid=(SELECT rowid FROM side_note_removals WHERE "
                         "note_id=? AND source_message_id IS ? LIMIT 1)", (nid, n.get("anchor"))).rowcount:
                done["removals"].append([nid, n.get("anchor")])
        for nid in n.get("off") or []:
            if c.execute("UPDATE side_notes SET active=1 WHERE id=? AND origin='settings' AND active=0",
                         (nid,)).rowcount:
                done["reactivated"].append(nid)
    return done if any(done.values()) else None


def _redo_note_exchanges(c, done):
    if not done:
        return
    for nid in done.get("deactivated") or []:
        c.execute("UPDATE side_notes SET active=1 WHERE id=?", (nid,))
    for nid, anchor in done.get("removals") or []:
        if c.execute("SELECT 1 FROM side_notes WHERE id=?", (nid,)).fetchone():
            c.execute("INSERT INTO side_note_removals(note_id, source_message_id) VALUES (?,?)", (nid, anchor))
    for nid in done.get("reactivated") or []:
        c.execute("UPDATE side_notes SET active=0 WHERE id=?", (nid,))


def _anchor_before(c, message_id):
    """The last player message at or above message_id (where a note anchored before it moves to). Falls back to
    message_id itself (None at the start of the chat)."""
    cur = message_id
    while cur is not None:
        r = c.execute("SELECT role, parent_id FROM messages WHERE id=?", (cur,)).fetchone()
        if r is None:
            break
        if r["role"] == "user":
            return cur
        cur = r["parent_id"]
    return message_id


def _move_anchor(c, msg, frm, to):
    n = _note_links(c, msg)
    if not n:
        return
    for nid in n.get("added") or []:
        c.execute("UPDATE side_notes SET source_message_id=? WHERE id=? AND source_message_id IS ?", (to, nid, frm))
    for nid in n.get("removed") or []:
        c.execute("UPDATE side_note_removals SET source_message_id=? WHERE rowid=(SELECT rowid FROM side_note_removals"
                  " WHERE note_id=? AND source_message_id IS ? LIMIT 1)", (to, nid, frm))
    n["anchor"] = to
    _set_note_links(c, msg, n)


def _reanchor_note_exchanges(c, kept_ids, trashed, new_anchor):
    """Side-note exchanges that stay while the message their notes are anchored on goes to the trash: move the
    anchor. Returns [{"msg", "from", "to"}] for restore."""
    out = []
    for i in kept_ids:
        n = _note_links(c, i)
        if n and n.get("anchor") in trashed:
            _move_anchor(c, i, n["anchor"], new_anchor)
            out.append({"msg": i, "from": n["anchor"], "to": new_anchor})
    return out


def _relink(c, deleted_ids):
    """Before memories are deleted: anything that replaced a deleted memory now replaces what THAT one replaced,
    so an older fact never comes back when a middle link of the chain disappears (A <- B <- C, delete B: C <- A)."""
    deleted = set(deleted_ids)
    if not deleted:
        return
    prev = {}
    for i in deleted:
        r = c.execute("SELECT supersedes_id FROM memories WHERE id=?", (i,)).fetchone()
        prev[i] = r[0] if r else None

    def first_alive(i):
        seen = set()
        while i in deleted and i not in seen:
            seen.add(i)
            i = prev.get(i)
        return i

    for i in deleted:
        for (rid,) in c.execute("SELECT id FROM memories WHERE supersedes_id=?", (i,)).fetchall():
            if rid not in deleted:
                c.execute("UPDATE memories SET supersedes_id=? WHERE id=?", (first_alive(prev[i]), rid))


def _now():
    return now()


def _loads_dict(text):
    try:
        d = json.loads(text or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _blocks_json(blocks):
    return json.dumps([b if isinstance(b, dict) else b.to_dict() for b in blocks], ensure_ascii=False)


def _msg(r):
    if r is None:
        return None
    d = dict(r)
    d["blocks"] = json.loads(d.pop("blocks_json") or "[]")
    d["meta"] = json.loads(d.pop("meta_json") or "{}")
    return d


def _mem(r):
    if r is None:
        return None
    d = dict(r)
    d["known_by"] = json.loads(d["known_by"])
    d["pinned"] = bool(d["pinned"])
    return d


def _fts_query(text):
    """Turn free text into a safe FTS5 OR-query of its words (no FTS syntax from user text gets through)."""
    words = [w for w in re.findall(r"[A-Za-z0-9]{3,}", text.lower()) if w not in _STOP]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


_STOP = set("""the and but for with from that this what when where who why how are was were you your his her
its our their they them she him have has had not can could would should will just very then than there here
about into over again also only some any all more most such each other own same out off too did does done
""".split())
