"""Storage tests: branches, derived data on the active branch, supersede, edit/delete, FTS, jobs, export/import."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from server.memory.db import Database, SCHEMA_VERSION  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402


def fresh():
    d = tempfile.mkdtemp()
    db = Database(os.path.join(d, "mimir.db"))
    return ChatStore(db), db


class TestStore(unittest.TestCase):
    def setUp(self):
        self.s, self.db = fresh()
        self.c = self.s.create_chat("sty_namgung1", "ply_hyun0001")

    def tearDown(self):
        self.db.close()

    def turn(self, parent, user, reply):
        u = self.s.add_message(self.c, parent, "user", user, prompt_text=user)
        m = self.s.add_message(self.c, u, "model", reply, prompt_text=reply)
        return u, m

    def test_schema_and_wal(self):
        self.assertEqual(self.db.version(), SCHEMA_VERSION)
        self.assertEqual(self.db.one("PRAGMA journal_mode")[0].lower(), "wal")

    def test_path_and_branches(self):
        u1, m1 = self.turn(None, "hi", "hello")
        u2, m2 = self.turn(m1, "a", "b")
        alt = self.s.add_message(self.c, u2, "model", "b2")          # regenerate = sibling
        self.assertEqual([m["raw_text"] for m in self.s.path(self.c)], ["hi", "hello", "a", "b2"])
        self.assertEqual(len(self.s.siblings(alt)), 2)
        self.s.set_active(self.c, m2)
        self.assertEqual(self.s.path(self.c)[-1]["raw_text"], "b")

    def test_derived_data_follows_active_branch(self):
        u1, m1 = self.turn(None, "hi", "hello")
        u2, m2 = self.turn(m1, "the password?", "plum rain")
        self.s.add_memory(self.c, "The password is plum rain.", source_message_id=m2, known_by=["chr_jinyun01"])
        self.s.add_state(self.c, "present", ["chr_jinyun01"], source_message_id=m2)
        alt = self.s.add_message(self.c, u2, "model", "no password")     # regenerate
        self.assertEqual(self.s.memories(self.c), [])
        self.assertEqual(self.s.state(self.c), {})
        self.s.set_active(self.c, m2)
        self.assertEqual(len(self.s.memories(self.c)), 1)
        self.assertEqual(self.s.state(self.c)["present"], ["chr_jinyun01"])

    def test_supersede_returns_only_new(self):
        u1, m1 = self.turn(None, "a", "b")
        old = self.s.add_memory(self.c, "The east gate password is plum rain.", source_message_id=m1)
        u2, m2 = self.turn(m1, "c", "d")
        self.s.add_memory(self.c, "The east gate password is now iron moon.", source_message_id=m2,
                          supersedes_id=old)
        texts = [m["text"] for m in self.s.memories(self.c)]
        self.assertEqual(texts, ["The east gate password is now iron moon."])
        # undo the change (regenerate the second reply): the old fact comes back
        self.s.add_message(self.c, u2, "model", "e")
        self.assertEqual([m["text"] for m in self.s.memories(self.c)], ["The east gate password is plum rain."])

    def test_edit_in_place_clears_derived(self):
        u1, m1 = self.turn(None, "I tell him the gate is plum rain", "ok")
        self.s.add_memory(self.c, "gate plum rain", source_message_id=m1)
        self.s.add_summary(self.c, m1, "summary")
        self.s.edit_in_place(u1, "I tell him nothing", "I tell him nothing")
        self.assertEqual(self.s.memories(self.c), [])
        self.assertIsNone(self.s.summary_for(self.c))
        v = self.db.query("SELECT old_text FROM message_versions")
        self.assertEqual(v[0][0], "I tell him the gate is plum rain")

    def test_delete_subtree(self):
        u1, m1 = self.turn(None, "a", "b")
        u2, m2 = self.turn(m1, "c", "d")
        self.s.add_memory(self.c, "fact from d", source_message_id=m2)
        self.s.delete_subtree(u2)
        self.assertEqual([m["raw_text"] for m in self.s.path(self.c)], ["a", "b"])
        self.assertEqual(self.s.memories(self.c), [])

    def test_hand_made_memory_always_counts(self):
        self.turn(None, "a", "b")
        self.s.add_memory(self.c, "Hyun is left-handed.", pinned=True)
        self.assertTrue(self.s.memories(self.c)[0]["pinned"])

    def test_fts_search_and_safety(self):
        u, m = self.turn(None, "a", "b")
        self.s.add_memory(self.c, "Soha's sword is called Frost Wren.", source_message_id=m)
        self.s.add_memory(self.c, "Gwak hides a debt of 340 silver taels.", source_message_id=m)
        hits = self.s.search_memories(self.c, "What is the name of Soha's sword?")
        self.assertIn("Frost Wren", hits[0]["text"])
        self.assertEqual(self.s.search_memories(self.c, 'x" OR 1=1 --'), [])  # no FTS syntax injection
        self.s.search_memories(self.c, "NEAR( * ) AND")                       # must not raise

    def test_chats_isolated(self):
        u, m = self.turn(None, "a", "b")
        self.s.add_memory(self.c, "only in chat one", source_message_id=m)
        c2 = self.s.create_chat("sty_jinyun01", "ply_hyun0001")
        self.assertEqual(self.s.memories(c2), [])
        self.assertEqual(self.s.search_memories(c2, "chat one"), [])

    def test_client_message_id_idempotent(self):
        a = self.s.add_message(self.c, None, "user", "hi", client_message_id="phone-1")
        b = self.s.add_message(self.c, None, "user", "hi", client_message_id="phone-1")
        self.assertEqual(a, b)

    def test_jobs_and_recovery(self):
        u, m = self.turn(None, "a", "b")
        j = self.s.add_job(self.c, "extract", m)
        self.assertEqual(self.s.add_job(self.c, "extract", m), j)  # no duplicates
        got = self.s.next_job()
        self.assertEqual(got["id"], j)
        self.assertEqual(self.s.recover_jobs(), 1)                 # crash: running -> pending
        self.assertEqual(self.s.jobs(status="pending")[0]["id"], j)
        self.s.next_job()
        self.s.finish_job(j)
        self.assertEqual(self.s.jobs(status="done")[0]["id"], j)

    def test_export_import_roundtrip(self):
        u1, m1 = self.turn(None, "a", "b")
        old = self.s.add_memory(self.c, "old fact", source_message_id=m1)
        u2, m2 = self.turn(m1, "c", "d")
        self.s.add_memory(self.c, "new fact", source_message_id=m2, supersedes_id=old)
        self.s.add_state(self.c, "present", ["chr_soha0001"], source_message_id=m2)
        self.s.add_summary(self.c, m1, "sum")
        data = self.s.export_chat(self.c)
        c2 = self.s.import_chat(data)
        self.assertNotEqual(c2, self.c)
        self.assertEqual([m["raw_text"] for m in self.s.path(c2)], ["a", "b", "c", "d"])
        self.assertEqual([m["text"] for m in self.s.memories(c2)], ["new fact"])
        self.assertEqual(self.s.state(c2)["present"], ["chr_soha0001"])
        self.assertEqual(self.s.summary_for(c2)["text"], "sum")
        # the original chat is untouched
        self.assertEqual([m["text"] for m in self.s.memories(self.c)], ["new fact"])

    def test_transaction_rollback(self):
        u, m = self.turn(None, "a", "b")
        try:
            with self.db.transaction() as c:
                c.execute("INSERT INTO memories(chat_id, text) VALUES (?, ?)", (self.c, "half"))
                raise RuntimeError("crash in the middle")
        except RuntimeError:
            pass
        self.assertEqual(self.s.memories(self.c), [])


if __name__ == "__main__":
    unittest.main()


class TestBackup(unittest.TestCase):
    def test_backup_and_restore(self):
        import shutil
        from server.memory.backup import make_backup, restore, list_backups
        ud = tempfile.mkdtemp()
        shutil.copytree(os.path.join(os.path.dirname(__file__), "fixtures", "userdata", "characters"),
                        os.path.join(ud, "characters"))
        db = Database(os.path.join(ud, "mimir.db"))
        s = ChatStore(db)
        c = s.create_chat("sty_namgung1", "ply_hyun0001")
        u = s.add_message(c, None, "user", "hello")
        m = s.add_message(c, u, "model", "hi")
        s.add_memory(c, "Soha's sword is Frost Wren.", source_message_id=m)
        folder = make_backup(ud, db, keep=2)
        for i in range(3):
            make_backup(ud, db, keep=2)
        self.assertEqual(len(list_backups(ud)), 2)                    # old backups pruned
        self.assertFalse(os.path.exists(folder))
        s.add_memory(c, "written after the backup", source_message_id=m)
        last = os.path.join(ud, "backups", list_backups(ud)[-1])
        db.close()
        target = tempfile.mkdtemp()
        restore(last, target)                                         # restore into a fresh folder and use it
        db2 = Database(os.path.join(target, "mimir.db"))
        s2 = ChatStore(db2)
        self.assertEqual([x["text"] for x in s2.memories(c)], ["Soha's sword is Frost Wren."])
        self.assertTrue(os.path.exists(os.path.join(target, "characters", "chr_soha0001", "character.json")))
        db2.close()
