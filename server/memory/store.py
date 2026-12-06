"""ChatStore: everything Mimir saves about play (messages, branches, memories, state, relationships, summaries,
side notes, jobs). All writes are transactions. Derived data counts only if its source message is on the active
branch (or has no source: made by hand)."""
import json

from .db import now

EVERYONE = "everyone"


def _row(r):
    return dict(r) if r is not None else None


class ChatStore:
    def __init__(self, db):
        self.db = db

    # ================================================================ chats
    def create_chat(self, story_id, player_id, title=""):
        with self.db.transaction() as c:
            cur = c.execute("INSERT INTO chats(story_id, player_id, title, created, updated) VALUES (?,?,?,?,?)",
                            (story_id, player_id, title, now(), now()))
            return cur.lastrowid

    def chat(self, chat_id):
        return _row(self.db.one("SELECT * FROM chats WHERE id=?", (chat_id,)))

    def chats(self):
        return [dict(r) for r in self.db.query("SELECT * FROM chats ORDER BY updated DESC")]

    def set_active(self, chat_id, message_id):
        with self.db.transaction() as c:
            if message_id is not None:
                _check_owner(c, chat_id, message_id)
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
            cur = c.execute(
                "INSERT INTO messages(chat_id, parent_id, client_message_id, role, raw_text, prompt_text, blocks_json,"
                " meta_json, model_version, status, created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (chat_id, parent_id, client_message_id, role, raw_text, prompt_text,
                 json.dumps([b if isinstance(b, dict) else b.to_dict() for b in blocks], ensure_ascii=False),
                 json.dumps(meta or {}, ensure_ascii=False), model_version, status, now()))
            mid = cur.lastrowid
            if make_active:
                c.execute("UPDATE chats SET active_message_id=?, updated=? WHERE id=?", (mid, now(), chat_id))
            return mid

    def update_message(self, message_id, *, raw_text=None, prompt_text=None, blocks=None, status=None):
        sets, args = [], []
        for col, val in (("raw_text", raw_text), ("prompt_text", prompt_text), ("status", status)):
            if val is not None:
                sets.append(f"{col}=?")
                args.append(val)
        if blocks is not None:
            sets.append("blocks_json=?")
            args.append(json.dumps([b if isinstance(b, dict) else b.to_dict() for b in blocks], ensure_ascii=False))
        if not sets:
            return
        with self.db.transaction() as c:
            c.execute(f"UPDATE messages SET {', '.join(sets)} WHERE id=?", (*args, message_id))

    def message(self, message_id):
        r = self.db.one("SELECT * FROM messages WHERE id=?", (message_id,))
        return _msg(r)

    def path(self, chat_id, leaf_id=None):
        """Messages from the root to the leaf (default: the chat's active message), oldest first."""
        if leaf_id is None:
            ch = self.chat(chat_id)
            leaf_id = ch and ch["active_message_id"]
        if not leaf_id:
            return []
        rows = self.db.query(
            "WITH RECURSIVE p(id) AS (SELECT ? UNION ALL SELECT m.parent_id FROM messages m JOIN p ON m.id=p.id "
            "WHERE m.parent_id IS NOT NULL) SELECT m.* FROM messages m JOIN p ON m.id=p.id", (leaf_id,))
        msgs = [_msg(r) for r in rows]
        msgs.sort(key=lambda m: m["id"])
        return msgs

    def active_ids(self, chat_id):
        return {m["id"] for m in self.path(chat_id)}

    def children(self, message_id):
        return [_msg(r) for r in self.db.query("SELECT * FROM messages WHERE parent_id=? ORDER BY id", (message_id,))]

    def siblings(self, message_id):
        m = self.message(message_id)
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
        from it (the caller re-extracts it and rebuilds affected summaries)."""
        with self.db.transaction() as c:
            old = c.execute("SELECT raw_text, chat_id FROM messages WHERE id=?", (message_id,)).fetchone()
            c.execute("INSERT INTO message_versions(message_id, old_text, replaced_at) VALUES (?,?,?)",
                      (message_id, old["raw_text"], now()))
            c.execute("UPDATE messages SET raw_text=?, prompt_text=? WHERE id=?", (raw_text, prompt_text, message_id))
            if blocks is not None:
                c.execute("UPDATE messages SET blocks_json=? WHERE id=?",
                          (json.dumps([b if isinstance(b, dict) else b.to_dict() for b in blocks]), message_id))
            # Memories come from a whole exchange and are stored on the reply, so the replies that followed this
            # message lose their derived data too (the caller re-extracts them).
            ids = [message_id] + [r[0] for r in c.execute("SELECT id FROM messages WHERE parent_id=?",
                                                          (message_id,)).fetchall()]
            q = ",".join("?" * len(ids))
            mem_ids = [r[0] for r in c.execute(f"SELECT id FROM memories WHERE source_message_id IN ({q})", ids)]
            _relink(c, mem_ids)
            for t in ("memories", "state_changes", "relationships", "side_notes"):
                c.execute(f"DELETE FROM {t} WHERE source_message_id IN ({q})", ids)
            # summaries that covered this message are now wrong: only those whose end point is AFTER it on the
            # same branch (its descendants), not summaries on other branches
            desc = _descendants(c, message_id)
            dq = ",".join("?" * len(desc))
            gone = [r[0] for r in c.execute(f"SELECT up_to_message_id FROM summaries WHERE up_to_message_id IN ({dq})",
                                            desc)]
            c.execute(f"DELETE FROM summaries WHERE up_to_message_id IN ({dq})", desc)
        return gone

    def delete_subtree(self, message_id):
        """Delete a message and everything after it on its branch (derived data goes with it via ON DELETE CASCADE).
        The chat's active message moves to the parent."""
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
        replaced = {m["supersedes_id"] for m in live if m["supersedes_id"]}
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

    def add_relationship(self, chat_id, from_id, to_id, mood="", label="", reason="", source_message_id=None):
        with self.db.transaction() as c:
            c.execute("INSERT INTO relationships(chat_id, source_message_id, from_id, to_id, mood, label, reason)"
                      " VALUES (?,?,?,?,?,?,?)", (chat_id, source_message_id, from_id, to_id, mood, label, reason))

    def relationships(self, chat_id, active=None):
        """Latest relationship per (from, to) pair on the active branch."""
        active = self.active_ids(chat_id) if active is None else active
        out = {}
        for r in self.db.query("SELECT * FROM relationships WHERE chat_id=? ORDER BY id", (chat_id,)):
            if r["source_message_id"] is None or r["source_message_id"] in active:
                out[(r["from_id"], r["to_id"])] = dict(r)
        return list(out.values())

    def add_side_note(self, chat_id, text, source_message_id=None):
        with self.db.transaction() as c:
            return c.execute("INSERT INTO side_notes(chat_id, source_message_id, text, active) VALUES (?,?,?,1)",
                             (chat_id, source_message_id, text)).lastrowid

    def side_notes(self, chat_id, active=None):
        """Side notes added on the active branch and not removed on it."""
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
    TABLES = ("messages", "message_versions", "memories", "state_changes", "relationships", "summaries",
              "side_notes", "ratings")

    def export_chat(self, chat_id):
        ch = self.chat(chat_id)
        out = {"schema_version": 1, "kind": "mimir_chat", "chat": ch}
        msg_ids = [r[0] for r in self.db.query("SELECT id FROM messages WHERE chat_id=?", (chat_id,))]
        out["messages"] = [dict(r) for r in self.db.query("SELECT * FROM messages WHERE chat_id=? ORDER BY id",
                                                           (chat_id,))]
        q = ",".join("?" * len(msg_ids)) or "NULL"
        out["message_versions"] = [dict(r) for r in self.db.query(
            f"SELECT * FROM message_versions WHERE message_id IN ({q})", msg_ids)]
        out["ratings"] = [dict(r) for r in self.db.query(f"SELECT * FROM ratings WHERE message_id IN ({q})", msg_ids)]
        for t in ("memories", "state_changes", "relationships", "summaries", "side_notes"):
            out[t] = [dict(r) for r in self.db.query(f"SELECT * FROM {t} WHERE chat_id=? ORDER BY id", (chat_id,))]
        return out

    def import_chat(self, data):
        """Import an exported chat as a NEW chat. All ids are remapped; nothing in other chats is touched."""
        if data.get("kind") != "mimir_chat" or data.get("schema_version") != 1:
            raise ValueError("not a Mimir chat export (or an unsupported version)")
        ch = data["chat"]
        with self.db.transaction() as c:
            new_chat = c.execute("INSERT INTO chats(story_id, player_id, title, created, updated) VALUES (?,?,?,?,?)",
                                 (ch["story_id"], ch["player_id"], ch["title"], now(), now())).lastrowid
            mmap = {}
            for m in sorted(data["messages"], key=lambda m: m["id"]):
                mmap[m["id"]] = c.execute(
                    "INSERT INTO messages(chat_id, parent_id, client_message_id, role, raw_text, prompt_text,"
                    " blocks_json, meta_json, model_version, status, created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (new_chat, mmap.get(m["parent_id"]), m["client_message_id"], m["role"], m["raw_text"],
                     m["prompt_text"], m["blocks_json"], m["meta_json"], m["model_version"], m["status"],
                     m["created"])).lastrowid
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
                c.execute("INSERT INTO relationships(chat_id, source_message_id, from_id, to_id, mood, label, reason)"
                          " VALUES (?,?,?,?,?,?,?)", (new_chat, mmap.get(r["source_message_id"]), r["from_id"],
                                                      r["to_id"], r["mood"], r["label"], r["reason"]))
            for s in data["summaries"]:
                c.execute("INSERT INTO summaries(chat_id, up_to_message_id, text) VALUES (?,?,?)",
                          (new_chat, mmap[s["up_to_message_id"]], s["text"]))
            for s in data["side_notes"]:
                c.execute("INSERT INTO side_notes(chat_id, source_message_id, text, active) VALUES (?,?,?,?)",
                          (new_chat, mmap.get(s["source_message_id"]), s["text"], s["active"]))
            c.execute("UPDATE chats SET active_message_id=? WHERE id=?", (mmap.get(ch["active_message_id"]), new_chat))
        return new_chat


def _check_owner(c, chat_id, message_id):
    r = c.execute("SELECT chat_id FROM messages WHERE id=?", (message_id,)).fetchone()
    if r is None or r[0] != chat_id:
        raise KeyError(f"message {message_id} is not in chat {chat_id}")   # chats never leak into each other


def _descendants(c, message_id):
    return [r[0] for r in c.execute(
        "WITH RECURSIVE d(id) AS (SELECT ? UNION ALL SELECT m.id FROM messages m JOIN d ON m.parent_id=d.id) "
        "SELECT id FROM d", (message_id,)).fetchall()]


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
    import re
    words = [w for w in re.findall(r"[A-Za-z0-9]{3,}", text.lower()) if w not in _STOP]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


_STOP = set("""the and but for with from that this what when where who why how are was were you your his her
its our their they them she him have has had not can could would should will just very then than there here
about into over again also only some any all more most such each other own same out off too did does done
""".split())
