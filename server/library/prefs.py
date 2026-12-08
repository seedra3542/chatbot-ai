"""Library preferences kept in mimir.db (schema 4): favorites and recent searches (Phase 5, API.md "Library").

    favorites(db, kind=None) -> [{"kind", "title_id", "created"}], newest first
    favorite_keys(db) -> {(kind, title_id)}
    set_favorite(db, kind, title_id) / unset_favorite(db, kind, title_id)
    record_search(db, query, keep=20) -> the stored (normalised) query or None
    recent_searches(db, limit=20) -> [{"id", "query", "created"}], newest first
    delete_search(db, search_id) -> bool / clear_searches(db)

db is server.memory.db.Database. Writes use its transactions. Search words are never logged anywhere.
"""
import time

FAVORITE_KINDS = ("story", "character", "persona")
MAX_QUERY = 100


def normalize_query(query):
    """Trim, collapse spaces, at most 100 characters. '' when nothing is left."""
    return " ".join((query or "").split())[:MAX_QUERY].strip()


# ---------------------------------------------------------------------- favorites
def favorites(db, kind=None):
    if kind:
        rows = db.query("SELECT kind, title_id, created FROM favorites WHERE kind=? ORDER BY created DESC, title_id",
                        (kind,))
    else:
        rows = db.query("SELECT kind, title_id, created FROM favorites ORDER BY created DESC, title_id")
    return [{"kind": r[0], "title_id": r[1], "created": r[2]} for r in rows]


def favorite_keys(db):
    return {(r[0], r[1]) for r in db.query("SELECT kind, title_id FROM favorites")}


def set_favorite(db, kind, title_id):
    """Star a title. Starring it again keeps the first time."""
    if kind not in FAVORITE_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(FAVORITE_KINDS)}")
    with db.transaction() as c:
        c.execute("INSERT OR IGNORE INTO favorites(kind, title_id, created) VALUES (?,?,?)",
                  (kind, title_id, time.time()))


def unset_favorite(db, kind, title_id):
    with db.transaction() as c:
        c.execute("DELETE FROM favorites WHERE kind=? AND title_id=?", (kind, title_id))


def forget_title(db, kind, title_id):
    """A title was deleted: drop its favorite."""
    unset_favorite(db, kind, title_id)


# ---------------------------------------------------------------------- recent searches
def record_search(db, query, keep=20):
    """Add a search to the recent list (the same search again moves to the top). Keeps the newest `keep`."""
    q = normalize_query(query)
    if not q:
        return None
    keep = max(1, int(keep))
    with db.transaction() as c:
        last = c.execute("SELECT MAX(created) FROM recent_searches").fetchone()[0]
        t = time.time()
        if last is not None and t <= last:
            t = last + 1e-6                     # strictly newest, even within the clock's resolution
        c.execute("INSERT INTO recent_searches(query, created) VALUES (?, ?) "
                  "ON CONFLICT(query) DO UPDATE SET created=excluded.created", (q, t))
        c.execute("DELETE FROM recent_searches WHERE id NOT IN "
                  "(SELECT id FROM recent_searches ORDER BY created DESC, id DESC LIMIT ?)", (keep,))
    return q


def recent_searches(db, limit=20):
    rows = db.query("SELECT id, query, created FROM recent_searches ORDER BY created DESC, id DESC LIMIT ?",
                    (int(limit),))
    return [{"id": r[0], "query": r[1], "created": r[2]} for r in rows]


def delete_search(db, search_id):
    with db.transaction() as c:
        return c.execute("DELETE FROM recent_searches WHERE id=?", (int(search_id),)).rowcount > 0


def clear_searches(db):
    with db.transaction() as c:
        c.execute("DELETE FROM recent_searches")
