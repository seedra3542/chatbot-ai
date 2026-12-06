"""Backups: SQLite's online backup API for mimir.db (never a copy of the live file) plus a zip of the JSON folders.
Keeps the newest `keep` backups. restore() rebuilds userdata from a backup."""
import os
import shutil
import sqlite3
import time
import zipfile

JSON_DIRS = ("characters", "players", "stories")


def make_backup(userdata, db, keep=10, label=""):
    """Create userdata/backups/<timestamp>[-label]/ with mimir.db and definitions.zip. Returns the folder."""
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    folder = os.path.join(userdata, "backups", stamp + (f"-{label}" if label else ""))
    os.makedirs(folder, exist_ok=False)
    tmp = os.path.join(folder, "mimir.db.tmp")
    dst = sqlite3.connect(tmp)
    try:
        with db.lock:
            db.conn.backup(dst)       # consistent snapshot while the app keeps running
        dst.execute("PRAGMA integrity_check")
    finally:
        dst.close()
    os.replace(tmp, os.path.join(folder, "mimir.db"))
    with zipfile.ZipFile(os.path.join(folder, "definitions.zip"), "w", zipfile.ZIP_DEFLATED) as z:
        for d in JSON_DIRS:
            root = os.path.join(userdata, d)
            for base, _, files in os.walk(root):
                for f in files:
                    full = os.path.join(base, f)
                    z.write(full, os.path.relpath(full, userdata))
    prune(userdata, keep)
    return folder


def list_backups(userdata):
    root = os.path.join(userdata, "backups")
    if not os.path.isdir(root):
        return []
    return sorted(d for d in os.listdir(root) if os.path.isfile(os.path.join(root, d, "mimir.db")))


def prune(userdata, keep):
    for old in list_backups(userdata)[:-keep] if keep > 0 else []:
        shutil.rmtree(os.path.join(userdata, "backups", old), ignore_errors=True)


def restore(backup_folder, target_userdata):
    """Restore a backup into target_userdata (no live connection may be open on its mimir.db).
    Everything is checked first; the live files are only replaced once the backup is known to be good."""
    src = os.path.join(backup_folder, "mimir.db")
    zpath = os.path.join(backup_folder, "definitions.zip")
    if not os.path.isfile(src) or not os.path.isfile(zpath):
        raise RuntimeError(f"not a Mimir backup (mimir.db or definitions.zip missing): {backup_folder}")
    con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)      # read-only: never creates or changes the backup
    try:
        ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        version = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()             if "meta" in tables else None
    finally:
        con.close()
    if ok != "ok":
        raise RuntimeError(f"backup database failed its integrity check: {ok}")
    if not {"chats", "messages", "memories", "meta"} <= tables or not version:
        raise RuntimeError("backup database is not a Mimir database")
    with zipfile.ZipFile(zpath) as z:
        bad = z.testzip()
        if bad:
            raise RuntimeError(f"backup zip is damaged: {bad}")
        for name in z.namelist():
            if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/") or ":" in name:
                raise RuntimeError(f"unsafe path in backup: {name}")
        # all checks passed: now replace the live files
        os.makedirs(target_userdata, exist_ok=True)
        tmp = os.path.join(target_userdata, "mimir.db.restoring")
        shutil.copyfile(src, tmp)
        for ext in ("-wal", "-shm"):
            p = os.path.join(target_userdata, "mimir.db" + ext)
            if os.path.exists(p):
                os.remove(p)
        os.replace(tmp, os.path.join(target_userdata, "mimir.db"))
        z.extractall(target_userdata)
    return os.path.join(target_userdata, "mimir.db")
