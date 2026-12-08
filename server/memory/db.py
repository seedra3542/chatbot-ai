"""mimir.db: play data (STRUCTURE.md). SQLite in WAL mode, schema version + migrations, full-text search on memories.

Definitions (characters, players, stories, lorebooks) stay in JSON files; each fact has one master copy.
"""
import sqlite3
import threading
import time

SCHEMA_VERSION = 4
# Schema v1 was finalised during Phase 3 (AUTOINCREMENT ids, side_note_removals) before any real user data existed.
# From now on, changes go in a new migration; never edit SCHEMA_V1 again.

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS chats (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  story_id TEXT NOT NULL,
  player_id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  active_message_id INTEGER,
  created REAL NOT NULL,
  updated REAL NOT NULL
);

-- role: 'user' | 'model' | 'opening'. status: 'complete' | 'pending' (being written) | 'partial' (interrupted)
-- prompt_text: the exact text this message has in the prompt history (never reformatted)
-- meta_json: per-message data needed to regenerate (one-time notes, cut-off cue, questions)
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  parent_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
  client_message_id TEXT,
  role TEXT NOT NULL,
  raw_text TEXT NOT NULL,
  prompt_text TEXT NOT NULL DEFAULT '',
  blocks_json TEXT NOT NULL DEFAULT '[]',
  meta_json TEXT NOT NULL DEFAULT '{}',
  model_version TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'complete',
  created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id);
CREATE INDEX IF NOT EXISTS messages_parent ON messages(parent_id);
CREATE UNIQUE INDEX IF NOT EXISTS messages_client ON messages(chat_id, client_message_id)
  WHERE client_message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS message_versions (
  message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  old_text TEXT NOT NULL,
  replaced_at REAL NOT NULL
);

-- known_by: JSON list of character ids, or "everyone". source_message_id NULL = made by hand.
CREATE TABLE IF NOT EXISTS memories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  source_message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  known_by TEXT NOT NULL DEFAULT '"everyone"',
  importance INTEGER NOT NULL DEFAULT 3,
  pinned INTEGER NOT NULL DEFAULT 0,
  supersedes_id INTEGER REFERENCES memories(id) ON DELETE SET NULL,
  created REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS memories_chat ON memories(chat_id);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(text, content='memories', content_rowid='id',
  tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF text ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
  INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;

CREATE TABLE IF NOT EXISTS state_changes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  source_message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
  key TEXT NOT NULL,
  value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS state_chat ON state_changes(chat_id, key);

CREATE TABLE IF NOT EXISTS relationships (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  source_message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
  from_id TEXT NOT NULL,
  to_id TEXT NOT NULL,
  mood TEXT NOT NULL DEFAULT '',
  label TEXT NOT NULL DEFAULT '',
  reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS summaries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  up_to_message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  text TEXT NOT NULL
);

-- Removing a side note is recorded per branch: it counts only if source_message_id is on the active branch.
CREATE TABLE IF NOT EXISTS side_note_removals (
  note_id INTEGER NOT NULL REFERENCES side_notes(id) ON DELETE CASCADE,
  source_message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS side_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  source_message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1
);

-- status: 'pending' | 'running' | 'done' | 'failed'
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
  type TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS ratings (
  message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
  score INTEGER NOT NULL,
  note TEXT NOT NULL DEFAULT ''
);
"""

# Each migration takes the database from version N to N+1. Add new ones at the end; never edit old ones.
# Phase 4 (1 -> 2): relationship scores, per-chat settings, message trash, side note origin.
SCHEMA_V2 = """
ALTER TABLE relationships ADD COLUMN score INTEGER NOT NULL DEFAULT 0;
ALTER TABLE chats ADD COLUMN settings_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE messages ADD COLUMN deleted_at REAL;
ALTER TABLE messages ADD COLUMN trash_root INTEGER;
ALTER TABLE side_notes ADD COLUMN origin TEXT NOT NULL DEFAULT 'message';
CREATE INDEX IF NOT EXISTS messages_trash ON messages(chat_id, deleted_at);
"""

# Phase 4 part B (2 -> 3): the score change a relationship row applied. Scores are replayed from these changes along the
# active branch (ChatStore.relationships), so deleting, editing or leaving an exchange in the middle of a chat also takes
# back its change. NULL means the row sets the score directly (hand-made rows, older rows, imported rows).
SCHEMA_V3 = """
ALTER TABLE relationships ADD COLUMN score_change INTEGER;
"""

# Phase 5 (3 -> 4): the phone API (API.md).
# - api_requests: one row per client_message_id the API has seen, per chat, so a request sent twice is handled once
#   (also across a restart). action is send | regenerate | continue | resume | resend | auto | edit | create_chat.
#   request_hash tells a true retry from a reused id. status: queued | running | done | stopped | cancelled | failed |
#   interrupted (the server stopped before it finished). error never holds chat text.
# - favorites: titles I starred (kind story | character | persona). A missing title is skipped when read.
# - recent_searches: my recent library searches (the same text again moves it to the top; the API keeps 20).
SCHEMA_V4 = """
CREATE TABLE IF NOT EXISTS api_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  client_message_id TEXT NOT NULL,
  action TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  stream_id TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  user_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  reply_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  error TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL,
  finished REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS api_requests_client ON api_requests(chat_id, client_message_id);
CREATE INDEX IF NOT EXISTS api_requests_cmid ON api_requests(client_message_id);
CREATE INDEX IF NOT EXISTS api_requests_stream ON api_requests(stream_id);
CREATE INDEX IF NOT EXISTS api_requests_status ON api_requests(status);
CREATE TABLE IF NOT EXISTS favorites (
  kind TEXT NOT NULL,
  title_id TEXT NOT NULL,
  created REAL NOT NULL,
  PRIMARY KEY (kind, title_id)
);
CREATE TABLE IF NOT EXISTS recent_searches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  query TEXT NOT NULL UNIQUE,
  created REAL NOT NULL
);
"""

MIGRATIONS = {
    0: [SCHEMA_V1],
    1: [SCHEMA_V2],
    2: [SCHEMA_V3],
    3: [SCHEMA_V4],
}


class Database:
    """One SQLite connection shared by the chat thread and the background job thread (guarded by a lock).
    Every write goes through transaction() so it is all-or-nothing."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA busy_timeout=30000")
        self.migrate()

    def version(self):
        try:
            row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            return int(row[0]) if row else 0
        except sqlite3.OperationalError:
            return 0

    def migrate(self):
        with self.lock:
            v = self.version()
            if v > SCHEMA_VERSION:
                raise RuntimeError(f"mimir.db schema {v} is newer than this program ({SCHEMA_VERSION})")
            while v < SCHEMA_VERSION:
                with self.transaction() as c:
                    for script in MIGRATIONS[v]:
                        for stmt in _split(script):
                            c.execute(stmt)
                    v += 1
                    c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (str(v),))

    def transaction(self):
        return _Tx(self)

    def query(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def close(self):
        with self.lock:
            self.conn.close()


class _Tx:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        self.db.lock.acquire()
        try:
            self.db.conn.execute("BEGIN IMMEDIATE")
        except BaseException:
            self.db.lock.release()     # never leave the lock held if the transaction could not start
            raise
        return self.db.conn

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.db.conn.execute("COMMIT")
            else:
                self.db.conn.execute("ROLLBACK")
        finally:
            self.db.lock.release()
        return False


def _split(script):
    """Split a schema script into statements, keeping trigger bodies (BEGIN ... END;) together."""
    out, buf, in_trigger = [], [], False
    for line in script.splitlines():
        s = line.strip()
        if not s or s.startswith("--"):
            continue
        buf.append(line)
        up = s.upper()
        if up.startswith("CREATE TRIGGER"):
            in_trigger = True
        if (in_trigger and up == "END;") or (not in_trigger and s.endswith(";")):
            out.append("\n".join(buf))
            buf, in_trigger = [], False
    return out


def now():
    return time.time()
